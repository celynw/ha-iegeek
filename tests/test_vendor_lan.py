import asyncio
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from custom_components.iegeek.runtime.vendor_lan import direct_session
from custom_components.iegeek.runtime.vendor_media import _stream_direct


class DirectSessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.option = dict(coturn_ip="1.1.1.1", coturn_port=9100, username="test", pwd="fixture")
        self.lan = Mock(bind_ip="192.0.2.1")
        self.lan.wake_sock.getsockname.return_value = ("192.0.2.1", 16685)
        self.factory = Mock()
        self.turn = self.factory.return_value
        self.turn.local_port = 12345
        self.turn.mapped_ip, self.turn.mapped_port = "192.0.2.2", 12346
        self.turn.relay_ip, self.turn.relay_port = "192.0.2.3", 12347
        self.offer = AsyncMock(return_value="offer")
        self.candidate_complete = AsyncMock()

    async def negotiate(self, local, prepare, timeout):
        self.assertEqual(local, {"ip": ["192.0.2.1"], "port": 16685})
        self.assertEqual(await prepare(self.option), "offer")
        return "answer"

    def session(self):
        return direct_session(self, self.lan, self.factory, self.offer)

    async def test_direct_only(self):
        original = self.lan.sock
        async with self.session() as answer:
            self.assertEqual(answer, "answer")
            original.close.assert_called_once()
            self.assertIs(self.lan.sock, self.turn.sock.dup.return_value)
            self.assertEqual(self.lan.relay_port, 12347)
            self.assertEqual(self.lan.local_port, 12345)
            self.assertEqual(self.lan.mapped_ip, "192.0.2.2")
            self.turn.close.assert_not_called()
        self.turn.close.assert_called_once()
        self.lan.close.assert_called_once()
        self.turn.create_permission.assert_not_called()
        self.turn.channel_bind.assert_not_called()
        self.turn.send_to_peer.assert_not_called()

    async def test_invalid_endpoint(self):
        self.option["coturn_ip"] = "127.0.0.1"
        with self.assertRaises(ValueError):
            async with self.session():
                self.fail()
        self.factory.assert_not_called()
        self.lan.close.assert_called_once()

    async def test_failed_allocation(self):
        self.turn.allocate.return_value = False
        with self.assertRaises(ConnectionError):
            async with self.session():
                self.fail()
        self.offer.assert_not_called()
        self.turn.close.assert_called_once()
        self.lan.close.assert_called_once()

    async def test_cancel_during_allocation(self):
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        finish = threading.Event()

        def allocate():
            loop.call_soon_threadsafe(started.set)
            return finish.wait(3)

        self.turn.allocate.side_effect = allocate
        task = asyncio.create_task(self.session().__aenter__())
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        finish.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.turn.close.assert_called_once()
        self.lan.close.assert_called_once()

    async def test_media_completes_offer_and_candidate(self):
        def create_streamer(signaling, transport):
            self.assertIs(transport, self.lan)

            def run():
                self.assertEqual(signaling.send_offer("camera", "offer"), {"sdp": "answer"})
                signaling.send_candidate_complete("camera")
                return 15, 2048

            return SimpleNamespace(run_session=run, request_stop=Mock())

        outcome = await _stream_direct(self, self.lan, self.factory, create_streamer, timeout=2)
        self.assertEqual(outcome, (15, 2048))
        self.candidate_complete.assert_awaited_once_with(1, 1)
        self.turn.close.assert_called_once()
        self.lan.close.assert_called_once()

    async def test_media_negotiation_failure_releases_worker_waiting_for_answer(self):
        exited = threading.Event()

        async def negotiate(local, prepare, *, timeout):
            self.assertEqual(await prepare(self.option), "offer")
            raise ConnectionError("Camera did not answer")

        self.negotiate = negotiate

        def create_streamer(signaling, _transport):
            def run():
                try:
                    signaling.send_offer("camera", "offer")
                finally:
                    exited.set()

            return SimpleNamespace(run_session=run, request_stop=Mock())

        with self.assertRaisesRegex(ConnectionError, "did not answer"):
            await _stream_direct(self, self.lan, self.factory, create_streamer, timeout=2)
        self.assertTrue(exited.is_set())
        self.turn.close.assert_called_once()
        self.lan.close.assert_called_once()

    async def test_cancel_stops_media_before_releasing_transport(self):
        loop = asyncio.get_running_loop()
        streaming = asyncio.Event()
        stop = threading.Event()
        calls = []
        self.lan.close.side_effect = lambda: calls.append("transport closed")
        self.turn.close.side_effect = lambda: calls.append("allocation closed")

        def create_streamer(signaling, _transport):
            def run():
                signaling.send_offer("camera", "offer")
                loop.call_soon_threadsafe(streaming.set)
                self.assertTrue(stop.wait(3))
                calls.append("media exited")

            return SimpleNamespace(run_session=run, request_stop=stop.set)

        task = asyncio.create_task(
            _stream_direct(self, self.lan, self.factory, create_streamer, timeout=2)
        )
        await asyncio.wait_for(streaming.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(calls, ["media exited", "transport closed", "allocation closed"])
