"""Share one camera connection and forward compressed H.264 access units."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import io
import logging
import re
import time

from .paired import load_profile

_RENEW_SECONDS = 109
# Match the H.264 idle budget. The direct transport's 40 s allowance
# outlasts Home Assistant's 30 s stream read timeout.
_VIDEO_IDLE_SECONDS = 14
_LOGGER = logging.getLogger(__name__)
_START = re.compile(b"\\x00\\x00\\x01(.)", re.DOTALL)


def _jpeg(frame):
    """Decode one self-contained H.264 keyframe off the event loop."""
    import av

    with av.open(io.BytesIO(frame), format="h264") as source:
        image = next(source.decode(video=0), None)
        if image is None:
            raise ValueError("No decodable camera image")
        out = io.BytesIO()
        image.to_image().save(out, format="JPEG", quality=88)
        return out.getvalue()


class Feed:
    """A viewer starts on fresh parameter sets and a decodable keyframe."""

    def __init__(self):
        self.queue = asyncio.Queue(maxsize=6)
        self.reset()

    def reset(self):
        while not self.queue.empty():
            self.queue.get_nowait()
        self.waiting = True

    def push(self, frame, pts, key):
        if self.queue.full():
            self.reset()
        if self.waiting and not key:
            return
        self.waiting = False
        self.queue.put_nowait((frame, pts))


class Relay:
    """Keep consumers connected while replacing expired camera sessions."""

    def __init__(self, settings, runtime, resolve):
        self.settings = settings
        self.runtime = runtime
        self.resolve = resolve
        self.feeds = set()
        self.live_audio = False
        self.talk = None
        self.audio_listeners = set()
        self.task = None
        self.lock = asyncio.Lock()
        self.channel = asyncio.Lock()
        self.closed = False
        self.epoch = None
        self.last_pts = -1
        self.state = "idle"
        self.reconnects = 0
        self.first_frame_seconds = None
        self.started = None
        self.listeners = set()
        self.snapshot_lock = asyncio.Lock()
        self.refresh_lock = asyncio.Lock()
        self.latest = None
        self.jpeg = None
        self.jpeg_time = None
        self.renewal = None
        self.renew_at = None

    def update(self, state):
        self.state = state
        for callback in tuple(self.listeners):
            callback()

    @asynccontextmanager
    async def subscribe(self):
        feed = Feed()
        async with self.lock:
            if self.closed:
                raise ConnectionError
            self.feeds.add(feed)
            if self.task is None or self.task.done():
                self.task = asyncio.create_task(self.run())
        try:
            yield feed.queue
        finally:
            async with self.lock:
                self.feeds.discard(feed)
                if not self.feeds:
                    await self.stop()

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        self.update("idle")

    async def snapshot(self):
        """Read the newest keyframe. Never subscribe or wake on a passive read."""
        async with self.snapshot_lock:
            if self.closed or self.latest is None:
                return None
            frame, captured, _ = self.latest
            if self.jpeg_time != captured:
                try:
                    jpeg = await asyncio.to_thread(_jpeg, frame)
                except Exception as exc:
                    raise ValueError("Could not decode the camera snapshot") from exc
                if self.closed:
                    return None
                self.jpeg = jpeg
                self.jpeg_time = captured
            return self.jpeg

    async def refresh_snapshot(self):
        """Coalesce simultaneous button presses and stop after one keyframe."""
        requested = time.monotonic()
        async with self.refresh_lock:
            if self.closed:
                raise ConnectionError("The camera is unloading")
            if self.channel.locked() and not self.feeds:
                raise ConnectionError("The SD card is busy. Retry after playback loads.")
            if not self.latest or self.latest[1] < requested - (2 if self.state == "live" else 0):
                async with asyncio.timeout(35), self.subscribe() as frames:
                    if await frames.get() is None:
                        raise ConnectionError("No new camera frame received")
            if not await self.snapshot():
                raise ConnectionError("No camera image available")
            self.update(self.state)

    async def close(self):
        async with self.lock:
            self.closed = True
            for feed in self.feeds:
                feed.reset()
                feed.queue.put_nowait(None)
            await self.stop()
            self.latest = self.jpeg = self.jpeg_time = None

    def publish_audio(self, epoch, payload):
        if self.live_audio and not self.closed and epoch is not None and epoch is self.epoch:
            for listener in self.audio_listeners:
                listener.push(payload)

    def publish(self, epoch, frame, captured):
        if self.closed or epoch is None or epoch is not self.epoch:
            return
        if self.renewal is not None and self.renewal.expired():
            return
        types = {m[1][0] & 31 for m in _START.finditer(frame)}
        key = {5, 7, 8}.issubset(types)
        if key:
            self.latest = (frame, captured, datetime.now(UTC))
        if self.state != "live":
            if not key:
                return
            if self.started is not None:
                self.first_frame_seconds = round(captured - self.started, 2)
            if self.renewal is not None:
                self.renew_at = asyncio.get_running_loop().time() + _RENEW_SECONDS
            self.update("live")
        if self.renewal is not None:
            # Frames extend the idle deadline, never the scheduled renewal.
            idle_at = asyncio.get_running_loop().time() + _VIDEO_IDLE_SECONDS
            self.renewal.reschedule(min(self.renew_at, idle_at))
        # Use a continuous RTP clock even if a camera session restarts at zero.
        self.last_pts = max(self.last_pts + 1, int(captured * 90000))
        for feed in self.feeds:
            feed.push(frame, self.last_pts, key)

    async def live_session(self):
        """Renew before the observed two-minute cutoff, excluding startup."""
        deadline = asyncio.timeout(None)
        try:
            async with deadline:
                self.renewal = deadline
                await self.session(self.epoch)
        except TimeoutError:
            if not deadline.expired():
                raise
        finally:
            self.renewal = None
            self.renew_at = None

    async def run(self):
        failures = 0
        self.started = time.monotonic()
        self.first_frame_seconds = None
        self.reconnects = 0
        while self.feeds:
            self.update("connecting" if not self.reconnects else "reconnecting")
            self.epoch = object()
            try:
                async with self.channel:
                    await self.live_session()
            except Exception as exc:
                _LOGGER.warning("Camera session ended during %s (%s)", self.state, type(exc).__name__)
            finally:
                self.epoch = None
                for listener in self.audio_listeners:
                    listener.reset()
                for feed in self.feeds:
                    feed.reset()
            if self.state == "live":
                self.started = None
                failures = 0
            else:
                failures += 1
            if failures >= 3:
                self.update("unavailable")
                for feed in self.feeds:
                    feed.queue.put_nowait(None)
                return
            self.reconnects += 1
            self.update("reconnecting")
            await asyncio.sleep(0.25 if not failures else failures)

    async def session(self, epoch, operation=None):
        connect, transport, stream = self.runtime
        loop = asyncio.get_running_loop()
        config = await asyncio.to_thread(load_profile, self.settings)
        host, port = await asyncio.to_thread(self.resolve)
        device = config["device"]
        async with connect(host, port, device["deviceUUID"], config["profile"]) as connection:
            async with asyncio.timeout(20):
                while connection.session.status not in ("dormancy", "online"):
                    await connection._wait("status")
            lan = transport(bind_ip=config["bind_ip"], camera_ip=config["camera_ip"])
            try:
                lan.connect()
                lan.allocate()

                def video(frame, timestamp):
                    loop.call_soon_threadsafe(self.publish, epoch, bytes(frame), time.monotonic())

                if operation is None:
                    callbacks = {"on_video": video}
                    if self.live_audio:
                        def audio(payload):
                            loop.call_soon_threadsafe(self.publish_audio, epoch, bytes(payload))
                        callbacks["on_audio"] = audio
                    if self.talk is not None:
                        callbacks["talk"] = self.talk
                    try:
                        await stream(connection, lan, device, **callbacks)
                    finally:
                        if self.talk is not None:
                            self.talk.reset()
                else:
                    await operation.run(stream, connection, lan, device)
            finally:
                lan.close()
