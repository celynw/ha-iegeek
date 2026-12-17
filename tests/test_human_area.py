import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from custom_components.iegeek.backend import active_setting, human_area

CENTER = [40, 40, 50, 40, 60, 40, 60, 50, 60, 60, 50, 60, 40, 60, 40, 50]


class AreaTests(unittest.IsolatedAsyncioTestCase):
    def test_wire_format(self):
        self.assertEqual(human_area.encode_area(CENTER),
                         '[{"type":1,"points":[40,40,50,40,60,40,60,50,60,60,50,60,40,60,40,50]}]')
        self.assertEqual(human_area.encode_area([]), "[]")
        self.assertIn("0,100", human_area.encode_area([(x-40)*5 for x in CENTER]))

    async def test_mismatched_geometry_does_not_count_as_acknowledgment(self):
        async def inline(function, *args):
            return function(*args)

        value = human_area.encode_area(CENTER)
        replies = [{"properties": {"114": 1}},
                   {"ok": True, "camera_acknowledged": True, "requested": "[]"}]
        with patch.object(active_setting.asyncio, "to_thread", inline), \
                patch.object(active_setting, "unix_request", side_effect=replies) as send, \
                patch.object(active_setting.asyncio, "sleep", AsyncMock()):
            with self.assertRaises(ConnectionError):
                await active_setting._send(Path("socket"), {"set_human_area": CENTER}, value)
        self.assertEqual([call.args[1] for call in send.call_args_list],
                         [{"get_camera_property": 114}, {"set_human_area": CENTER}])

    async def test_invalid_shape_never_wakes_camera(self):
        crossed = CENTER.copy()
        crossed[0:2], crossed[8:10] = crossed[8:10], crossed[0:2]
        with patch.object(human_area, "request_setting", AsyncMock()) as send:
            for points in (None, "", {}, CENTER[:-1], crossed, [1]*16,
                           *([x] + CENTER[1:] for x in (True, 4.5, -1, 101, "5"))):
                with self.assertRaises(ValueError):
                    await human_area.request_area(Path("."), ("probe",), points)
            send.assert_not_called()
