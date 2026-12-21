"""One camera per TCP connection. The caller supplies a trusted endpoint.

MsgSvr registration assigns a client identity. It does not authenticate the
remote host or prove camera ownership. Keep account and media keys out of it.
"""
import asyncio
import base64
import json
import secrets
import time
from contextlib import asynccontextmanager, suppress

from . import msgsvr_codec as wire
from .vendor_session import VendorSession


def _json(obj):
    return json.dumps(obj, separators=(",", ":"))


def registration(client_id, *, brand, version, country, sdk):
    return dict(action="register", transport="tcp", type="binary",
                nat={"medium": [dict(mode="xts", transport="udp", type="binary")]},
                ver=sdk, runtime=0,
                extra_params=dict(brand=brand, clientid=str(client_id), v=version, c=country))


def envelope(client, inner, route=None):
    body = {"from": dict(node="client", domain=client, transport="tcp", type="binary"),
            "content": base64.b64encode(_json(inner).encode()).decode()}
    if route is None:
        body["node"] = "webrtcsvr"
    else:
        body["to"] = {k: route[k] for k in ("node", "domain", "transport", "type", "ip", "port")}
    return body


async def read_message(reader):
    header = await reader.readexactly(8)
    size = int.from_bytes(header[6:], "little") & 0x7fff
    frame = wire.parse_frame(header + await reader.readexactly(size + 2))
    body = frame["json"]
    if not isinstance(body, dict) or "_raw" in body:
        raise ValueError("Invalid signaling object")
    return frame["cmd"], body


class VendorConnection:
    """Single reader. Call negotiate once, then close after media teardown."""

    def __init__(self, reader, writer, camera):
        self.reader, self.writer = reader, writer
        self.camera = camera
        self.status_sid = secrets.token_hex(8)
        self.route = None
        self.session = None
        self._offered = False

    async def _send(self, cmd, body):
        method = wire.METHOD_DIRECT
        if cmd == wire.CMD_WEBRTC:
            body = envelope(self.client, body, self.route)
            if self.route:
                method = wire.METHOD_ROUTED
        self.writer.write(wire.build_frame(wire.NODE_CLIENT, method, cmd, _json(body)))
        await self.writer.drain()

    async def _event(self):
        cmd, body = await read_message(self.reader)
        if cmd == wire.CMD_STATUS and body.get("sid") != self.status_sid:
            return None, None
        if cmd == wire.CMD_WEBRTC:
            source = body.get("from")
            dest = body.get("to")
            if (not isinstance(source, dict) or source.get("node") != "webrtcsvr"
                    or not isinstance(dest, dict) or dest.get("domain") != self.client):
                return None, None
            body = json.loads(base64.b64decode(body["content"], validate=True), strict=False)
            if not isinstance(body, dict):
                raise ValueError("Invalid media message")
            if body.get("cmd") == "hello" and body.get("tag") and self.route is None:
                self.route = source
                self.tag = body["tag"] + "01"
                return "hello", body
        return self.session.receive(cmd, body), body

    async def _wait(self, target):
        while True:
            event, body = await self._event()
            if event == target:
                return body
            if event == "status" and target in ("answer", "option") and self.session.status != "online":
                raise ConnectionError("Camera went offline during negotiation")

    async def start(self, profile):
        await self._send(wire.CMD_REGISTER, profile)
        cmd, response = await read_message(self.reader)
        if (cmd != wire.CMD_REGISTER or response.get("result") != "OK"
                or not response.get("token") or not response.get("uuid")):
            raise ConnectionError("Signaling registration failed")
        self.client = response["uuid"]
        self.session = VendorSession(self.client, self.camera, self.client + ":01")
        self._registered = time.monotonic()
        self._heartbeat = dict(uuid=self.client, token=response["token"],
                               ver=profile["ver"], extra_params=profile["extra_params"])
        self._interval = max(5, int(response.get("hb") or 30))
        await self._send(wire.CMD_WEBRTC, {"cmd": "hello"})
        await self._wait("hello")
        await self._send(wire.CMD_STATUS, dict(action="status", uuid=self.camera, sid=self.status_sid))
        await self._wait("status")

    async def heartbeat(self):
        await asyncio.sleep(max(1, self._interval - 5))
        while True:
            runtime = int(time.monotonic() - self._registered)
            await self._send(wire.CMD_HEARTBEAT, dict(self._heartbeat, runtime=runtime))
            await asyncio.sleep(self._interval)

    async def _wake_wait(self, retry_after=6):
        # A deadline between a frame header and its body must not lose the header.
        pending = asyncio.create_task(self._wait("status"))
        deadline = time.monotonic() + retry_after
        try:
            while True:
                done, _ = await asyncio.wait([pending], timeout=max(0, deadline - time.monotonic()))
                if not done:
                    await self._send(wire.CMD_CONNECT, self.session.wake(secrets.token_hex(8)))
                    await pending
                    while self.session.status == "dormancy":
                        await self._wait("status")
                    return
                pending.result()
                if self.session.status != "dormancy":
                    return
                pending = asyncio.create_task(self._wait("status"))
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

    async def candidate_complete(self, mode, channel):
        """Send only after the media layer has chosen its candidate mode."""
        await self._send(wire.CMD_WEBRTC, self.session.candidate(mode, channel))

    async def logout(self):
        if self._offered:
            self._offered = False
            await self._send(wire.CMD_WEBRTC, self.session.logout())

    async def negotiate(self, local, make_offer, *, stream_type=1, timeout=60):
        """make_offer(option_reply) is async. Caller owns media sockets and SDP."""
        async with asyncio.timeout(timeout):
            session = self.session
            await self._send(wire.CMD_CONNECT, session.wake(
                secrets.token_hex(8), local=local, local_sid=secrets.token_hex(4) + "00000001"))
            if session.status == "online":
                await self._send(wire.CMD_CONNECT, session.wake(secrets.token_hex(8)))
            else:
                # The app retried after ~6 s. Do not retry once online.
                await self._wake_wait()
            if session.status != "online":
                raise ConnectionError("Camera unavailable")
            await self._send(wire.CMD_WEBRTC, session.option())
            sdp = await make_offer(await self._wait("option"))
            await self._send(wire.CMD_WEBRTC, session.offer(
                sdp, channel=0, stream_type=stream_type, tag=self.tag))
            self._offered = True
            return (await self._wait("answer"))["sdp"]


@asynccontextmanager
async def connect(host, port, camera, profile, *, timeout=15):
    async with asyncio.timeout(timeout):
        reader, writer = await asyncio.open_connection(host, port)
    connection = VendorConnection(reader, writer, camera)
    try:
        async with asyncio.timeout(timeout):
            await connection.start(profile)
        task = asyncio.create_task(connection.heartbeat())
        def heartbeat_done(finished):
            if not finished.cancelled() and finished.exception() is not None:
                writer.close()

        task.add_done_callback(heartbeat_done)
        try:
            yield connection
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            with suppress(OSError, TimeoutError):
                async with asyncio.timeout(2):
                    await connection.logout()
    finally:
        writer.close()
        await writer.wait_closed()
