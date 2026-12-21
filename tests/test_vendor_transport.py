import pytest

pytestmark = pytest.mark.usefixtures("socket_enabled")

import asyncio
import base64
import json
import unittest

try:
    from custom_components.iegeek.runtime import vendor_transport as vt
except ModuleNotFoundError as exc:
    if exc.name != "Crypto":
        raise
    vt = None


@unittest.skipIf(vt is None, "Use project virtualenv for PyCryptodome")
class TransportTest(unittest.IsolatedAsyncioTestCase):
    async def exchange(self, state):
        done = asyncio.get_running_loop().create_future()
        profile = vt.registration("fixture", brand="81", version="test", country="GB", sdk=15265)

        async def peer(reader, writer):
            async def send(cmd, body):
                if cmd == 198:
                    body = {"from": dict(node="webrtcsvr", domain="server", ip="192.0.2.1",
                                         port=1234, transport="tcp", type="binary"),
                            "to": {"domain": "client"},
                            "content": base64.b64encode(json.dumps(body).encode()).decode()}
                frame = vt.wire.build_frame(164, 178, cmd, json.dumps(body))
                writer.write(frame[:9])
                await writer.drain()
                await asyncio.sleep(0)
                writer.write(frame[9:])

            async def recv(cmd):
                actual, body = await vt.read_message(reader)
                self.assertEqual(actual, cmd)
                if cmd == 198:
                    return json.loads(base64.b64decode(body["content"]))
                return body

            try:
                self.assertEqual(await recv(193), profile)
                if state == "reject":
                    await send(193, dict(result="error", token="private"))
                else:
                    await send(193, dict(result="OK", uuid="client", token="fixture", hb=30))
                    self.assertEqual(await recv(198), {"cmd": "hello"})
                    await send(198, dict(cmd="hello", tag="tag"))
                    query = await recv(199)
                    route = dict(ip="192.0.2.1", port=18675)
                    await send(199, dict(query, sid="stale", status="offline"))
                    await send(199, dict(query, status=state, contact={"keepalive": route}))
                    wake = await recv(209)
                    if state == "dormancy":
                        self.assertIn("attach", wake["params"])
                        await send(209, dict(sid=wake["sid"], contact=route))
                        await send(199, dict(query, status="online", contact=route))
                    else:
                        self.assertNotIn("attach", wake["params"])
                        await recv(209)
                    option = await recv(198)
                    await send(198, dict(option, coturn_ip="192.0.2.1", coturn_port=3478,
                                         username="user", pwd="fixture"))
                    offer = await recv(198)
                    self.assertEqual(offer["tag"], "tag01")
                    self.assertNotIn("pwd", offer)
                    await send(209, dict(sid=wake["sid"], contact=route))
                    await send(198, dict(offer, cmd="answer", sdp="answer"))
                    candidate = await recv(198)
                    self.assertEqual(candidate["candidate"]["mode"], 1)
                    self.assertEqual((await recv(198))["cmd"], "logout")
                self.assertEqual(await reader.read(), b"")
                done.set_result(None)
            except Exception as exc:
                done.set_exception(exc)
            finally:
                writer.close()

        async def make_offer(option):
            self.assertEqual(option["cmd"], "option")
            return "offer"

        async with await asyncio.start_server(peer, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            try:
                async with vt.connect("127.0.0.1", port, "camera", profile, timeout=2) as conn:
                    answer = await conn.negotiate(dict(ip=["192.0.2.2"], port=16685),
                                                  make_offer, timeout=2)
                    self.assertEqual(answer, "answer")
                    await conn.candidate_complete(1, 1)
            finally:
                await asyncio.wait_for(done, 2)

    async def test_dormant(self):
        await self.exchange("dormancy")

    async def test_online(self):
        await self.exchange("online")

    async def test_rejected(self):
        with self.assertRaisesRegex(ConnectionError, "^Signaling registration failed$"):
            await self.exchange("reject")


@unittest.skipIf(vt is None, "Use project virtualenv for PyCryptodome")
class DiscoveryTest(unittest.TestCase):
    def test_conf(self):
        from custom_components.iegeek.runtime.vendor_discovery import endpoint, request
        wire = vt.wire
        frame = wire.parse_frame(request(15265, "1.123"))
        self.assertEqual(frame["json"], dict(action="conf", ver=15265, t="1.123"))

        def reply(ip, port):
            contact = dict(transport="tcp", ip=ip, port=port)
            return wire.build_frame(163, 178, 199, json.dumps(dict(action="conf", contact=contact)))

        self.assertEqual(endpoint(reply("1.1.1.1", 18839)), ("1.1.1.1", 18839))
        for ip, port in [("127.0.0.1", 18839), ("10.0.0.1", 18839), ("1.1.1.1", 0)]:
            with self.assertRaises(ValueError):
                endpoint(reply(ip, port))


@unittest.skipIf(vt is None, "Use project virtualenv for PyCryptodome")
class RetryTest(unittest.IsolatedAsyncioTestCase):
    async def test_delayed_frame_body_survives_retry(self):
        from unittest.mock import AsyncMock, Mock
        reader = asyncio.StreamReader()
        writer = Mock()
        writer.drain = AsyncMock()
        conn = vt.VendorConnection(reader, writer, "camera")
        conn.session = vt.VendorSession("client", "camera", "client:01")
        status = dict(action="status", sid=conn.status_sid, uuid="camera",
                      status="dormancy", contact=dict(ip="192.0.2.1", port=18675))
        conn.session.receive(199, status)
        frame = vt.wire.build_frame(164, 178, 199, json.dumps(dict(status, status="online")))
        reader.feed_data(frame[:8])
        writer.write.side_effect = lambda _: reader.feed_data(frame[8:])
        await asyncio.wait_for(conn._wake_wait(retry_after=0.01), 1)
        self.assertEqual(conn.session.status, "online")
        writer.write.assert_called_once()
        retry = vt.wire.parse_frame(writer.write.call_args.args[0])
        self.assertEqual(retry["json"]["params"], {"attach": {"awaken_type": 1}})
