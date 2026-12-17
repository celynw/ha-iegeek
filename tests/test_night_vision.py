import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from custom_components.iegeek.backend import active_setting, night_vision as night


class NightVisionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def inline(function, *args):
            return function(*args)

        self.enterContext(patch.object(asyncio, "to_thread", inline))

    async def test_ack_only_after_active_and_no_readback(self):
        for mode, value in night.MODES.items():
            calls = []

            def request(path, command, timeout):
                calls.append(command)
                if len(calls) == 1:
                    return {"properties": {"114": 1}}
                return {"ok": True, "requested": value, "camera_acknowledged": True}

            with patch.object(active_setting, "unix_request", request), patch.object(asyncio, "sleep", AsyncMock()):
                await active_setting._send(Path("socket"), {"full_color_mode_ack_only": value}, value)
            self.assertEqual(calls, [{"get_camera_property": 114}, {"full_color_mode_ack_only": value}])

    async def test_unavailable_and_wrong_ack(self):
        for replies in ([{}], [{"properties": {"114": 0}}],
                        [{"properties": {"114": 1}}, {"ok": True, "requested": 2,
                                                      "camera_acknowledged": True}]):
            with patch.object(active_setting, "unix_request", side_effect=replies), \
                    patch.object(asyncio, "sleep", AsyncMock()), self.assertRaises(ConnectionError):
                await active_setting._send(Path("socket"), {"full_color_mode_ack_only": 1}, 1)

    async def test_busy_stream_cannot_write(self):
        @asynccontextmanager
        async def busy(command):
            stream = asyncio.StreamReader()
            stream.feed_eof()
            yield stream

        with patch.object(active_setting, "open_live_capture", busy), \
                patch.object(active_setting, "_send") as send:
            with self.assertRaises(EOFError):
                await night.request_mode(Path("."), ("fixture",), "full_color")
            send.assert_not_called()
