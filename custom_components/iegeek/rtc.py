"""Native Home Assistant WebRTC. The receiver decodes the camera's H.264."""

import asyncio
from fractions import Fraction

from aiortc import (MediaStreamTrack, RTCConfiguration, RTCPeerConnection,
                    RTCRtpSender, RTCSessionDescription)
from aiortc.mediastreams import MediaStreamError
from aiortc.sdp import SessionDescription, candidate_from_sdp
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


class AudioTrack(MediaStreamTrack):
    """Forward 8 kHz G.711 mu-law without starting or holding a camera session."""

    kind = "audio"

    def __init__(self, relay):
        super().__init__()
        self.relay = relay
        self.queue = asyncio.Queue(maxsize=10)
        self.pts = 0
        self.remainder = b""
        relay.audio_listeners.add(self)

    def reset(self):
        while not self.queue.empty():
            self.queue.get_nowait()
        self.remainder = b""

    def push(self, payload):
        data = self.remainder + payload
        # Packetize at 20 ms. Slow viewers drop old sound independently.
        end = len(data) - len(data) % 160
        for offset in range(0, end, 160):
            if self.queue.full():
                self.queue.get_nowait()
            self.queue.put_nowait((data[offset:offset + 160], self.pts))
            self.pts += 160
        self.remainder = data[end:]

    async def recv(self):
        item = await self.queue.get()
        if item is None:
            raise MediaStreamError
        payload, pts = item
        packet = Packet(payload)
        packet.pts = packet.dts = pts
        packet.time_base = Fraction(1, 8000)
        return packet

    def stop(self):
        self.relay.audio_listeners.discard(self)
        self.reset()
        self.queue.put_nowait(None)
        super().stop()


class Viewer:
    def __init__(self, relay, send, finished):
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.track = VideoTrack(relay)
        self.audio = None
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
        self.prepare_audio(sdp)
        await self.pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="offer"))
        for candidate in self.pending:
            await self.pc.addIceCandidate(candidate)
        self.pending.clear()
        await self.pc.setLocalDescription(await self.pc.createAnswer())
        if self.closing is None:
            self.send(WebRTCAnswer(self.pc.localDescription.sdp))

    def prepare_audio(self, sdp):
        if self.track.relay.live_audio:
            for media in SessionDescription.parse(sdp).media:
                if media.kind != "audio":
                    continue
                if (media.port and media.direction in (None, "recvonly", "sendrecv")
                        and any(c.mimeType.lower() == "audio/pcmu" and c.clockRate == 8000
                                for c in media.rtp.codecs)):
                    self.audio = AudioTrack(self.track.relay)
                    audio = self.pc.addTransceiver(self.audio, direction="sendonly")
                    audio.setCodecPreferences([c for c in RTCRtpSender.getCapabilities("audio").codecs
                                               if c.mimeType.lower() == "audio/pcmu"])
                break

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
            if self.audio is not None:
                self.audio.stop()
            await self.track.close()
            self.finished()


def boost_speech(frame):
    """Double quiet PCMU speech and taper the gain toward full scale."""
    samples = memoryview(frame.planes[0]).cast("h")
    for i in range(frame.samples):
        value = samples[i]
        samples[i] = int(value * (2 - abs(value) / 32768))


class TalkViewer(Viewer):
    """A hold is scoped to one authenticated viewer and one camera session."""

    def __init__(self, relay, send, finished):
        super().__init__(relay, send, finished)
        self.talk = relay.talk
        self.channel = None
        self.consumer = None
        self.monitor = None
        self.buffer = bytearray()
        self.boost = False
        self.pc.on("datachannel", self.control)
        self.pc.on("track", self.receive)
        self.expiry = asyncio.get_running_loop().call_later(120, self.ended)

    def prepare_audio(self, sdp):
        media = SessionDescription.parse(sdp).media
        if (sorted(m.kind for m in media) != ["application", "audio", "video"]
                or not any(m.kind == "audio" and m.direction in ("sendonly", "sendrecv")
                           and any(c.mimeType.lower() == "audio/pcmu" and c.clockRate == 8000
                                   for c in m.rtp.codecs) for m in media)):
            raise ValueError("Expected the Talk card offer")
        if self.track.relay.live_audio and any(
            m.kind == "audio" and m.direction == "sendrecv" for m in media
        ):
            self.audio = AudioTrack(self.track.relay)
            audio = self.pc.addTransceiver(self.audio, direction="sendrecv")
        else:
            audio = self.pc.addTransceiver("audio", direction="recvonly")
        audio.setCodecPreferences([c for c in RTCRtpSender.getCapabilities("audio").codecs
                                   if c.mimeType.lower() == "audio/pcmu"])

    def control(self, channel):
        if channel.label != "hold" or self.channel is not None or self.closing:
            channel.close()
            return
        self.channel = channel
        channel.on("close", self.ended)
        channel.on("message", self.message)

    def message(self, value):
        if value == "stop":
            self.release()
        elif value in ("start", "boost") and not self.closing:
            if self.track.relay.state != "live" or not self.talk.start(self):
                self.channel.send("busy")
                return
            self.boost = value == "boost"
            self.monitor = asyncio.create_task(self.watch())
        elif value != "listen":
            return
        if not self.closing:
            self.expiry.cancel()
            self.expiry = asyncio.get_running_loop().call_later(120, self.ended)

    async def watch(self):
        notified = False
        while self.talk.owner is self:
            if self.talk.ready and not notified:
                self.channel.send("ready")
                notified = True
            await asyncio.sleep(.025)
        if self.channel.readyState == "open":
            self.channel.send("stopped")

    def release(self):
        self.buffer.clear()
        self.talk.stop(self)
        if self.monitor:
            self.monitor.cancel()
            self.monitor = None

    def receive(self, track):
        if track.kind == "audio" and self.consumer is None:
            self.consumer = asyncio.create_task(self.consume(track))

    async def consume(self, track):
        import av

        encoder = av.CodecContext.create("pcm_mulaw", "w")
        encoder.sample_rate = 8000
        encoder.layout = "mono"
        encoder.format = "s16"
        buffer = self.buffer
        try:
            while True:
                frame = await track.recv()
                if self.talk.owner is not self or not self.talk.ready:
                    buffer.clear()
                    continue
                if self.boost:
                    boost_speech(frame)
                for packet in encoder.encode(frame):
                    buffer.extend(bytes(packet))
                while len(buffer) >= 320:
                    self.talk.feed(self, bytes(buffer[:320]))
                    del buffer[:320]
        except MediaStreamError:
            pass
        finally:
            self.ended()

    def close(self):
        self.expiry.cancel()
        self.release()
        return super().close()

    async def shutdown(self):
        if self.consumer:
            self.consumer.cancel()
            await asyncio.gather(self.consumer, return_exceptions=True)
        await super().shutdown()
