"""Exercise real RTP forwarding between two local peers with a simulated camera."""

import asyncio
from contextlib import asynccontextmanager
import subprocess
from unittest.mock import Mock

from aiortc import RTCRtpSender, RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.codecs.h264 import H264Encoder
import pytest

from custom_components.iegeek import relay
from custom_components.iegeek.rtc import Viewer

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("socket_enabled")]


@pytest.mark.parametrize("reason", ["eof", "renewal", "silence", "opus"])
async def test_packet_forwarding_and_recovery(monkeypatch, reason):
    if reason == "renewal":
        monkeypatch.setattr(relay, "_RENEW_SECONDS", 0.4)
    if reason == "silence":
        monkeypatch.setattr(relay, "_VIDEO_IDLE_SECONDS", 0.3)
    import aioice.ice

    monkeypatch.setattr(aioice.ice, "get_host_addresses", lambda **kwargs: ["127.0.0.1"])
    monkeypatch.setattr(relay, "load_profile", lambda settings: settings)
    encoded = await asyncio.to_thread(subprocess.check_output, [
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:size=320x240",
        "-frames:v", "1", "-c:v", "libx264", "-profile:v", "baseline",
        "-tune", "zerolatency", "-f", "h264", "pipe:1",
    ])
    forbidden = Mock(side_effect=AssertionError("transcode attempted"))
    monkeypatch.setattr(H264Encoder, "encode", forbidden)
    attempts = []

    @asynccontextmanager
    async def connect(*args):
        yield Mock(session=Mock(status="online"))

    async def stream(*args, on_video, on_audio=None):
        attempts.append(True)
        for i in range(5):
            assert bool(on_audio) == (reason in ("eof", "opus"))
            if on_audio:
                on_audio(b"\x80\x00" * 160)
            on_video(encoded, i * 40)
            await asyncio.sleep(0.04)
        if reason not in ("eof", "opus") or len(attempts) > 2:
            await asyncio.Future()

    hub = relay.Relay(dict(device=dict(deviceUUID="fixture"), profile={},
                           bind_ip="192.0.2.1", camera_ip="192.0.2.2"),
                      (connect, Mock(), stream), lambda: ("fixture.invalid", 1234))
    hub.live_audio = reason in ("eof", "opus")
    messages = []
    viewer = Viewer(hub, messages.append, lambda: None)
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    if reason != "silence":
        receiver = pc.addTransceiver("audio", direction="recvonly")
        if reason == "opus":
            receiver.setCodecPreferences([c for c in RTCRtpSender.getCapabilities("audio").codecs
                                          if c.mimeType.lower() == "audio/opus"])
    pc.addTransceiver("video", direction="recvonly")
    try:
        async with asyncio.timeout(10):
            await pc.setLocalDescription(await pc.createOffer())
            await viewer.offer(pc.localDescription.sdp)
            await pc.setRemoteDescription(RTCSessionDescription(messages[0].answer, "answer"))
            track = pc.getReceivers()[-1].track
            frames = [await track.recv()]
            if reason == "eof":
                sound = await pc.getReceivers()[0].track.recv()
                assert sound.sample_rate == 8000 and sound.samples == 160
                assert max(memoryview(sound.planes[0]).cast("h")[:sound.samples]) == 32124
            else:
                assert not hub.audio_listeners
            await hub.refresh_snapshot()
            assert (await hub.snapshot()).startswith(b"\xff\xd8")
            assert len(hub.feeds) == 1 and not hub.task.done()
            frames.extend([await track.recv() for _ in range(11)])
            assert all(frame.width == 320 for frame in frames)
            assert all(a.pts < b.pts for a, b in zip(frames, frames[1:]))
            assert len(attempts) == 3
            assert hub.reconnects == 2
            forbidden.assert_not_called()
    finally:
        await viewer.close()
        await pc.close()
        await hub.close()
    assert not hub.feeds and not hub.audio_listeners and hub.task is None


async def test_fresh_frames_only():
    hub = relay.Relay({}, None, None)
    feed = relay.Feed()
    hub.feeds.add(feed)
    epoch = hub.epoch = object()
    key = b"\0\0\1\x67\0\0\1\x68\0\0\1\x65"
    delta = b"\0\0\1\x41"
    hub.publish(object(), key, 1)
    hub.publish(epoch, delta, 2)
    assert feed.queue.empty()
    hub.publish(epoch, key, 3)
    for i in range(7):
        hub.publish(epoch, delta, i + 4)
    assert feed.queue.empty()
    hub.publish(epoch, key, 11)
    assert feed.queue.get_nowait() == (key, 11 * 90000)


@pytest.mark.parametrize("received, count", [(0, 2), (1, 1)])
async def test_first_live_start_retry(monkeypatch, received, count):
    from custom_components.iegeek.runtime import vendor_media
    from custom_components.iegeek.runtime._cloudplus import kcp_tunnel
    from custom_components.iegeek.runtime._cloudplus.p2p_streamer.protocol import (
        build_vvp_packet, VVP_CMD_START_LIVE,
    )

    sent = []
    clock = [1.0]
    monkeypatch.setattr(vendor_media, "monotonic", lambda: clock[0])
    monkeypatch.setattr(kcp_tunnel.KcpTunnel, "send_iva_data", lambda self, data: sent.append(data))
    streamer = Mock(_running=True, _source_video_count=0, _host_key="test",
                    _sn_num="123456789", _vvp_stream_flag=0, _vvp_stream_id=1)
    tunnel = vendor_media._live_tunnel(streamer)(Mock())
    tunnel.send_iva_data(build_vvp_packet(VVP_CMD_START_LIVE, 0, "test"))
    tunnel.flush_acks()
    assert len(sent) == 1
    streamer._source_video_count = received
    clock[0] += 1
    for _ in range(3):
        tunnel.flush_acks()
    assert len(sent) == count


async def test_cancel_snapshot_while_connecting():
    hub = relay.Relay({}, None, None)
    entered = asyncio.Event()

    async def stalled(epoch):
        entered.set()
        await asyncio.Future()

    hub.session = stalled
    async with asyncio.timeout(3):
        pending = asyncio.create_task(hub.refresh_snapshot())
        await entered.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert not hub.feeds and hub.task is None and not hub.channel.locked()
        assert await hub.snapshot() is None
        await hub.close()

async def test_idle_deadline_tracks_current_video_only(monkeypatch):
    monkeypatch.setattr(relay, "_VIDEO_IDLE_SECONDS", 0.25)
    hub = relay.Relay({}, None, None)
    key = b"\0\0\1\x67\0\0\1\x68\0\0\1\x65"
    delta = b"\0\0\1\x41"
    started = asyncio.Event()

    async def session(epoch):
        assert hub.renewal.when() is None
        hub.publish(epoch, delta, 0)
        assert hub.renewal.when() is None
        hub.publish(epoch, key, 1)
        first = hub.renewal.when()
        cap = hub.renew_at
        await asyncio.sleep(0.01)
        hub.publish(object(), key, 2)
        assert hub.renewal.when() == first
        hub.publish(epoch, delta, 3)
        assert first < hub.renewal.when() < cap == hub.renew_at
        started.set()
        await asyncio.Future()

    hub.session = session
    async with asyncio.timeout(2), hub.subscribe():
        await started.wait()
    assert hub.task is None and hub.renewal is None and hub.renew_at is None
    assert not hub.channel.locked() and not hub.feeds


async def test_audio_queue_is_per_viewer_and_ignores_retired_sessions():
    from custom_components.iegeek.rtc import AudioTrack
    hub = relay.Relay({}, None, None)
    hub.live_audio = True
    first, second = AudioTrack(hub), AudioTrack(hub)
    epoch = hub.epoch = object()
    hub.publish_audio(object(), bytes(160))
    hub.publish_audio(epoch, b"a" * 80)
    assert first.queue.empty()
    hub.publish_audio(epoch, b"b" * 80)
    assert bytes(await first.recv()) == b"a" * 80 + b"b" * 80
    first.stop()
    hub.publish_audio(epoch, bytes(320 * 8))
    assert second.queue.qsize() == 10
    assert (await second.recv()).pts == 7 * 160
    second.reset()
    assert second.queue.empty()
    second.stop()
    assert not hub.audio_listeners and hub.task is None


async def test_talk_delivery_and_release(monkeypatch):
    from types import SimpleNamespace
    from custom_components.iegeek.runtime import talk, vendor_media
    from custom_components.iegeek.runtime._cloudplus.p2p_streamer.codec import (
        decrypt_stream_frame, parse_stream_frame,
    )

    now = 0
    monkeypatch.setattr(talk, "monotonic", lambda: now)
    sender = talk.Talk()
    streamer = SimpleNamespace(_source_video_count=1, _running=True, _sn_num="123456789",
                               _host_key="fixture")
    packets = []
    tunnel = vendor_media._live_tunnel(streamer, sender)(packets.append)
    first, second = object(), object()
    assert sender.start(first) and not sender.start(second)
    tunnel.flush_acks()
    assert int.from_bytes(packets[0][56:60], "big") == 0x1350
    now = .5
    tunnel.flush_acks()
    assert not sender.ready
    tunnel.acked_sns.add(0)
    tunnel.flush_acks()
    assert sender.ready
    sender.feed(second, bytes(320))
    sender.feed(first, b"a" * 320)
    tunnel.flush_acks()
    assert len(packets) == 2 and len(packets[1]) == 396
    decoded = decrypt_stream_frame(bytearray(packets[1][24:]))
    assert parse_stream_frame(bytes(decoded)).payload == b"a" * 320
    sender.feed(first, bytes(320))
    sender.stop(second)
    assert sender.owner is first
    sender.stop(first)
    assert not sender.frames and not sender.start(second)
    tunnel.flush_acks()
    assert int.from_bytes(packets[2][56:60], "big") == 0x1351
    assert sender.start(second)
    tunnel.flush_acks()
    now = 3
    tunnel.flush_acks()
    assert sender.owner is None and len(packets) == 5


async def test_voice_boost_limits_peaks():
    from av import AudioFrame
    from custom_components.iegeek.rtc import boost_speech

    frame = AudioFrame(format="s16", layout="mono", samples=6)
    data = memoryview(frame.planes[0]).cast("h")
    for i, value in enumerate([-32768, -1024, 0, 1024, 16384, 32767]):
        data[i] = value
    boost_speech(frame)
    assert list(data[:6]) == [-32768, -2016, 0, 2016, 24576, 32767]


@pytest.mark.parametrize(("receive", "enabled"), [(True, True), (False, True), (True, False)])
async def test_talk_negotiates_listening_on_same_peer(receive, enabled, monkeypatch):
    import aioice.ice
    monkeypatch.setattr(aioice.ice, "get_host_addresses", lambda **kwargs: ["127.0.0.1"])
    from custom_components.iegeek.rtc import TalkViewer
    from custom_components.iegeek.runtime.talk import Talk

    hub = relay.Relay({}, None, None)
    hub.talk = Talk()
    hub.live_audio = enabled
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    peer.addTransceiver("audio", direction="sendrecv" if receive else "sendonly")
    peer.addTransceiver("video", direction="recvonly")
    control = peer.createDataChannel("hold")
    opened = asyncio.Event()
    control.on("open", opened.set)
    stalled = asyncio.Event()
    monkeypatch.setattr(hub, "run", stalled.wait)
    messages = []
    viewer = TalkViewer(hub, messages.append, lambda: None)
    try:
        await peer.setLocalDescription(await peer.createOffer())
        await viewer.offer(peer.localDescription.sdp)
        await peer.setRemoteDescription(RTCSessionDescription(messages[0].answer, "answer"))
        await asyncio.wait_for(opened.wait(), 5)
        expected = "sendrecv" if receive and enabled else "recvonly"
        audio, = [t for t in viewer.pc.getTransceivers() if t.kind == "audio"]
        assert audio.currentDirection == expected
        assert len(hub.audio_listeners) == int(receive and enabled)
        assert len(hub.feeds) == 1
    finally:
        await viewer.close()
        await peer.close()
    assert not hub.audio_listeners
