"""Native Home Assistant WebRTC. The receiver decodes the camera's H.264."""

import asyncio
from fractions import Fraction

from aiortc import (MediaStreamTrack, RTCConfiguration, RTCPeerConnection,
                    RTCRtpSender, RTCSessionDescription)
from aiortc.mediastreams import MediaStreamError
from aiortc.sdp import candidate_from_sdp
from av import Packet
from homeassistant.components.camera.webrtc import WebRTCAnswer, WebRTCError


class VideoTrack(MediaStreamTrack):
    kind = "video"

    def __init__(self, relay):
        super().__init__()
        self.relay = relay
        self.subscription = None

    async def recv(self):
        if self.subscription is None:
            subscription = self.relay.subscribe()
            self.queue = await subscription.__aenter__()
            self.subscription = subscription
        item = await self.queue.get()
        if item is None:
            self.stop()
            raise MediaStreamError
        payload, pts = item
        packet = Packet(payload)
        packet.pts = packet.dts = pts
        packet.time_base = Fraction(1, 90000)
        return packet

    async def close(self):
        self.stop()
        if self.subscription is not None:
            sub, self.subscription = self.subscription, None
            await sub.__aexit__(None, None, None)


class Viewer:
    def __init__(self, relay, send, finished):
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.track = VideoTrack(relay)
        self.send = send
        self.finished = finished
        self.pending = []
        self.closing = None
        self.pc.on("connectionstatechange", self.changed)
        self.track.on("ended", self.ended)

    def changed(self):
        if self.pc.connectionState in ("failed", "closed"):
            self.ended()

    def ended(self):
        if self.closing is None:
            self.close()
            self.send(WebRTCError("stream_ended", "Camera connection ended."))

    async def offer(self, sdp):
        transceiver = self.pc.addTransceiver(self.track, direction="sendonly")
        codecs = RTCRtpSender.getCapabilities("video").codecs
        transceiver.setCodecPreferences([c for c in codecs if c.mimeType.lower() == "video/h264"])
        await self.pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="offer"))
        for candidate in self.pending:
            await self.pc.addIceCandidate(candidate)
        self.pending.clear()
        await self.pc.setLocalDescription(await self.pc.createAnswer())
        if self.closing is None:
            self.send(WebRTCAnswer(self.pc.localDescription.sdp))

    async def candidate(self, info):
        candidate = None
        if info.candidate:
            candidate = candidate_from_sdp(info.candidate.removeprefix("candidate:"))
            candidate.sdpMid = info.sdp_mid
            candidate.sdpMLineIndex = info.sdp_m_line_index
        if self.pc.remoteDescription is None:
            self.pending.append(candidate)
        else:
            await self.pc.addIceCandidate(candidate)

    def close(self):
        if self.closing is None:
            self.closing = asyncio.create_task(self.shutdown())
        return self.closing

    async def shutdown(self):
        try:
            await self.pc.close()
        finally:
            await self.track.close()
            self.finished()
