from datetime import UTC, datetime
import unittest
from unittest.mock import AsyncMock, call

from custom_components.iegeek.backend import CameraClock, WakeReport
from custom_components.iegeek.backend.sd import SdCard, SdClip


def wake(when, *, age=0.25, offset=-1.5, has_clock=True):
    estimated_camera_time = datetime.fromisoformat(when).replace(tzinfo=UTC).timestamp()
    observed = estimated_camera_time - offset
    clock = CameraClock(observed - age, offset) if has_clock else None
    return WakeReport(323, observed, "camera_pir_wake", "pir_wake", clock)


class SdEventMatchTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.card = SdCard(())
        self.card._timeline = AsyncMock()

    async def test_clockless_reset_and_stale_reports_do_not_wake_the_camera(self):
        for options in ({"has_clock": False}, {"offset": -315360000}, {"age": 45}):
            with self.subTest(options=options):
                report = wake("2026-12-08T09:56:13.863259", **options)
                self.assertIsNone(await self.card.match_wake(report))
        self.card._timeline.assert_not_awaited()

    async def test_matches_one_raw_interval_despite_duplicate_entries(self):
        self.card._timeline.return_value = {"intervals": ["095611-095621", "095611-095621"]}
        result = await self.card.match_wake(wake("2026-12-08T09:56:13.863259"))
        self.assertEqual(result, SdClip(datetime(2026, 12, 8, 9, 56, 11), 10))
        self.card._timeline.assert_awaited_once_with("--sd-recordings-on", "day", "2026-12-08")

    async def test_missing_ambiguous_and_split_intervals(self):
        for intervals in ([], ["095610-095620", "095611-095621"], ["095411-095821"]):
            with self.subTest(intervals=intervals):
                self.card._timeline.return_value = {"intervals": intervals}
                self.assertIsNone(await self.card.match_wake(wake("2026-12-08T09:56:13.863259")))

    async def test_after_midnight_matches_previous_day_interval(self):
        self.card._timeline.side_effect = [
            {"intervals": []}, {"intervals": ["235958-000008"]},
        ]
        result = await self.card.match_wake(wake("2026-12-08T00:00:00.500"))
        self.assertEqual(result, SdClip(datetime(2026, 12, 7, 23, 59, 58), 10))
        self.assertEqual(self.card._timeline.await_args_list, [
            call("--sd-recordings-on", "day", "2026-12-08"),
            call("--sd-recordings-on", "day", "2026-12-07"),
        ])
