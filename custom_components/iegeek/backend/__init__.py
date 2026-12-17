"""Status, startup preferences, wake reports and saved media on the local host."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import stat
from typing import Literal

from ._control import unix_request
from .startup import OPTIONS


class BackendUnavailable(RuntimeError):
    """The local router or media directory is inaccessible."""


class BackendProtocolError(RuntimeError):
    """The router returned an invalid response."""


@dataclass(frozen=True)
class DiagnosticReading:
    value: int
    observed_at: float


@dataclass(frozen=True)
class BatteryReading(DiagnosticReading):
    """A reported battery measurement or charge status."""


@dataclass(frozen=True)
class SDCardReading:
    status: int
    total_capacity: str | None
    free_capacity: str | None
    observed_at: float


@dataclass(frozen=True)
class CameraClock:
    observed_at: float
    offset_seconds: float

    @property
    def within_sd_matching_range(self):
        return abs(self.offset_seconds) < 86400


@dataclass(frozen=True)
class CameraStatus:
    mode: Literal["offline", "dormancy", "online"]
    camera_active: bool
    camera_id: str | None
    wake_reason: str | None = None
    battery_percent: BatteryReading | None = None
    battery_voltage_mv: BatteryReading | None = None
    battery_charge_status: BatteryReading | None = None
    sd_card: SDCardReading | None = None
    wifi_strength: DiagnosticReading | None = None
    firmware_version: str | None = None
    startup_preferences: dict[str, str | None] | None = None
    camera_clock: CameraClock | None = None
    wake_observed_at: float | None = None
    night_ack: DiagnosticReading | None = None

    @property
    def available(self):
        return self.mode != "offline"


def _diagnostic_reading(record, low, high, reading_type=DiagnosticReading):
    if not isinstance(record, dict):
        return None
    value, observed_at = record.get("value"), record.get("observed_at")
    if (type(value) is int and low <= value <= high
            and type(observed_at) in (int, float) and 0 < observed_at < 253402300800):
        return reading_type(value, float(observed_at))
    return None


def _sd_card_reading(record):
    if not isinstance(record, dict):
        return None
    status, observed_at = record.get("status"), record.get("observed_at")
    if (type(status) is not int or status not in range(9)
            or type(observed_at) not in (int, float) or not 0 < observed_at < 253402300800):
        return None
    total, free = record.get("total_capacity"), record.get("free_capacity")
    return SDCardReading(
        status,
        total if isinstance(total, str) and total.strip() else None,
        free if isinstance(free, str) and free.strip() else None,
        float(observed_at),
    )


@dataclass(frozen=True)
class WakeCursor:
    sequence: int
    store_id: str | None = None


@dataclass(frozen=True)
class WakeReport:
    sequence: int
    observed_at: float
    source: str
    type: str
    camera_clock: CameraClock | None = None


@dataclass(frozen=True)
class WakePage:
    reports: tuple[WakeReport, ...]
    cursor: WakeCursor
    has_more: bool = False
    cursor_reset: bool = False
    history_gap: bool = False


@dataclass(frozen=True)
class CompletedMedia:
    report: WakeReport
    snapshot: Path | None
    clip: Path | None
    capture_started_at: float | None = None
    clip_full_length: bool | None = None
    requested_video_seconds: int | None = None
    camera_video_seconds: float | None = None
    audio_saved: bool | None = None
    audio_silent: bool | None = None
    first_video_delay_seconds: float | None = None
    first_frame_saturation: float | None = None


def _sequence(value, minimum):
    return type(value) is int and minimum <= value < 2**63


def _timestamp(value):
    return type(value) in (int, float) and 0 <= value < float("inf")


def _camera_clock(sample):
    if isinstance(sample, dict):
        observed_at = sample.get("observed_at")
        offset = sample.get("offset_seconds")
        if (_timestamp(observed_at) and observed_at < 253402300800
                and type(offset) in (int, float) and -float("inf") < offset < float("inf")):
            return CameraClock(observed_at, offset)
    return None


def _file(path):
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise BackendUnavailable("Could not inspect saved media") from exc
    return info if stat.S_ISREG(info.st_mode) and info.st_size else None


class LocalBackend:
    """Synchronous adapter for the NAS. Call from an executor in an async UI."""

    def __init__(self, private_directory, *, socket_path=None, timeout=2.0):
        self.directory = Path(private_directory)
        self.socket_path = (Path(socket_path) if socket_path is not None
                            else self.directory / "camera_local_control.sock")
        self.timeout = timeout

    def _request(self, command):
        try:
            reply = unix_request(self.socket_path, command, self.timeout)
        except OSError as exc:
            raise BackendUnavailable("Local camera router is unavailable") from exc
        except ValueError as exc:
            raise BackendProtocolError("Could not decode local router reply") from exc
        if not isinstance(reply, dict) or reply.get("ok") is not True:
            raise BackendProtocolError("Local router rejected the request")
        return reply

    def save_startup_preference(self, name, option):
        if option not in OPTIONS.get(name, {}):
            raise ValueError("Unsupported startup preference")
        reply = self._request({"startup_preference": name, "option": option})
        stored = reply.get("startup_preferences")
        if not isinstance(stored, dict) or stored.get(name) != option:
            raise BackendProtocolError("Router did not confirm the saved preference")

    def status(self):
        reply = self._request({"status": True})
        mode = reply.get("camera_mode")
        active = reply.get("camera_active")
        camera_id = reply.get("camera_id")
        if (mode not in ("offline", "dormancy", "online") or type(active) is not bool
                or (camera_id is not None and not isinstance(camera_id, str))):
            raise BackendProtocolError("Invalid camera status")
        probe = reply.get("last_wake_probe")
        reason = probe.get("wake_type") if isinstance(probe, dict) and probe.get("ok") is True else None
        if not isinstance(reason, str) or not reason:
            reason = None
        observed = probe.get("observed_at") if reason else None
        battery = reply.get("battery")
        if not isinstance(battery, dict):
            battery = {}
        firmware = reply.get("firmware_version")
        firmware = firmware.strip() if isinstance(firmware, str) and firmware.isprintable() else None
        prefs = reply.get("startup_preferences")
        # Older routers advertise only the original two or six preferences.
        supported = ({"pir_sensitivity", "sd_duration"}, set(OPTIONS) - {"general_motion"}, set(OPTIONS))
        if not isinstance(prefs, dict) or set(prefs) not in supported or any(
            value is not None and (not isinstance(value, str) or value not in OPTIONS[key])
            for key, value in prefs.items()
        ):
            prefs = None
        return CameraStatus(
            mode, active, camera_id, reason,
            startup_preferences=prefs,
            night_ack=_diagnostic_reading(reply.get("night_ack"), 0, 2),
            wake_observed_at=observed if _timestamp(observed) and observed < 253402300800 else None,
            battery_percent=_diagnostic_reading(battery.get("percent"), 0, 100, BatteryReading),
            battery_voltage_mv=_diagnostic_reading(battery.get("voltage_mv"), 1, 100_000, BatteryReading),
            battery_charge_status=_diagnostic_reading(battery.get("charge_status"), 0, 2, BatteryReading),
            sd_card=_sd_card_reading(reply.get("sd_card")),
            wifi_strength=_diagnostic_reading(reply.get("wifi_strength"), 0, 100),
            firmware_version=firmware or None,
            camera_clock=_camera_clock(reply.get("camera_clock")),
        )

    def live_wake_sample(self):
        """Read 810 only within an established live session, bracketed by C1."""
        clock = self.status().camera_clock
        if clock is None:
            return None
        reply = self._request({"get_camera_property": 810})
        properties = reply.get("properties")
        try:
            diagnostic = json.loads(properties["810"])
        except (KeyError, TypeError, ValueError) as exc:
            raise BackendProtocolError("Invalid live wake diagnostic") from exc
        after = self.status().camera_clock
        if not isinstance(diagnostic, dict) or after != clock:
            return None
        return clock.observed_at, diagnostic.get("wakeup_type")

    def poll_events(self, cursor=None):
        """Start at the current head, or return the next page after a saved cursor.

        Save the returned cursor after processing the page. On a store reset
        this starts at the new head and signals the reset without replaying it.
        A retention gap signals lost history and still returns the retained page.
        """
        if cursor is not None and not _sequence(cursor.sequence, 0):
            raise ValueError("Event cursor must have a nonnegative sequence")
        after = cursor.sequence if cursor is not None else 0
        reply = self._request({"motion_events_after": after})
        latest = reply.get("latest_sequence")
        oldest = reply.get("oldest_sequence")
        store_id = reply.get("store_id")
        rows = reply.get("events")
        if (not _sequence(latest, 0) or not isinstance(rows, list)
                or (store_id is not None and not isinstance(store_id, str))
                or (latest == 0 and oldest is not None)
                or (latest > 0 and (not _sequence(oldest, 1) or oldest > latest))):
            raise BackendProtocolError("Invalid wake event page")
        head = WakeCursor(latest, store_id)
        if cursor is None:
            return WakePage((), head)
        if after > latest or (cursor.store_id and store_id and cursor.store_id != store_id):
            return WakePage((), head, cursor_reset=True)

        reports = []
        sequence = after
        for row in rows:
            if not isinstance(row, dict):
                raise BackendProtocolError("Invalid wake report")
            next_sequence = row.get("sequence")
            observed_at = row.get("observed_at")
            source = row.get("source")
            kind = row.get("type")
            if (not _sequence(next_sequence, sequence + 1) or next_sequence > latest
                    or not _timestamp(observed_at)
                    or not isinstance(source, str) or not isinstance(kind, str)):
                raise BackendProtocolError("Invalid wake report")
            clock = _camera_clock(row.get("camera_clock"))
            reports.append(WakeReport(next_sequence, observed_at, source, kind, clock))
            sequence = next_sequence
        if not reports and after < latest:
            raise BackendProtocolError("Wake event page omitted retained reports")
        return WakePage(tuple(reports), WakeCursor(sequence, store_id), sequence < latest,
                        history_gap=oldest is not None and after < oldest - 1)

    def recent_wakes(self):
        """Return the latest page of local reports, newest first, independent of media."""
        head = self.poll_events().cursor
        if not head.sequence:
            return ()
        page = self.poll_events(WakeCursor(max(0, head.sequence - 100), head.store_id))
        if page.cursor_reset:
            raise BackendUnavailable("Wake history changed during lookup")
        return tuple(reversed(page.reports[-100:]))

    def latest_wake(self):
        """Read the head report independently of NAS capture and delivery."""
        head = self.poll_events().cursor
        if not head.sequence:
            return None
        page = self.poll_events(WakeCursor(head.sequence - 1, head.store_id))
        if page.cursor_reset or not page.reports or page.reports[0].sequence != head.sequence:
            raise BackendUnavailable("Wake history changed during lookup")
        return page.reports[0]

    def wake_history(self, start, end):
        """Read retained reports in [start, end) without advancing the live cursor."""
        head = self.poll_events().cursor
        cursor = WakeCursor(0, head.store_id)
        reports = []
        while cursor.sequence < head.sequence:
            page = self.poll_events(cursor)
            if page.cursor_reset or (not page.has_more and page.cursor.sequence < head.sequence):
                raise BackendUnavailable("Wake history changed during lookup")
            reports.extend(report for report in page.reports
                           if report.sequence <= head.sequence and start <= report.observed_at < end)
            cursor = page.cursor
        return sorted(reports, key=lambda report: (report.observed_at, report.sequence))

    def media_for(self, report):
        """Look up finalized files associated with a specific wake report."""
        if not _sequence(report.sequence, 1) or not _timestamp(report.observed_at):
            raise ValueError("Invalid wake report identity")
        name = f"event-{report.sequence}"
        snapshot = self.directory / "snapshots" / f"{name}.jpg"
        clip = self.directory / "recordings" / f"{name}.mp4"
        sidecar = clip.with_suffix(".json")
        snapshot_info = _file(snapshot)
        clip_info = _file(clip)
        if snapshot_info is None and clip_info is None:
            return None
        if _file(sidecar):
            try:
                metadata = json.loads(sidecar.read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                return None
            except OSError as exc:
                raise BackendUnavailable("Could not read event recording metadata") from exc
            if (not isinstance(metadata, dict) or metadata.get("event_sequence") != report.sequence
                    or metadata.get("event_observed_at") != report.observed_at):
                return None
            started = metadata.get("capture_started_at")
            complete = metadata.get("video_complete")
            requested = metadata.get("requested_video_seconds")
            span = metadata.get("camera_video_seconds")
            audio = metadata.get("audio_saved")
            silent = metadata.get("audio_silent")
            saturation = metadata.get("first_frame_saturation")
            delay = metadata.get("first_video_delay_seconds")
            return CompletedMedia(report, snapshot if snapshot_info else None,
                                  clip if clip_info else None,
                                  started if _timestamp(started) else None,
                                  complete if clip_info and type(complete) is bool else None,
                                  requested if clip_info and type(requested) is int and 1 <= requested <= 60 else None,
                                  span if clip_info and _timestamp(span) and span <= 180 else None,
                                  audio if clip_info and type(audio) is bool else None,
                                  silent if clip_info and audio is True and type(silent) is bool else None,
                                  delay if clip_info and _timestamp(delay) else None,
                                  saturation if clip_info and type(saturation) in (int, float)
                                  and 0 <= saturation <= 182 else None)
        if clip_info:
            # The writer links the clip and JPEG before publishing the sidecar.
            return None
        if snapshot_info and snapshot_info.st_mtime >= report.observed_at:
            return CompletedMedia(report, snapshot, None)
        return None

    def latest_media(self):
        """Return the newest wake with saved media, including after failed captures."""
        sequences = self._saved_sequences((("snapshots", ".jpg"), ("recordings", ".mp4")))
        for sequence in sorted(sequences, reverse=True):
            if media := self._media_at_sequence(sequence):
                return media
        return None

    def latest_clip(self):
        """Return the newest validated NAS clip, even after a snapshot-only wake."""
        sequences = self._saved_sequences((("recordings", ".mp4"),))
        for sequence in sorted(sequences, reverse=True):
            if media := self.saved_clip(sequence):
                return media
        return None

    def saved_clips(self):
        """Return validated recordings in descending wake sequence order."""
        sequences = self._saved_sequences((("recordings", ".mp4"),))
        if not sequences:
            return ()
        last_sequence = max(sequences)
        cursor = WakeCursor(min(sequences) - 1)
        clips = []
        while True:
            page = self.poll_events(cursor)
            if page.cursor_reset:
                return ()
            for report in page.reports:
                if report.sequence in sequences:
                    media = self.media_for(report)
                    if media is not None and media.clip is not None:
                        clips.append(media)
            if not page.has_more or page.cursor.sequence >= last_sequence:
                break
            cursor = page.cursor
        return tuple(reversed(clips))

    def saved_clip(self, sequence):
        """Look up a recording through its retained wake report."""
        media = self._media_at_sequence(sequence)
        return media if media is not None and media.clip is not None else None

    def _media_at_sequence(self, sequence):
        if _sequence(sequence, 1):
            page = self.poll_events(WakeCursor(sequence - 1))
            if page.reports and page.reports[0].sequence == sequence:
                return self.media_for(page.reports[0])
        return None

    def _saved_sequences(self, sources):
        sequences = set()
        for directory, extension in sources:
            try:
                for path in (self.directory / directory).iterdir():
                    if path.suffix != extension:
                        continue
                    match = re.fullmatch(r"event-([1-9][0-9]{0,18})", path.stem)
                    if match and _sequence(int(match[1]), 1):
                        sequences.add(int(match[1]))
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise BackendUnavailable("Could not list saved event media") from exc
        return sequences
