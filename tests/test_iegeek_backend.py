import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from custom_components.iegeek.backend import (
    BackendProtocolError, BackendUnavailable, CameraClock, LocalBackend, WakeCursor, WakeReport,
)
from custom_components.iegeek.backend._control import unix_request


def wake(sequence):
    return WakeReport(sequence, 120.5 + sequence, "camera_pir_wake", "pir_wake")


class RouterFixture:
    def __init__(self):
        self.reports = [wake(1), wake(2)]
        self.store_id = "first-store"
        self.mode = "dormancy"
        self.available = True
        self.commands = []

    def request(self, path, command, timeout):
        self.commands.append(command)
        if not self.available:
            raise TimeoutError
        if command == {"status": True}:
            return {"ok": True, "camera_mode": self.mode, "camera_active": False,
                    "camera_id": "fixture-camera"}
        if set(command) != {"motion_events_after"}:
            raise AssertionError(f"Unexpected router request {command}")
        after = command["motion_events_after"]
        return {
            "ok": True,
            "store_id": self.store_id,
            "oldest_sequence": self.reports[0].sequence if self.reports else None,
            "latest_sequence": self.reports[-1].sequence if self.reports else 0,
            "events": [vars(row) for row in self.reports if row.sequence > after][:100],
        }


class BackendTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.directory / "snapshots").mkdir()
        (self.directory / "recordings").mkdir()
        self.router = RouterFixture()
        self.enterContext(patch("custom_components.iegeek.backend.unix_request", self.router.request))
        self.backend = LocalBackend(self.directory)

    def test_dormancy_is_available_and_router_failure_is_distinct(self):
        status = self.backend.status()
        self.assertTrue(status.available)
        self.assertEqual(status.mode, "dormancy")
        self.assertFalse(status.camera_active)
        self.assertEqual(status.camera_id, "fixture-camera")
        self.router.mode = "offline"
        self.assertFalse(self.backend.status().available)
        self.router.available = False
        with self.assertRaises(BackendUnavailable):
            self.backend.status()
        self.assertEqual(self.router.commands, [{"status": True}] * 3)

    def test_history_pages_retained_rows_and_respects_time_bounds(self):
        self.router.reports = [wake(i) for i in range(21, 250)]
        cursor = self.backend.poll_events().cursor
        result = self.backend.wake_history(141.5, 344.5)
        self.assertEqual(result, [wake(i) for i in range(21, 224)])
        self.assertEqual(self.backend.poll_events(cursor).reports, ())

    def test_history_rejects_a_store_replacement(self):
        original = self.router.request
        def replaced(path, command, timeout):
            reply = original(path, command, timeout)
            self.router.store_id = "replacement"
            return reply
        with patch("custom_components.iegeek.backend.unix_request", side_effect=replaced):
            with self.assertRaises(BackendUnavailable):
                self.backend.wake_history(0, 200)

    def test_start_at_head_and_resume_without_replaying_after_disconnect(self):
        initial = self.backend.poll_events()
        self.assertEqual(initial.cursor, WakeCursor(2, "first-store"))
        self.assertEqual(initial.reports, ())
        self.router.reports.append(wake(3))
        self.router.available = False
        with self.assertRaises(BackendUnavailable):
            self.backend.poll_events(initial.cursor)
        self.router.available = True
        restarted = LocalBackend(self.directory)
        page = restarted.poll_events(initial.cursor)
        self.assertEqual(page.reports, (wake(3),))
        self.assertEqual(restarted.poll_events(page.cursor).reports, ())

    def test_page_limits_and_retained_history_gap(self):
        self.router.reports = [wake(sequence) for sequence in range(5, 110)]
        first = self.backend.poll_events(WakeCursor(2, "first-store"))
        self.assertTrue(first.history_gap)
        self.assertEqual(len(first.reports), 100)
        self.assertTrue(first.has_more)
        second = self.backend.poll_events(first.cursor)
        self.assertEqual(second.reports, tuple(wake(sequence) for sequence in range(105, 110)))
        self.assertFalse(second.history_gap)
        self.assertFalse(second.has_more)

    def test_recent_wakes_read_only_latest_page_without_nas_files(self):
        self.router.reports = [wake(sequence) for sequence in range(1, 205)]
        self.assertEqual(self.backend.recent_wakes(), tuple(wake(n) for n in range(204, 104, -1)))
        self.assertEqual(self.router.commands, [
            {"motion_events_after": 0}, {"motion_events_after": 104},
        ])

    def test_wake_reports_preserve_optional_registration_clock(self):
        cursor = WakeCursor(0, "first-store")
        reply = self.router.request(None, {"motion_events_after": 0}, 2)
        reply["events"][0]["camera_clock"] = {"observed_at": 120, "offset_seconds": -1.25}
        reply["events"][1].pop("camera_clock")
        with patch("custom_components.iegeek.backend.unix_request", return_value=reply):
            first, second = self.backend.poll_events(cursor).reports
        self.assertEqual(first.camera_clock, CameraClock(120, -1.25))
        self.assertIsNone(second.camera_clock)

    def test_wake_timestamp_requires_a_successful_reason(self):
        reply = self.router.request(None, {"status": True}, 2)
        probe = reply["last_wake_probe"] = {"ok": True, "wake_type": "by APP"}
        with patch("custom_components.iegeek.backend.unix_request", return_value=reply):
            for stamp in (None, True, -1, "3", float("inf"), 253402300800):
                probe["observed_at"] = stamp
                self.assertIsNone(self.backend.status().wake_observed_at)
            probe["observed_at"] = 100.5
            self.assertEqual(self.backend.status().wake_observed_at, 100.5)
            probe["ok"] = False
            self.assertIsNone(self.backend.status().wake_observed_at)

    def test_status_validates_the_optional_camera_clock(self):
        reply = self.router.request(None, {"status": True}, 2)
        with patch("custom_components.iegeek.backend.unix_request", return_value=reply):
            self.assertIsNone(self.backend.status().camera_clock)
            reply["camera_clock"] = {"observed_at": 1797282577, "offset_seconds": -345674558}
            clock = self.backend.status().camera_clock
            self.assertEqual(clock, CameraClock(1797282577, -345674558))
            self.assertFalse(clock.within_sd_matching_range)
            reply["camera_clock"]["offset_seconds"] = float("inf")
            self.assertIsNone(self.backend.status().camera_clock)

    def test_database_replacement_is_detected_even_when_head_has_advanced(self):
        initial = self.backend.poll_events()
        self.router.reports = [wake(3), wake(4)]
        self.router.store_id = "replacement-store"
        page = self.backend.poll_events(initial.cursor)
        self.assertTrue(page.cursor_reset)
        self.assertEqual(page.reports, ())
        self.assertEqual(page.cursor, WakeCursor(4, "replacement-store"))

    def test_legacy_server_with_cursor_ahead_resets_without_replaying(self):
        self.router.store_id = None
        page = self.backend.poll_events(WakeCursor(9))
        self.assertTrue(page.cursor_reset)
        self.assertEqual(page.cursor, WakeCursor(2))
        self.assertEqual(page.reports, ())

    def test_malformed_page_is_rejected(self):
        reply = self.router.request(None, {"motion_events_after": 0}, 2)
        reply["events"][0]["sequence"] = 2
        with patch("custom_components.iegeek.backend.unix_request", return_value=reply):
            with self.assertRaises(BackendProtocolError):
                self.backend.poll_events(WakeCursor(0))

    def test_media_requires_finalized_sidecar_when_recording_is_present(self):
        image = self.directory / "snapshots/event-1.jpg"
        clip = self.directory / "recordings/event-1.mp4"
        image.write_bytes(b"jpeg")
        clip.write_bytes(b"mp4")
        sidecar = clip.with_suffix(".json")
        self.assertIsNone(self.backend.media_for(wake(1)))
        sidecar.write_text("{")
        self.assertIsNone(self.backend.media_for(wake(1)))

        sidecar.write_text(json.dumps({
            "event_sequence": 1, "event_observed_at": wake(1).observed_at,
            "capture_started_at": 122.25, "video_complete": False,
        }))
        self.assertIsNone(self.backend.media_for(wake(2)))
        self.assertIsNone(self.backend.media_for(WakeReport(1, 130.5, "camera_pir_wake", "pir_wake")))
        result = self.backend.latest_media()
        self.assertEqual(result.report, wake(1))
        self.assertEqual(result.snapshot, image)
        self.assertEqual(result.clip, clip)
        self.assertEqual(result.capture_started_at, 122.25)
        self.assertFalse(result.clip_full_length)
        (self.directory / "snapshots/event-2.jpg").write_bytes(b"newer jpeg")
        self.assertEqual(self.backend.latest_media().report, wake(2))
        self.assertEqual(self.backend.latest_clip(), result)

    def test_legacy_jpeg_is_available_without_recording_and_symlinks_are_ignored(self):
        image = self.directory / "snapshots/event-1.jpg"
        image.write_bytes(b"jpeg")
        alias = self.directory / "snapshots/event-2.jpg"
        alias.symlink_to(image)
        result = self.backend.latest_media()
        self.assertEqual(result.snapshot, image)
        self.assertIsNone(result.clip)
        self.assertIsNone(result.capture_started_at)
        self.assertIsNone(self.backend.media_for(wake(2)))
        self.assertIsNone(self.backend.media_for(WakeReport(1, image.stat().st_mtime + 1,
                                                            "camera_pir_wake", "pir_wake")))

    def test_saved_clips_read_across_pages_and_validate_sidecars(self):
        self.router.reports = [wake(sequence) for sequence in range(1, 205)]
        for sequence in (1, 2, 203, 204, 300):
            clip = self.directory / "recordings" / f"event-{sequence}.mp4"
            clip.write_bytes(b"mp4")
            clip.with_suffix(".json").write_text(json.dumps({
                "event_sequence": sequence,
                "event_observed_at": wake(sequence if sequence != 204 else 203).observed_at,
            }))
        self.assertEqual(
            [media.report.sequence for media in self.backend.saved_clips()], [203, 2, 1],
        )
        self.assertEqual(self.router.commands, [
            {"motion_events_after": 0}, {"motion_events_after": 100},
            {"motion_events_after": 200},
        ])
        self.assertIsNone(self.backend.saved_clip(204))
        self.assertEqual(self.backend.latest_clip().report, wake(203))

    def test_empty_media_directories_are_a_valid_result(self):
        self.assertIsNone(self.backend.latest_media())
        self.assertEqual(self.router.commands, [])


class ControlTransportTest(unittest.TestCase):
    def test_transport_sends_one_line_and_parses_router_reply(self):
        client = MagicMock()
        client.makefile.return_value = io.BytesIO(b'{"ok":true}\n')
        with patch("custom_components.iegeek.backend._control.socket.socket") as connect:
            connect.return_value.__enter__.return_value = client
            self.assertEqual(unix_request("/tmp/router.sock", {"status": True}, 2), {"ok": True})
        client.connect.assert_called_once_with("/tmp/router.sock")
        client.settimeout.assert_called_once_with(2)
        client.sendall.assert_called_once_with(b'{"status": true}\n')

    def test_transport_distinguishes_disconnect_from_truncated_reply(self):
        for data, error in ((b"", ConnectionError), (b'{"ok":true}', ValueError)):
            with self.subTest(data=data):
                with patch("custom_components.iegeek.backend._control.socket.socket") as connect:
                    client = connect.return_value.__enter__.return_value
                    client.makefile.return_value = io.BytesIO(data)
                    with self.assertRaises(error):
                        unix_request("/tmp/router.sock", {"status": True}, 2)
