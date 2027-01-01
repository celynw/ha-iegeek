"""Exclusive, on-demand SD queries and video playback over the direct LAN path."""

import asyncio
from calendar import monthrange
from collections import OrderedDict
from datetime import date, timedelta
from fractions import Fraction
import io
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from homeassistant.util import dt as dt_util

from .backend import BackendProtocolError, BackendUnavailable
from .backend import card_wire as wire
from .backend.sd import SdCard, MAX_CACHED_CLIPS, _day_intervals, _day_clips


# Only combine the camera's short event recordings with a day query.
MAX_JOINED_SECONDS = 20


def report_matches(clips, target):
    """Match the same half-open interval before fetching and displaying a clip."""
    return [clip for clip in clips if 0 <= (target - clip.start).total_seconds() < clip.seconds]


class MissingPlaybackReply(BackendProtocolError):
    """The session ended without a matching playback reply."""


def marked_days(month, bits):
    count = monthrange(month.year, month.month)[1]
    if (not isinstance(bits, list) or not count <= len(bits) <= 31
            or not all(type(b) is int and b in (0, 1) for b in bits)):
        raise BackendProtocolError("Invalid SD calendar")
    return [month.replace(day=i + 1) for i, bit in enumerate(bits[:count]) if bit]


def read_reply(frame, seq):
    reply = json.loads(wire.parse_response_frame(frame, seq))
    if reply["http_code"] != 200:
        raise ValueError
    result = reply["http_result"]
    return json.loads(result) if isinstance(result, str) else result


class Operation:
    def __init__(self, *, day=None, month=None, clip=None, report_time=None, cached=()):
        self.report_time = report_time
        self.cached = cached
        self.listing = None
        self.day = day
        self.month = month
        self.clip = clip
        self.frames = []
        self.sequences = set()
        self.done = asyncio.Event()
        self.loop = asyncio.get_running_loop()
        self.size = 0
        self.error = False
        self.result = None
        self.index = {}
        self.fresh_days = set()
        self.remaining = []
        self.month_queue = []
        self.month_results = {}
        self.month_pending = None
        self.followup = None
        self.deadline = None
        self.retry_at = None

    def finish(self):
        self.loop.call_soon_threadsafe(self.done.set)

    def video(self, frame, timestamp):
        if not self.clip or timestamp is None or self.done.is_set():
            return
        if not self.frames:
            self.first = int(timestamp)
        elapsed = (int(timestamp) - self.first) & 0xffffffff
        if elapsed >= self.clip.seconds * 1000:
            self.finish()
            return
        self.size += len(frame)
        if self.size > 48 * 1024 * 1024:
            self.error = True
            self.finish()
        elif not self.frames or elapsed > self.frames[-1][0]:
            self.frames.append((elapsed, bytes(frame)))

    def tunnel(self, device):
        from .runtime._cloudplus import kcp_tunnel as kcp
        from .runtime._cloudplus.p2p_streamer.protocol import (
            VVP_CMD_START_LIVE, VVP_CMD_STOP, build_vvp_packet, format_licence_id,
        )
        op = self
        key = device["hostKey"]
        licence = format_licence_id(device["snNum"])

        class CardTunnel(kcp.KcpTunnel):
            def send_iva_data(self, data):
                if len(data) == 60 and data.startswith(b"VVP\x99"):
                    seq, cmd = struct.unpack_from(">II", data, 8)
                    if cmd in (VVP_CMD_START_LIVE, VVP_CMD_STOP):
                        start = cmd == VVP_CMD_START_LIVE
                        if start and (not op.month or op.result is None):
                            # Sequence zero went unanswered until the five-second
                            # live retry. Keep calendar IDs separate from playback.
                            if not op.clip and seq == 0:
                                seq = 100
                                op.retry_at = monotonic() + 0.75
                            op.sequences.add(seq)
                        if op.clip:
                            at = op.clip.start
                            selection = struct.pack("<IH10B", 0, at.year, at.month, at.day,
                                                    0, at.hour, at.minute, at.second, 1, 2, 0, 0)
                            data = build_vvp_packet(
                                0x131a, seq, key, param=24, licence_id=licence,
                                stream_id=16 if start else 1,
                            ) + (selection if start else bytes(16))
                        elif start:
                            if op.month and op.result is not None:
                                return
                            body = (wire.build_sd_month_http_request(op.month, key) if op.month
                                    else wire.build_sd_day_http_request(op.day, key))
                            data = build_vvp_packet(wire.HTTP_REQUEST_COMMAND, seq, key,
                                param=len(body), licence_id=licence)[:wire.HEADER_SIZE] + body
                        else:
                            return
                return super().send_iva_data(data)

            def request_date(self, day, seq):
                body = (wire.build_sd_month_http_request(day, key)
                        if seq >= 2000 or (seq == 101 and op.month)
                        else wire.build_sd_day_http_request(day, key))
                packet = build_vvp_packet(wire.HTTP_REQUEST_COMMAND, seq, key,
                    param=len(body), licence_id=licence)[:wire.HEADER_SIZE] + body
                self.send_iva_data(packet)

            def flush_acks(self):
                super().flush_acks()
                op.retry_calendar(self.request_date)

            def inspect_response(self, payload):
                iva = kcp.parse_iva_frame(payload)
                frame = iva[3] if iva and iva[0] == kcp.IVA_TYPE_DATA else payload
                op.observe(frame, self.request_date, self.start_playback)

            def start_playback(self):
                # Reuse the normal playback packet builder on the transport thread.
                self.send_iva_data(build_vvp_packet(VVP_CMD_START_LIVE, 0, key))

            def process_input(self, raw):
                item = super().process_input(raw)
                if item and item[0] in ("data", "iva_data", "iva") and item[1]:
                    self.inspect_response(item[1])
                return item

            def poll_data(self):
                payload = super().poll_data()
                if payload:
                    self.inspect_response(payload)
                return payload

        return CardTunnel

    def retry_calendar(self, request_date):
        # Run on the transport thread, never concurrently with KCP input.
        if self.retry_at is None or monotonic() < self.retry_at or self.done.is_set():
            return
        self.retry_at = None
        self.sequences.add(101)
        request_date(self.month or self.day, 101)

    def _start_budget(self):
        if not self.done.is_set():
            self.deadline = self.loop.call_later(5 if self.month_queue else 3, self.done.set)

    def _next_query(self, request_date):
        if self.done.is_set():
            return
        if self.month_queue:
            day = self.month_queue.pop()
            seq = 2000 + len(self.month_queue)
            self.month_pending = (day, seq)
        elif self.remaining:
            day = self.remaining.pop()
            seq = 1000 + day.day
            self.followup = (day, seq)
        else:
            self.finish()
            return
        try:
            request_date(day, seq)
        except OSError:
            self.finish()

    def observe(self, frame, request_date=None, start_playback=None):
        if len(frame) < wire.HEADER_SIZE or not frame.startswith(b"VVP\x99"):
            return
        seq, cmd = struct.unpack_from(">II", frame, 8)
        if self.month_pending and seq == self.month_pending[1] and cmd == wire.HTTP_RESPONSE_COMMAND:
            month, _ = self.month_pending
            self.month_pending = None
            try:
                self.month_results[month] = marked_days(month, read_reply(frame, seq))
            except (KeyError, TypeError, ValueError, BackendProtocolError):
                pass  # Leave this month unconfirmed, continue across gaps.
            self._next_query(request_date)
            return
        if self.followup and seq == self.followup[1] and cmd == wire.HTTP_RESPONSE_COMMAND:
            day, _ = self.followup
            self.followup = None
            try:
                self.index[day] = _day_clips(_day_intervals(day, read_reply(frame, seq)))
            except (KeyError, TypeError, ValueError, OverflowError):
                # The calendar remains usable. Fetch the missing day on demand.
                self.finish()
                return
            self._next_query(request_date)
            return
        if seq not in self.sequences:
            return
        if self.clip:
            if cmd == 0x131b and len(frame) == 64:
                self.result = struct.unpack_from("<I", frame, 60)[0]
                if self.result:
                    self.error = True
                    self.finish()
        elif cmd == wire.HTTP_RESPONSE_COMMAND:
            try:
                result = read_reply(frame, seq)
                if self.month:
                    days = marked_days(self.month, result)
                self.retry_at = None
                self.sequences.clear()
                if self.report_time is not None and start_playback:
                    self.listing = _day_clips(_day_intervals(self.day, result))
                    matches = report_matches(self.listing, self.report_time)
                    if (len(matches) == 1 and matches[0].seconds <= MAX_JOINED_SECONDS
                            and matches[0] not in self.cached):
                        self.clip = matches[0]
                        start_playback()
                        return
                self.result = result
                if self.month and request_date:
                    self.remaining = [day for day in days if day not in self.fresh_days]
                    self.loop.call_soon_threadsafe(self._start_budget)
                    self._next_query(request_date)
                    return
            except (KeyError, TypeError, ValueError, BackendProtocolError):
                if seq == 100 and (self.retry_at is not None or 101 in self.sequences):
                    self.sequences.discard(seq)
                    return
                self.error = True
            self.finish()

    async def run(self, stream, connection, lan, device):
        worker = asyncio.create_task(stream(connection, lan, device, on_video=self.video,
                                            tunnel_factory=self.tunnel(device)))
        finished = asyncio.create_task(self.done.wait())
        try:
            await asyncio.wait((worker, finished), return_when=asyncio.FIRST_COMPLETED)
            if worker.done():
                worker.result()
        finally:
            worker.cancel()
            finished.cancel()
            await asyncio.gather(worker, finished, return_exceptions=True)
            if self.deadline:
                self.deadline.cancel()
        if self.clip:
            if self.size > 48 * 1024 * 1024:
                raise BackendProtocolError("SD clip exceeds the 48 MiB playback limit")
            if self.result is None:
                raise MissingPlaybackReply("No SD playback reply after reconnecting. Try again later.")
            if self.error:
                raise BackendProtocolError(f"Camera declined SD playback (code {self.result})")
        elif self.error or self.result is None:
            raise BackendProtocolError("Missing or invalid SD calendar reply")


def remux(frames, output):
    """Copy encoded access units with the camera's playback timestamps."""
    import av

    with av.open(io.BytesIO(frames[0][1]), format="h264") as source, av.open(str(output), "w") as dest:
        track = dest.add_stream_from_template(source.streams.video[0], opaque=True)
        for stamp, data in frames:
            packet = av.Packet(data)
            packet.stream = track
            packet.pts = packet.dts = stamp
            packet.time_base = Fraction(1, 1000)
            dest.mux(packet)


class DirectCard(SdCard):
    def __init__(self, relay):
        super().__init__(())
        self.relay = relay
        self._queue = asyncio.Lock()
        self._pending = {}
        self._waiters = {}
        self._calendar = OrderedDict()
        self._known_months = set()
        self._tickets = OrderedDict()

    def _remember(self, key, result):
        self._calendar.pop(key, None)
        kind, day = key
        # Keep current-day results short-lived so new events appear promptly.
        ttl = 1800 if kind == "day" and day < dt_util.now().date() else 60
        now = monotonic()
        self._calendar[key] = (now + ttl, result)
        if len(self._calendar) > 64:
            for old, (expires, _) in list(self._calendar.items()):
                if expires <= now:
                    del self._calendar[old]
            if len(self._calendar) > 64:
                self._calendar.popitem(last=False)

    def _cached(self, key):
        """Keep recently viewed dates without extending their expiry."""
        if key not in self._calendar:
            return None
        expires, result = self._calendar[key]
        if expires <= monotonic():
            del self._calendar[key]
            return None
        self._calendar.move_to_end(key)
        return result

    async def _read(self, key, load):
        """Share pending reads and serialize distinct requests on one camera."""
        # The last viewer may have left while the session or MP4 is closing.
        # Wait for its done callback without inheriting or forwarding cancellation.
        while (previous := self._pending.get(key)) is not None and previous.cancelling():
            await asyncio.wait({previous})
        if self._closed:
            raise BackendUnavailable("The camera SD session is closed")
        if (cached := self._cached(key)) is not None:
            return cached

        async def run():
            async with self._queue:
                if (cached := self._cached(key)) is not None:
                    return cached
                result = await load(key[1])
                if key[0] != "clip":
                    self._remember(key, result)
                return result

        def finished(task):
            self._pending.pop(key, None)
            if not task.cancelled():
                task.exception()  # All waiting browsers may have disconnected.

        if key not in self._pending:
            if len(self._pending) >= 4:
                raise BackendUnavailable("Several SD requests are queued. Try again shortly.")
            task = self._pending[key] = asyncio.create_task(run())
            task.add_done_callback(finished)
        task = self._pending[key]
        self._waiters[task] = self._waiters.get(task, 0) + 1
        try:
            return await asyncio.shield(task)
        finally:
            self._waiters[task] -= 1
            if not self._waiters[task]:
                del self._waiters[task]
                if not task.done() and not task.cancelling():
                    task.cancel()

    def playback_ticket(self, clip):
        # Core can display a resolution error before handing a URL to the player.
        # A live viewer may be waiting behind an SD transfer already in progress.
        active = self._pending.get(("clip", clip))
        sharing = active is not None and active is self._request and not active.cancelling()
        if self.relay.feeds and clip not in self._clips and not sharing:
            raise BackendUnavailable(
                "Close live view on all devices and wait for Video connection to show idle "
                "before opening this recording. Cached recordings can still play."
            )
        # A URL always refers to the same selection, independent of completion order.
        for token, selected in self._tickets.items():
            if clip == selected:
                self._tickets.move_to_end(token)
                return token
        token = uuid4().hex
        self._tickets[token] = clip
        if len(self._tickets) > 128:
            self._tickets.popitem(last=False)
        return token

    def cached_recordings(self):
        """List only fully prepared files, most recently played first."""
        return [(path.stem, clip) for clip, path in reversed(self._clips.items())]

    async def playback_file(self, token):
        if token.startswith("cached-"):
            # An evicted local copy must never turn into a camera request.
            for clip, path in self._clips.items():
                if path.stem == token[7:]:
                    self._clips.move_to_end(clip)
                    return path
            return None
        if (clip := self._tickets.get(token)) is None:
            return None
        self._tickets.move_to_end(token)
        return self.saved(await self.prepare(clip))

    async def recorded_months(self, current):
        await self._read(("scan", current), self._scan)
        return sorted(self._known_months, reverse=True)

    async def check_year(self, year):
        anchor = date(year, 12, 1)
        self._calendar.pop(("scan", anchor), None)
        result = await self._read(("scan", anchor), self._scan)
        return {
            "months": sorted(d.isoformat()[:7] for d, days in result.items() if days),
            "months_checked": len(result),
            "unchecked_months": [m for m in range(1, 13) if date(year, m, 1) not in result],
        }

    async def _scan(self, anchor):
        async with self._session():
            op = Operation(month=anchor)
            cursor = anchor
            for _ in range(11):
                cursor = (cursor - timedelta(days=1)).replace(day=1)
                op.month_queue.insert(0, cursor)
            self._fresh_days(op)
            days = marked_days(anchor, await self.execute(op))
            results = {anchor: days, **op.month_results}
            for month, marked in results.items():
                self._record_month(month, marked)
                # Keep normal month prefetch when any day's index is missing.
                # A scan already confirmed the calendar for fully indexed months.
                if month == anchor or (marked and all(
                        self._cached(("day", day)) is not None for day in marked)):
                    self._remember(("month", month), tuple(reversed(marked)))
            for day, clips in op.index.items():
                self._remember(("day", day), clips)
            return results

    def _fresh_days(self, op):
        op.fresh_days = {d for (kind, d), (expires, _) in self._calendar.items()
                         if kind == "day" and expires > monotonic()}

    def _record_month(self, month, days):
        if days:
            self._known_months.add(month)
        else:
            self._known_months.discard(month)
        for key in list(self._calendar):
            kind, d = key
            if kind == "day" and d.replace(day=1) == month and d not in days:
                del self._calendar[key]
            elif kind == "month" and d == month and set(self._calendar[key][1]) != set(days):
                del self._calendar[key]

    async def month(self, month):
        return await self._read(("month", month.replace(day=1)), super().month)

    def cached_day(self, day):
        """Return a fresh listing or None without starting or joining a read."""
        return None if self._closed else self._cached(("day", day))

    async def report_day(self, target, selected=None):
        """Refresh a stale day and fetch one matching short clip before disconnecting."""
        day = target.date()
        self._calendar.pop(("day", day), None)

        async def load(day):
            async with self._session():
                # The transport thread must never access the mutable file cache.
                cached = frozenset(self._clips) | {selected}
                op = Operation(day=day, report_time=target, cached=cached)
                try:
                    await self.execute(op)
                    if op.clip:
                        await self._store_clip(op.clip, op)
                except (BackendUnavailable, BackendProtocolError):
                    if op.listing is None or not op.clip:
                        raise
                    # Keep the listing. The ordinary prepare path retries playback
                    # in a fresh session, without retaining partial frames.
                if op.listing is None:
                    raise BackendProtocolError("Missing SD day listing")
                return op.listing

        return await self._read(("day", day), load)

    async def day(self, day):
        return await self._read(("day", day), super().day)

    async def close(self):
        self._closed = True
        tasks = tuple(self._pending.values())
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._calendar.clear()
        self._tickets.clear()
        self._known_months.clear()
        await super().close()

    async def execute(self, operation):
        if self.relay.channel.locked() or self.relay.feeds or self.relay.closed:
            raise BackendUnavailable("Close live view before accessing the camera SD card")
        limit = 35
        if operation.clip:
            limit += operation.clip.seconds
        elif operation.report_time is not None:
            limit += MAX_JOINED_SECONDS
        try:
            async with self.relay.channel, asyncio.timeout(limit):
                await self.relay.session(None, operation)
        except (BackendProtocolError, BackendUnavailable):
            raise
        except Exception:
            raise BackendUnavailable("Camera SD request failed") from None
        return operation.result

    async def _timeline(self, option, field, value, *flags):
        async with self._session():
            if field == "month":
                month = date.fromisoformat(value + "-01")
                op = Operation(month=month)
                self._fresh_days(op)
                days = marked_days(month, await self.execute(op))
                self._record_month(month, days)
                for day, clips in op.index.items():
                    self._remember(("day", day), clips)
                return {"days": [d.day for d in days]}
            return {"intervals": await self.execute(Operation(day=date.fromisoformat(value)))}

    def cached_file(self, clip):
        """Return a completed local copy without starting a transfer."""
        if cached := self._clips.get(clip):
            self._clips.move_to_end(clip)
        return cached

    async def prepare(self, clip):
        if cached := self.cached_file(clip):
            return cached.stem
        return await self._read(("clip", clip), self._prepare)

    async def _prepare(self, clip):
        # A queued report lookup may have populated the cache while waiting.
        if cached := self.cached_file(clip):
            return cached.stem
        async with self._session():
            op = Operation(clip=clip)
            try:
                await self.execute(op)
            except MissingPlaybackReply:
                # Recheck channel ownership and never mix frames across sessions.
                op.frames.clear()
                await asyncio.sleep(0.5)
                op = Operation(clip=clip)
                await self.execute(op)
            return await self._store_clip(clip, op)

    async def _store_clip(self, clip, op):
        if len(op.frames) < 2 or op.frames[-1][0] < clip.seconds * 1000 - 750:
            raise BackendUnavailable("Incomplete SD recording")
        if self._directory is None:
            self._directory = await asyncio.to_thread(TemporaryDirectory, prefix="iegeek-sd-")
        path = Path(self._directory.name) / f"{uuid4().hex}.mp4"
        try:
            worker = asyncio.create_task(asyncio.to_thread(remux, op.frames, path))
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                # The thread still owns the output until the MP4 is closed.
                await asyncio.gather(worker, return_exceptions=True)
                await asyncio.to_thread(path.unlink, missing_ok=True)
                raise
        except Exception:
            await asyncio.to_thread(path.unlink, missing_ok=True)
            raise BackendProtocolError("Cannot prepare SD recording") from None
        self._clips[clip] = path
        if len(self._clips) > MAX_CACHED_CLIPS:
            _, old = self._clips.popitem(last=False)
            await asyncio.to_thread(old.unlink, missing_ok=True)
        return path.stem
