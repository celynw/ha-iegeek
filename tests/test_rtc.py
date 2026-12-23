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


@pytest.mark.parametrize("renew", [False, True])
async def test_packet_forwarding_and_recovery(monkeypatch, renew):
    if renew:
        monkeypatch.setattr(relay, "_RENEW_SECONDS", 0.4)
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
        if renew or len(attempts) > 2:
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
            frames = [await track.recv() for _ in range(12)]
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
