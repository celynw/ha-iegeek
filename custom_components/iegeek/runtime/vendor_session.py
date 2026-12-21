"""Decoded MsgSvr messages for one Standard mode attempt, without network I/O.

The transport owns authentication, deadlines and teardown. Use a fresh instance
and fresh IDs per attempt. Never log payloads, which can contain credentials.
"""

CMD_CONNECT = 0xD1
CMD_STATUS = 0xC7
CMD_WEBRTC = 0xC6


class VendorSession:
    def __init__(self, client, camera, media_sid):
        if not all(isinstance(x, str) and x for x in (client, camera, media_sid)):
            raise ValueError("Missing session identity")
        self.client = client
        self.camera = camera
        self.media_sid = media_sid
        self.status = None
        self._route = None
        self._sent = set()
        self.acknowledged = set()
        self._stage = "idle"

    def wake(self, sid, *, local=None, local_sid=None):
        """Match the observed dormant (combined) and online (split) D1 forms."""
        if self.status not in ("dormancy", "online") or not self._route:
            raise RuntimeError("No usable camera route")
        if not sid or sid in self._sent:
            raise ValueError("Missing or reused request ID")
        params = {"attach": {"awaken_type": 1}}
        if local is not None:
            if not local_sid or not local.get("ip") or not local.get("port"):
                raise ValueError("Incomplete local contact")
            if self.status == "online":
                params = {}
            params.update(sid=local_sid, local=local)
        self._sent.add(sid)
        return {"sid": sid, "uuid": self.client, "params": params,
                "contact": self._route.copy()}

    def _media(self, cmd):
        return {"cmd": cmd, "sid": self.media_sid, "caller": self.client,
                "callee": self.camera}

    def option(self):
        if self.status != "online" or self._stage != "idle":
            raise RuntimeError("Not ready for option")
        self._stage = "option"
        return dict(self._media("option"), method="coturn")

    def offer(self, sdp, *, channel, stream_type, tag):
        if self.status != "online" or self._stage != "ready":
            raise RuntimeError("Not ready for offer")
        self._stage = "offer"
        return dict(self._media("offer"), sdp=sdp, channel=channel,
                    stream_type=stream_type, tag=tag)

    def candidate(self, mode, channel):
        if self._stage != "answered":
            raise RuntimeError("No media answer")
        return dict(self._media("candidate"), candidate=dict(
            cmd="nego", state="completed", mode=mode, chan=channel))

    def logout(self):
        self._stage = "closed"
        return self._media("logout")

    def receive(self, command, message):
        """Return a matched event name. The caller consumes the original payload."""
        if command == CMD_STATUS and message.get("uuid") == self.camera:
            if message.get("action") != "status":
                return None
            self.status = message.get("status")
            self._route = None
            if self.status != "online":
                self._stage = "idle"
            contact = message.get("contact")
            if isinstance(contact, dict):
                route = contact.get("keepalive", contact)
                if isinstance(route, dict) and route.get("ip") and route.get("port"):
                    self._route = dict(node="dev", domain=self.camera,
                                       transport=route.get("transport", "tcp"),
                                       type=route.get("type", "binary"),
                                       ip=route["ip"], port=route["port"])
            return "status"
        if command == CMD_CONNECT:
            sid = message.get("sid")
            if (isinstance(sid, str) and sid in self._sent and sid not in self.acknowledged
                    and "params" not in message and isinstance(message.get("contact"), dict)):
                self.acknowledged.add(sid)
                return "ack"
        if command != CMD_WEBRTC or self.status != "online":
            return None
        cmd = message.get("cmd")
        if not all(message.get(k) == v for k, v in self._media(cmd).items()):
            return None
        if cmd == "option" and self._stage == "option" and message.get("method") == "coturn":
            if all(message.get(k) for k in ("coturn_ip", "coturn_port", "username", "pwd")):
                self._stage = "ready"
                return "option"
        if cmd == "answer" and self._stage == "offer" and message.get("sdp"):
            self._stage = "answered"
            return "answer"
        return None


def relay_tag_request(tag: str) -> bytes:
    """Build the app's pre-answer TCP 9371 control frame for an offer tag.

    This does not allocate a relay or select a media route. See the Nov 30
    capture comparison in LOCAL_MOTION.md, Dec 20 12:56 UTC.
    """
    if not isinstance(tag, str) or len(tag) != 10 or not tag.isascii() or not tag.isprintable():
        raise ValueError("Expected a ten-byte printable offer tag")
    body = tag.encode("ascii") + bytes((4, 1, 0, 0, 0, 0))
    return bytes.fromhex("e6a1b1c6d1e61000") + body + bytes((sum(body) & 255, 0x9D))
