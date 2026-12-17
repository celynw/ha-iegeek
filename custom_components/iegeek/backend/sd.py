"""Read the camera's SD timeline and prepare clips for authenticated playback."""

import asyncio
from calendar import monthrange
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from . import BackendProtocolError, BackendUnavailable, WakeReport
from .live import open_media_process

# This is the media stop limit supported by the local producer.
MAX_PLAYBACK_SECONDS = 120
MAX_CACHED_CLIPS = 4
PREFETCHED_DAY_TTL = 30
MAX_REGISTRATION_AGE_SECONDS = 30
WAKE_INTERVAL_START_WINDOW = timedelta(seconds=5)


@dataclass(frozen=True)
class SdClip:
    start: datetime
    seconds: int

    @classmethod
    def from_identifier(cls, identifier):
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}/[1-9][0-9]{0,2}", identifier):
            raise ValueError("Invalid SD clip identifier")
        start, seconds = identifier.split("/")
        duration = int(seconds)
        if duration > MAX_PLAYBACK_SECONDS:
            raise ValueError("Invalid SD clip duration")
        return cls(datetime.fromisoformat(start), duration)

    @property
    def identifier(self):
        return f"{self.start.isoformat()}/{self.seconds}"


def wake_camera_time(report: WakeReport) -> datetime | None:
    clock = report.camera_clock
    if (report.type != "pir_wake" or clock is None
            or not 0 <= report.observed_at - clock.observed_at <= MAX_REGISTRATION_AGE_SECONDS
            or not clock.within_sd_matching_range):
        return None
    try:
        return datetime.fromtimestamp(report.observed_at + clock.offset_seconds, UTC).replace(tzinfo=None)
    except (OverflowError, OSError, ValueError):
        return None


def _day_intervals(day, values):
    if not isinstance(values, list):
        raise ValueError("Invalid SD timeline intervals")
    intervals = set()
    for interval in values:
        if not isinstance(interval, str) or not re.fullmatch(r"[0-9]{6}-[0-9]{6}", interval):
            raise ValueError("Invalid SD timeline interval")
        first, last = interval.split("-")
        start = datetime.combine(day, time.fromisoformat(first))
        end = datetime.combine(day, time.fromisoformat(last))
        if end < start:
            end += timedelta(days=1)
        if end == start:
            end += timedelta(seconds=1)
        intervals.add((start, end))
    return intervals


def _day_clips(intervals):
    clips = []
    for start, end in intervals:
        while start < end:
            seconds = min(int((end - start).total_seconds()), MAX_PLAYBACK_SECONDS)
            clips.append(SdClip(start, seconds))
            start += timedelta(seconds=seconds)
    return sorted(set(clips), key=lambda clip: (clip.start, clip.seconds), reverse=True)


class SdCard:
    def __init__(self, command: tuple[str, ...]):
        self._command = command
        self._request = None
        self._closed = False
        self._directory = None
        self._clips: OrderedDict[SdClip, Path] = OrderedDict()
        self._prefetched_day: tuple[date, float, set[tuple[datetime, datetime]]] | None = None

    @asynccontextmanager
    async def _session(self):
        if self._closed or self._request is not None:
            raise BackendUnavailable("The camera's SD session is unavailable")
        self._request = asyncio.current_task()
        try:
            yield
        except (OSError, TimeoutError) as exc:
            raise BackendUnavailable("The camera's SD session could not be completed") from exc
        finally:
            self._request = None

    async def _timeline(self, option, field, value, *flags):
        command = (*self._command, "--duration", "30", option, value, *flags)
        async with self._session(), asyncio.timeout(40):
            async with open_media_process(command, stdout=asyncio.subprocess.PIPE) as process:
                output, _ = await process.communicate()
            if process.returncode:
                raise BackendUnavailable("The camera did not return an SD timeline")
            try:
                result = json.loads(output)
                if not isinstance(result, dict) or result.get(field) != value:
                    raise ValueError("Incorrect date in SD timeline")
                return result
            except ValueError as exc:
                raise BackendProtocolError("Invalid camera SD timeline") from exc

    async def month(self, month: date):
        result = await self._timeline(
            "--sd-days-in", "month", month.isoformat()[:7], "--prefetch-latest-sd-day",
        )
        days = result.get("days")
        last_day = monthrange(month.year, month.month)[1]
        if not isinstance(days, list) or not all(type(day) is int and 1 <= day <= last_day for day in days):
            raise BackendProtocolError("Invalid camera SD calendar")
        recorded_days = tuple(month.replace(day=day) for day in sorted(set(days), reverse=True))
        self._prefetched_day = None
        latest = result.get("latest")
        if recorded_days and isinstance(latest, dict) and latest.get("day") == recorded_days[0].isoformat():
            newest = recorded_days[0]
            try:
                intervals = _day_intervals(newest, latest.get("intervals"))
            except (ValueError, OverflowError):
                return recorded_days
            self._prefetched_day = (newest, monotonic() + PREFETCHED_DAY_TTL, intervals)
        return recorded_days

    async def _intervals_on(self, day: date):
        if not self._closed and self._prefetched_day is not None:
            cached_day, expires_at, intervals = self._prefetched_day
            fresh = monotonic() < expires_at
            if not fresh or day == cached_day:
                self._prefetched_day = None
            if fresh and day == cached_day:
                return intervals
        result = await self._timeline("--sd-recordings-on", "day", day.isoformat())
        try:
            return _day_intervals(day, result.get("intervals"))
        except (ValueError, OverflowError) as exc:
            raise BackendProtocolError("Invalid camera SD timeline") from exc

    async def day(self, day: date):
        return _day_clips(await self._intervals_on(day))

    async def match_wake(self, report: WakeReport, *, fresh=False) -> SdClip | None:
        if fresh:
            self._prefetched_day = None
        at = wake_camera_time(report)
        if at is None:
            return None
        earliest = max(datetime.min + WAKE_INTERVAL_START_WINDOW, at) - WAKE_INTERVAL_START_WINDOW
        intervals = await self._intervals_on(at.date())
        if earliest.date() != at.date():
            intervals = intervals | await self._intervals_on(earliest.date())
        matches = [(start, end) for start, end in intervals if earliest <= start <= at < end]
        if len(matches) != 1:
            return None
        start, end = matches[0]
        return SdClip(start, min(int((end - start).total_seconds()), MAX_PLAYBACK_SECONDS))

    async def prepare(self, clip: SdClip):
        if self._closed:
            raise BackendUnavailable("The camera's SD session is unavailable")
        if cached := self._clips.get(clip):
            self._clips.move_to_end(clip)
            return cached.stem

        wall_limit = clip.seconds + 35
        command = (*self._command, "--mpegts-stdout", "--duration", str(wall_limit),
                   "--sd-playback-at", clip.start.isoformat(),
                   "--stop-after-media-seconds", str(clip.seconds))
        async with self._session(), asyncio.timeout(wall_limit + 10):
            if self._directory is None:
                self._directory = await asyncio.to_thread(TemporaryDirectory, prefix="iegeek-sd-")
            output = Path(self._directory.name) / f"{uuid4().hex}.mp4"
            ffmpeg = ("ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0",
                      "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart",
                      str(output))
            try:
                read_fd, write_fd = os.pipe()
                with os.fdopen(read_fd, "rb") as source, os.fdopen(write_fd, "wb") as sink:
                    async with open_media_process(ffmpeg, stdin=source) as remux:
                        source.close()
                        async with open_media_process(command, stdout=sink) as producer:
                            sink.close()
                            if await producer.wait():
                                raise BackendUnavailable("The camera did not complete SD playback")
                        if await remux.wait():
                            raise BackendUnavailable("Could not prepare the camera's SD clip as an MP4")
                if len(self._clips) >= MAX_CACHED_CLIPS:
                    _, oldest = self._clips.popitem(last=False)
                    await asyncio.to_thread(oldest.unlink, missing_ok=True)
                self._clips[clip] = output
                return output.stem
            finally:
                if output not in self._clips.values():
                    await asyncio.to_thread(output.unlink, missing_ok=True)

    def saved(self, recording):
        return next((path for path in self._clips.values() if path.stem == recording), None)

    async def close(self):
        self._closed = True
        self._prefetched_day = None
        if task := self._request:
            if not task.cancelling():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._clips.clear()
        if self._directory is not None:
            await asyncio.to_thread(self._directory.cleanup)
            self._directory = None
