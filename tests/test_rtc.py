"""Exercise real RTP forwarding between two local peers with a simulated camera."""

import asyncio
from contextlib import asynccontextmanager
import subprocess
from unittest.mock import Mock

from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.codecs.h264 import H264Encoder
import pytest

from custom_components.iegeek import relay
from custom_components.iegeek.rtc import Viewer

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("socket_enabled")]


@pytest.mark.parametrize("reason", ["eof", "renewal", "silence"])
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

    async def stream(*args, on_video):
        attempts.append(True)
        for i in range(5):
            on_video(encoded, i * 40)
            await asyncio.sleep(0.04)
        if reason != "eof" or len(attempts) > 2:
            await asyncio.Future()

    hub = relay.Relay(dict(device=dict(deviceUUID="fixture"), profile={},
                           bind_ip="192.0.2.1", camera_ip="192.0.2.2"),
                      (connect, Mock(), stream), lambda: ("fixture.invalid", 1234))
    messages = []
    viewer = Viewer(hub, messages.append, lambda: None)
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    pc.addTransceiver("video", direction="recvonly")
    try:
        async with asyncio.timeout(10):
            await pc.setLocalDescription(await pc.createOffer())
            await viewer.offer(pc.localDescription.sdp)
            await pc.setRemoteDescription(RTCSessionDescription(messages[0].answer, "answer"))
            track = pc.getReceivers()[0].track
            frames = [await track.recv()]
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
    assert not hub.feeds and hub.task is None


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
