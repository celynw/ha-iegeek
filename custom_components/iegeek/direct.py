"""Experimental live-only entry for a previously paired camera."""

import asyncio
import logging
from contextlib import asynccontextmanager

from homeassistant.components.camera import Camera, CameraEntityFeature

from .backend.live import open_media_process

from .live import LiveSource, close_stream
from .paired import load_profile, resolve


_LOGGER = logging.getLogger(__name__)


def load_runtime():
    from .runtime.direct_udp_transport import DirectUdpTransport
    from .runtime.vendor_media import stream_direct
    from .runtime.vendor_transport import connect

    return connect, DirectUdpTransport, stream_direct


@asynccontextmanager
async def direct_capture(source):
    settings, (connect, transport, stream) = source
    _LOGGER.debug("Loading live profile")
    try:
        config = await asyncio.to_thread(load_profile, settings)
        _LOGGER.debug("Looking up regional signaling")
        host, port = await asyncio.to_thread(resolve)
    except (ValueError, OSError) as err:
        _LOGGER.warning("Live setup failed (%s)", type(err).__name__)
        raise ConnectionError("Live setup failed") from None
    device = config["device"]
    loop = asyncio.get_running_loop()
    command = (
        "ffmpeg", "-nostdin", "-loglevel", "error", "-probesize", "32768",
        "-analyzeduration", "0", "-fflags", "+genpts", "-f", "h264",
        "-i", "pipe:0", "-c:v", "copy", "-muxdelay", "0", "-f", "mpegts", "pipe:1",
    )
    async with open_media_process(
        command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    ) as mux:
        first = True

        async def write(frame):
            nonlocal first
            if first:
                _LOGGER.debug("First video frame")
                first = False
            mux.stdin.write(frame)
            await mux.stdin.drain()

        def video(frame, timestamp):
            # Worker thread. Bound outstanding writes even with a stalled viewer.
            pending = asyncio.run_coroutine_threadsafe(write(frame), loop)
            try:
                pending.result(timeout=5)
            finally:
                pending.cancel()

        async def produce():
            try:
                _LOGGER.debug("Connecting to signaling")
                async with connect(host, port, device["deviceUUID"],
                                   config["profile"]) as connection:
                    _LOGGER.debug("Checking standby")
                    async with asyncio.timeout(20):
                        while connection.session.status not in ("dormancy", "online"):
                            await connection._wait("status")
                    lan = transport(bind_ip=config["bind_ip"], camera_ip=config["camera_ip"])
                    lan.connect()
                    try:
                        lan.allocate()
                        _LOGGER.debug("Starting direct session")
                        await stream(connection, lan, device, on_video=video)
                    finally:
                        lan.close()
            except Exception as err:
                # Avoid logging signaling payloads, paths and owner identifiers.
                _LOGGER.warning("Live session failed (%s)", type(err).__name__)
            finally:
                _LOGGER.debug("Closing live session")
                mux.stdin.close()

        task = asyncio.create_task(produce())
        try:
            yield mux.stdout
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class DirectCamera(Camera):
    _attr_name = "ieGeek live"
    _attr_supported_features = CameraEntityFeature.STREAM
    _attr_should_poll = False

    def __init__(self, entry, runtime):
        super().__init__()
        self._attr_unique_id = f"{entry.unique_id}:live"
        self._source = LiveSource((entry.data["vendor_live"], runtime),
                                  capture=direct_capture, first_timeout=100)

    async def stream_source(self):
        return await self._source.source()

    async def async_camera_image(self, width=None, height=None):
        return None

    async def async_will_remove_from_hass(self):
        try:
            await close_stream(self.stream, self._source)
        finally:
            await super().async_will_remove_from_hass()
