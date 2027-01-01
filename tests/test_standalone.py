"""Run from a clean extraction of the standalone candidate with Core fixtures."""

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import Mock
import subprocess
from urllib.parse import urljoin

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry

from custom_components.iegeek import direct
from custom_components.iegeek.runtime._cloudplus.p2p_streamer.engine import P2PStreamer

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enable_custom_integrations", "socket_enabled")]


async def test_installed(hass, hass_client, hass_ws_client, tmp_path, monkeypatch):

    assert P2PStreamer.__module__.startswith("custom_components.iegeek.runtime.")
    profile = tmp_path / "profile.json"
    await asyncio.to_thread(profile.write_text, json.dumps(dict(
        serial_number="123456789", host_key="example", device_id=12, owner_user_id=34)))
    settings = dict(profile_path=str(profile), bind_ip="192.0.2.10", camera_ip="192.0.2.11")


    frames = await asyncio.to_thread(subprocess.check_output, [
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240",
        "-frames:v", "150", "-c:v", "libx264", "-tune", "zerolatency",
        "-g", "25", "-bf", "0", "-f", "h264", "pipe:1",
    ])

    sessions = []

    @asynccontextmanager
    async def connect(*args):
        sessions.append(True)
        yield Mock(session=Mock(status="dormancy"))

    async def stream(connection, lan, device, *, on_video):
        assert device["hostKey"] == "example"
        for _ in range(3):
            await asyncio.to_thread(on_video, frames, 0)
        await asyncio.Future()

    from custom_components.iegeek import paired
    monkeypatch.setattr(paired, "resolve", lambda: ("fixture.invalid", 1234))
    monkeypatch.setattr(direct, "load_runtime", lambda: (connect, Mock(), stream))

    await check_player(hass, hass_client, hass_ws_client, settings, sample=frames, sessions=sessions)


async def check_player(hass, hass_client, hass_ws_client, settings, before_play=None, sample=None, sessions=None):
    manager = hass.config_entries
    flow = await manager.flow.async_init("iegeek", context={"source": config_entries.SOURCE_USER})
    if flow["type"] is FlowResultType.MENU:
        assert flow["menu_options"] == ["owner", "paired", "pair"]
        step = await manager.flow.async_configure(flow["flow_id"], {"next_step_id": "paired"})
    else:
        step = flow
    assert step["type"] is FlowResultType.FORM
    assert step["step_id"] == "paired"
    for field, value, reason in (
        ("camera_ip", settings["bind_ip"], "same_ip"),
        ("bind_ip", "localhost:8123", "invalid_ip"),
        ("camera_ip", "127.0.0.1", "invalid_ip"),
        ("profile_path", "relative.json", "profile_unreadable"),
    ):
        bad = await manager.flow.async_configure(step["flow_id"], {**settings, field: value})
        assert bad["errors"] == {field: reason}
    from unittest.mock import AsyncMock, patch
    from homeassistant.components import network
    from homeassistant.exceptions import HomeAssistantError

    lookup = AsyncMock(side_effect=[HomeAssistantError(), settings["bind_ip"]])
    with patch.object(network, "async_get_source_ip", lookup):
        automatic = dict(settings)
        del automatic["bind_ip"]
        failed = await manager.flow.async_configure(step["flow_id"], automatic)
        assert failed["errors"] == {"bind_ip": "invalid_ip"}
        result = await manager.flow.async_configure(step["flow_id"], automatic)
    lookup.assert_awaited_with(hass, target_ip=settings["camera_ip"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done()
    assert entry.data == {"vendor_live": settings}
    from custom_components.iegeek.media_source import IeGeekMediaSource
    from homeassistant.components.brands import _read_brand_file
    from homeassistant.loader import async_get_custom_components
    from pathlib import Path
    integration = (await async_get_custom_components(hass))["iegeek"]
    assert integration.has_branding
    icon = await hass.async_add_executor_job(
        _read_brand_file, Path(integration.file_path) / "brand", "logo.png"
    )
    assert icon.startswith(b"\x89PNG")
    from unittest.mock import AsyncMock, patch
    source = IeGeekMediaSource(hass)
    root = await source.async_browse_media(Mock(identifier=None))
    assert [item.title for item in root.children] == ["SD card"]
    folder = f"{entry.entry_id}/sd"
    card = entry.runtime_data.sd_card
    from datetime import date
    with patch("custom_components.iegeek.media_source._sd_months", return_value=(date(2026,12,1),)), patch.object(card, "execute", AsyncMock(side_effect=[
        [1] + [0] * 30, ["120000-120010"],
    ])):
        months = await source.async_browse_media(Mock(identifier=folder))
        assert [m.title for m in months.children] == ["December 2026"]
        days = await source.async_browse_media(Mock(identifier=folder + "/2026-12"))
        assert days.children[0].title == "2026-12-01"
        assert len(days.children) == 1
        clips = await source.async_browse_media(Mock(identifier=folder + "/2026-12-01"))
        assert clips.children[0].title == "12:00:00 · 10s"
        leaf = await source.async_browse_media(Mock(identifier=folder + "/2026-12-01T12:00:00/10"))
        assert leaf.can_play and not leaf.can_expand
        await source.async_browse_media(Mock(identifier=folder + "/2026-12"))
        await source.async_browse_media(Mock(identifier=folder + "/2026-12-01"))
    entities = entity_registry.async_entries_for_config_entry(entity_registry.async_get(hass), entry.entry_id)
    diagnostics = {e.unique_id.split(":stream_")[-1]: e for e in entities if ":stream_" in e.unique_id}
    assert diagnostics["first_frame_seconds"].disabled_by == entity_registry.RegistryEntryDisabler.INTEGRATION
    assert diagnostics["state"].disabled_by is None
    assert diagnostics["reconnects"].disabled_by is None
    camera_id, = [entity.entity_id for entity in entities if entity.entity_id.startswith("camera.")]
    try:
        with patch.object(card, "execute", AsyncMock(return_value=[1] + [0] * 30)):
            response = await hass.services.async_call("iegeek", "check_sd_year",
                {"entity_id": camera_id, "year": 2022}, blocking=True, return_response=True)
            assert response[camera_id]["months"] == ["2022-12"]
        async def listing(day, **options):
            response = await hass.services.async_call("iegeek", "list_sd_recordings",
                {"entity_id": camera_id, "day": day, **options}, blocking=True, return_response=True)
            return response[camera_id]

        with patch.object(card, "execute", AsyncMock(side_effect=[
            ["100000-100010", "110000-110020"], [],
        ])) as reads:
            cached = await listing("2026-12-01")
            assert cached["clips"][0]["media_content_id"] == clips.children[0].media_content_id
            assert await listing("2026-12-01", cache_only=True) == cached
            assert (await listing("2026-12-02", cache_only=True))["total"] is None
            reads.assert_not_awaited()
            first, same = await asyncio.gather(*(listing("2026-12-02", limit=1) for _ in range(2)))
            assert same == first and first["total"] == 2 and first["next_offset"] == 1
            assert first["clips"] == [{
                "start": "2026-12-02T11:00:00", "seconds": 20,
                "media_content_id": f"media-source://iegeek/{folder}/2026-12-02T11:00:00/20",
            }]
            async def annotated():
                return await listing("2026-12-02", include_motion=True, cache_only=True)

            assert (await annotated())["clips"][0]["motion_reports"] is None
            from homeassistant.util import dt as dt_util
            from datetime import datetime, timedelta
            start = dt_util.as_utc(dt_util.as_local(datetime(2026, 12, 2, 11,
                                      tzinfo=dt_util.DEFAULT_TIME_ZONE)))
            history = [(start + timedelta(seconds=n), "pir", i)
                       for i, n in enumerate((-1, 0, 6.5, 20), 1)]
            with patch.object(entry.runtime_data, "cloud", Mock(push=True, motion_history=history)):
                rows = (await annotated())["clips"]
                assert rows[0]["motion_reports"] == [
                    {"received": stamp.isoformat(), "type": kind, "sequence": seq}
                    for stamp, kind, seq in history[1:3]]
                assert rows[1]["motion_reports"] == []
                assert await listing("2026-12-02", limit=1, cache_only=True) == first
            last = await listing("2026-12-02", offset=first["next_offset"])
            assert last["next_offset"] is None and last["clips"][0]["seconds"] == 10
            reads.assert_awaited_once()
            assert await listing("2026-12-03") == {
                "day": "2026-12-03", "total": 0, "next_offset": None, "clips": [],
            }
            assert (await listing("2026-12-03", cache_only=True))["total"] == 0
            with patch("custom_components.iegeek.card.monotonic", return_value=float("inf")):
                assert (await listing("2026-12-03", cache_only=True))["total"] is None
            assert reads.await_count == 2
        async with entry.runtime_data.channel:
            with pytest.raises(HomeAssistantError, match="Close live view"):
                await listing("2026-12-04")
            assert await listing("2026-12-01") == cached
        websocket = await hass_ws_client()
        client = await hass_client()
        if sample:
            import av
            import io
            from PIL import Image
            from custom_components.iegeek import relay

            refresh, = [e.entity_id for e in entities if e.unique_id.endswith(":refresh_snapshot")]
            async def preview():
                async with client.get(f"/api/camera_proxy/{camera_id}") as reply:
                    assert reply.status == 200
                    assert reply.content_type == "image/jpeg"
                    return await reply.read()

            async def press():
                await hass.services.async_call("button", "press", {"entity_id": refresh}, blocking=True)

            cold = await asyncio.gather(*(preview() for _ in range(5)))
            assert not sessions and len(set(cold)) == 1
            assert hass.states.get(camera_id).attributes["snapshot_received_at"] is None
            async with entry.runtime_data.channel:
                with pytest.raises(HomeAssistantError, match="SD card"):
                    await press()
            with patch.object(relay, "_jpeg", wraps=relay._jpeg) as decode:
                await asyncio.gather(press(), press())
                stills = await asyncio.gather(*(preview() for _ in range(10)))
                assert len(sessions) == 1 and entry.runtime_data.task is None
                assert hass.states.get(camera_id).attributes["snapshot_received_at"]
                assert len(set(stills)) == 1 and stills[0] != cold[0]
                assert decode.call_count == 1
                assert Image.open(io.BytesIO(stills[0])).size == (320, 240)
                output = str(Path(settings["profile_path"]).with_name("preview.jpg"))
                hass.config.allowlist_external_dirs.add(str(Path(output).parent))
                await hass.services.async_call("camera", "snapshot", {
                    "entity_id": camera_id, "filename": output,
                }, blocking=True)
                assert await asyncio.to_thread(Path(output).read_bytes) == stills[0]
                assert len(sessions) == 1

            from custom_components.iegeek.backend import BackendUnavailable
            from custom_components.iegeek.card import Operation
            async with entry.runtime_data.channel:
                with pytest.raises(BackendUnavailable, match="Close live view"):
                    await card.execute(Operation())
            def packets():
                with av.open(io.BytesIO(sample), format="h264") as container:
                    return [bytes(packet) for packet in container.demux(video=0) if packet.size]
            data = await asyncio.to_thread(packets)
            async def playback(op):
                for i, packet in enumerate(data):
                    op.video(packet, i * 40)
            item = Mock(identifier=folder + "/2026-12-01T12:00:00/5")
            with patch.object(card, "execute", side_effect=playback) as execute:
                resolved, duplicate = await asyncio.gather(
                    source.async_resolve_media(item), source.async_resolve_media(item)
                )
                assert duplicate.url == resolved.url
                assert (await source.async_resolve_media(item)).url == resolved.url
                other = Mock(identifier=folder + "/2026-12-01T12:01:00/5")
                later = await source.async_resolve_media(other)
                assert later.url != resolved.url
                execute.assert_not_awaited()
                image_id, = [e.entity_id for e in entities if e.unique_id.endswith(":sd_image")]
                async def load_image(identifier, **kwargs):
                    await hass.services.async_call("iegeek", "load_sd_image", {
                        "entity_id": image_id, "media_content_id": identifier, **kwargs,
                    }, blocking=True)

                uri = "media-source://iegeek/" + other.identifier
                with pytest.raises(HomeAssistantError, match="this camera"):
                    await load_image(uri.replace(entry.entry_id, "another"), cache_only=False)
                with pytest.raises(HomeAssistantError, match="not cached"):
                    await load_image(uri)
                execute.assert_not_awaited()
                await asyncio.gather(load_image(uri, cache_only=False), load_image(uri, cache_only=False))
                execute.assert_awaited_once()
                state = hass.states.get(image_id)
                assert state.attributes["recording_start"] == "2026-12-01T12:01:00"
                assert state.attributes["recording_seconds"] == 5
                async with client.get(f"/api/image_proxy/{image_id}") as still:
                    assert still.status == 200 and still.content_type == "image/jpeg"
                    assert Image.open(io.BytesIO(await still.read())).size == (320, 240)
                with pytest.raises(HomeAssistantError, match="not cached"):
                    await load_image("media-source://iegeek/" + item.identifier)
                assert hass.states.get(image_id).state == state.state
                assert state.attributes["frame_offsets"] == [0]
                with pytest.raises(HomeAssistantError, match="within"):
                    await load_image(uri, offset_seconds=5, cache_only=False)
                await load_image(uri, offset_seconds=1.1)
                assert hass.states.get(image_id).attributes["frame_offsets"] == [1.12]
                await load_image(uri, contact_sheet=True)
                assert hass.states.get(image_id).attributes["frame_offsets"] == [0, 1, 2, 3, 4]
                async with client.get(f"/api/image_proxy/{image_id}") as still:
                    assert Image.open(io.BytesIO(await still.read())).size == (1440, 612)
                await load_image(uri, offset_seconds=4.5, contact_sheet=True)
                assert hass.states.get(image_id).attributes["frame_offsets"] == [4.52]
                execute.assert_awaited_once()
                assert len(sessions) == 1
                async with client.get(later.url) as response:
                    assert response.status == 200
                    assert "no-store" in response.headers["Cache-Control"]
                    video = await response.read()
                execute.assert_awaited_once()
                assert execute.await_args.args[0].clip.start.minute == 1
                async with client.get(later.url, headers={"Range": "bytes=0-31"}) as response:
                    assert response.status == 206
                    assert await response.read() == video[:32]
                execute.assert_awaited_once()
                async with client.get(resolved.url) as response:
                    assert response.status == 200
                    await response.read()
                assert execute.await_args.args[0].clip.start.minute == 0
                await load_image("media-source://iegeek/" + item.identifier)
                assert execute.await_count == 2
                assert hass.states.get(image_id).attributes["recording_start"] == "2026-12-01T12:00:00"
                root = await source.async_browse_media(Mock(identifier=None))
                assert [item.title for item in root.children] == ["SD card", "Cached SD recordings"]
                local_folder = root.children[1]
                copies = await source.async_browse_media(local_folder)
                evicted = copies.children[0]
                old_url = (await source.async_resolve_media(evicted)).url
                # Fill the four slots, seek in the first clip, then open a fifth.
                for minute in (2, 3, 4):
                    if minute == 4:
                        async with client.get(later.url, headers={"Range": "bytes=32-63"}) as seek:
                            assert seek.status == 206
                            assert await seek.read() == video[32:64]
                    selection = Mock(identifier=folder + f"/2026-12-01T12:0{minute}:00/5")
                    url = (await source.async_resolve_media(selection)).url
                    async with client.get(url) as response:
                        assert response.status == 200
                        await response.read()
                async with client.get(later.url, headers={"Range": "bytes=-32"}) as seek:
                    assert seek.status == 206
                    assert await seek.read() == video[-32:]
                async with client.get(old_url) as response:
                    assert response.status == 404
                assert execute.await_count == 5
            def count():
                with av.open(io.BytesIO(video)) as container:
                    return sum(1 for _ in container.decode(video=0))
            assert await asyncio.to_thread(count) == 125
            cached = await card.playback_file(later.url.rsplit("/", 1)[-1])
            assert await asyncio.to_thread(cached.exists)

            async def resolve_sd(selection):
                await websocket.send_json_auto_id({
                    "type": "media_source/resolve_media",
                    "media_content_id": "media-source://iegeek/" + selection.identifier,
                })
                return await websocket.receive_json()

            # A ticket issued before live view started must still be checked at GET.
            busy = Mock(identifier=folder + "/2026-12-01T12:05:00/5")
            prior = await source.async_resolve_media(busy)
            feed = object()
            entry.runtime_data.feeds.add(feed)
            try:
                card._calendar.clear()
                with patch.object(card, "execute", AsyncMock()) as unused:
                    copies = await source.async_browse_media(local_folder)
                    assert len(copies.children) == 4
                    latest = copies.children[0]
                    assert latest.title.startswith("2026-12-01 12:01:00")
                    assert (await source.async_browse_media(latest)).title == latest.title
                    local = await resolve_sd(latest)
                    assert local["success"]
                    url = (await source.async_resolve_media(latest)).url
                    async with client.get(url, headers={"Range": "bytes=0-31"}) as replay:
                        assert replay.status == 206 and await replay.read() == video[:32]
                    expired = await resolve_sd(evicted)
                    assert not expired["success"] and "no longer cached" in expired["error"]["message"]
                    unused.assert_not_awaited()
                async with client.get(prior.url) as conflict:
                    assert conflict.status == 503
                    assert "Close live view" in await conflict.text()
                denied = await resolve_sd(busy)
                assert not denied["success"]
                assert denied["error"]["code"] == "resolve_media_failed"
                assert "Close live view" in denied["error"]["message"]
                allowed = await resolve_sd(other)
                assert allowed["success"] and allowed["result"]["mime_type"] == "video/mp4"
                async with client.get(later.url, headers={"Range": "bytes=0-31"}) as replay:
                    assert replay.status == 206 and await replay.read() == video[:32]
                assert not card._pending
            finally:
                entry.runtime_data.feeds.discard(feed)
            assert (await resolve_sd(busy))["success"]
        if sample:
            from homeassistant.components.camera.helper import get_camera_from_entity_id
            from aiortc import RTCConfiguration, RTCPeerConnection
            camera = get_camera_from_entity_id(hass, camera_id)
            await websocket.send_json_auto_id({"type": "camera/capabilities", "entity_id": camera_id})
            caps = await websocket.receive_json()
            assert set(caps["result"]["frontend_stream_types"]) == {"web_rtc", "hls"}
            before_live = len(sessions)
            # An unanswered offer must not block HLS or start a separate wake.
            peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            try:
                peer.addTransceiver("video", direction="recvonly")
                answers = []
                with patch("aioice.ice.get_host_addresses", return_value=["127.0.0.1"]):
                    await camera.async_handle_async_webrtc_offer(
                        (await peer.createOffer()).sdp, "pending", answers.append
                    )
                assert answers[0].answer and len(sessions) == before_live
            finally:
                await peer.close()
        if before_play:
            await before_play()
        await websocket.send_json_auto_id({
            "type": "camera/stream", "entity_id": camera_id, "format": "hls",
        })
        async with asyncio.timeout(40):
            result = await websocket.receive_json()
            assert result["success"]
            url = result["result"]["url"]
            async with client.get(url) as master:
                assert master.status == 200
                playlist = await master.text()
            assert "avc1" in playlist
            variant = next(line for line in playlist.splitlines() if line and not line.startswith("#"))
            media_url = urljoin(url, variant)
            async with client.get(media_url) as media:
                assert media.status == 200
                segments = await media.text()
            assert "#EXT-X-MAP" in segments and "#EXTINF" in segments
            segment = next(line for line in segments.splitlines() if line and not line.startswith("#"))
            async with client.get(urljoin(media_url, segment)) as reply:
                assert reply.status == 200
                fragment = await reply.read()
            assert b"moof" in fragment and b"mdat" in fragment
            if sample:
                assert len(sessions) == before_live + 1
                # A late WebRTC receiver joins the running HLS capture.
                viewer = camera._viewers["pending"]
                packet = asyncio.create_task(viewer.track.recv())
                while len(card.relay.feeds) < 2:
                    await asyncio.sleep(0.01)
                assert len(sessions) == before_live + 1
                camera.close_webrtc_session("pending")
                await viewer.close()
                packet.cancel()
                await asyncio.gather(packet, return_exceptions=True)
                assert len(card.relay.feeds) == 1
                before = len(sessions)
                await preview()
                assert len(sessions) == before
    finally:
        assert await manager.async_unload(entry.entry_id)
    if sample:
        assert not await asyncio.to_thread(cached.exists)
        assert card.relay.latest is None and card.relay.jpeg is None


async def test_sd_responses():
    from datetime import date
    from custom_components.iegeek.backend import card_wire as wire
    from custom_components.iegeek.card import Operation

    month = date(2026, 12, 1)
    assert b"202612" in wire.build_sd_month_http_request(month, "example")
    body = json.dumps({"http_code": 200, "http_result": json.dumps([1] + [0]*30)}).encode()
    header = wire.HEADER.pack(wire.VVP_MAGIC, 1, 7, wire.HTTP_RESPONSE_COMMAND, bytes(32), len(body))
    op = Operation(month=month)
    op.observe(header + body)
    assert op.result is None
    op.sequences.add(7)
    op.observe(header + body)
    assert op.result == [1] + [0]*30
    bad = Operation(month=month)
    bad.sequences.add(7)
    bad.observe(header + body[:-1])
    assert bad.error and bad.result is None


async def test_cancel_card_on_unload():
    from datetime import date
    from custom_components.iegeek.card import DirectCard
    from custom_components.iegeek.relay import Relay

    hub = Relay({}, None, None)
    card = DirectCard(hub)
    started = asyncio.Event()

    async def session(epoch, operation):
        started.set()
        await asyncio.Future()

    hub.session = session
    pending = asyncio.create_task(card.month(date(2026, 12, 1)))
    async with asyncio.timeout(3):
        await started.wait()
        assert hub.channel.locked()
        await card.close()
    assert pending.cancelled() and not hub.channel.locked()


@pytest.mark.parametrize("reply, attempts, message", [
    (None, 2, "No SD playback reply"),
    (7, 1, "declined SD playback .code 7"),
])
async def test_sd_playback_reply(monkeypatch, reply, attempts, message):
    from datetime import datetime
    import struct
    from custom_components.iegeek.backend import BackendProtocolError
    from custom_components.iegeek.backend.sd import SdClip
    from custom_components.iegeek.card import DirectCard, Operation
    from custom_components.iegeek.relay import Relay

    hub = Relay({}, None, None)
    card = DirectCard(hub)
    operations = []
    monkeypatch.setattr(Operation, "tunnel", lambda self, device: None)

    async def session(epoch, op):
        assert not op.frames
        operations.append(op)

        async def stream(*args, **kwargs):
            op.sequences.add(4)
            op.video(b"sample", 0)
            if reply is not None:
                op.observe(struct.pack(">IIII44x", 0x56565099, 1, 4, 0x131b)
                           + struct.pack("<I", reply))

        await op.run(stream, None, None, None)

    hub.session = session
    with pytest.raises(BackendProtocolError, match=message):
        await card.prepare(SdClip(datetime(2026, 1, 1), 10))
    assert len(set(operations)) == attempts
    assert not hub.channel.locked()
    await card.close()


async def test_shared_sd_reads(monkeypatch):
    from datetime import date
    from custom_components.iegeek import card
    from custom_components.iegeek.relay import Relay

    hub = Relay({}, None, None)
    sd = card.DirectCard(hub)
    day = date(2026, 1, 1)
    calls = []
    clock = [0]
    monkeypatch.setattr(card, "monotonic", lambda: clock[0])

    async def session(epoch, op):
        calls.append(op)
        await asyncio.sleep(0)
        op.result = [1] + [0] * 30 if op.month else ["000000-000010"]

    hub.session = session
    first, second, clips = await asyncio.gather(sd.month(day), sd.month(day), sd.day(day))
    assert first == second == (day,) and len(clips) == 1
    assert len(calls) == 2
    clock[0] = 59
    assert await sd.month(day) == first and len(calls) == 2
    clock[0] = 61
    assert await sd.month(day) == first and len(calls) == 3
    await sd.close()
    assert not sd._pending and not sd._calendar


async def test_one_browser_leaves_shared_read():
    from datetime import date
    from custom_components.iegeek.card import DirectCard
    from custom_components.iegeek.relay import Relay

    hub = Relay({}, None, None)
    card = DirectCard(hub)
    started, resume = asyncio.Event(), asyncio.Event()
    day = date(2026, 1, 1)

    async def session(epoch, op):
        started.set()
        await resume.wait()
        op.result = [1] + [0] * 30

    hub.session = session
    async with asyncio.timeout(3):
        first = asyncio.create_task(card.month(day))
        second = asyncio.create_task(card.month(day))
        await started.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        resume.set()
        assert await second == (day,)
    await card.close()


@pytest.mark.parametrize("partial", [False, True])
async def test_month_index(monkeypatch, partial):
    from datetime import date
    from custom_components.iegeek import card
    from custom_components.iegeek.backend import card_wire as wire
    from custom_components.iegeek.relay import Relay

    clock = [0]
    monkeypatch.setattr(card, "monotonic", lambda: clock[0])
    hub = Relay({}, None, None)
    sd = card.DirectCard(hub)
    first = date(2020, 2, 1)
    last = first.replace(day=29)
    sessions = []
    requested = []

    def reply(seq, result):
        body = json.dumps(dict(http_code=200, http_result=result)).encode()
        return wire.HEADER.pack(wire.VVP_MAGIC, 1, seq, wire.HTTP_RESPONSE_COMMAND,
                                bytes(32), len(body)) + body

    async def session(epoch, op):
        sessions.append(op)
        if op.day:
            op.result = ["010000-010010"]
            return

        def request(day, seq):
            requested.append(day)
            packet = reply(seq, ["010000-010010"])
            op.observe(packet[:-1] if partial and day == first else packet, request)

        op.sequences.add(1)
        bits = [1] + [0] * 27 + [1] if clock[0] == 0 else [0] * 29
        op.observe(reply(1, bits), request)
        await op.done.wait()
        op.deadline.cancel()

    hub.session = session
    assert await sd.month(first) == (last, first)
    assert requested == [last, first]
    assert (await sd.day(last))[0].seconds == 10
    assert len(sessions) == 1
    assert (await sd.day(first))[0].seconds == 10
    assert len(sessions) == 1 + partial
    clock[0] = 70
    assert await sd.day(last)
    assert len(sessions) == 1 + partial
    assert await sd.month(first) == ()
    assert ("day", last) not in sd._calendar
    await sd.close()


async def test_confirmed_months_across_gaps():
    from datetime import date
    from custom_components.iegeek import card
    from custom_components.iegeek.backend import card_wire as wire
    from custom_components.iegeek.relay import Relay

    hub = Relay({}, None, None)
    sd = card.DirectCard(hub)
    anchor = date(2026, 2, 1)
    older = date(2025, 5, 1)
    calls = []

    async def session(epoch, op):
        calls.append(op)
        def answer(seq, present):
            body = json.dumps(dict(http_code=200, http_result=[int(present)] + [0]*30)).encode()
            packet = wire.HEADER.pack(wire.VVP_MAGIC, 1, seq, wire.HTTP_RESPONSE_COMMAND,
                                      bytes(32), len(body)) + body
            op.observe(packet, lambda day, sid: answer(sid, day == older and len(calls) == 1))

        op.sequences.add(1)
        answer(1, False)
        await op.done.wait()
        op.deadline.cancel()

    hub.session = session
    assert await sd.recorded_months(anchor) == [older]
    assert len(calls[0].month_results) == 11
    assert await sd.check_year(2025) == {"months": [], "months_checked": 12, "unchecked_months": []}
    assert await sd.recorded_months(anchor) == []
    assert len(calls) == 2
    await sd.close()


async def test_player_disconnected():
    from aiohttp import web
    from custom_components.iegeek.media_source import SdClipView
    stopped = asyncio.Event()

    async def wait(token):
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    with pytest.raises(web.HTTPGone):
        await SdClipView(None)._playback(Mock(transport=None), Mock(playback_file=wait), "fixture")
    assert stopped.is_set()


async def test_calendar_retry_once(monkeypatch):
    from datetime import date
    from custom_components.iegeek import card
    from custom_components.iegeek.backend import card_wire as wire

    def packet(seq, code):
        body = json.dumps(dict(http_code=code, http_result=[1] + [0]*30)).encode()
        return wire.HEADER.pack(wire.VVP_MAGIC, 1, seq, wire.HTTP_RESPONSE_COMMAND,
                                bytes(32), len(body)) + body

    op = card.Operation(month=date(2026, 12, 1))
    op.sequences.add(100)
    op.retry_at = 1
    op.observe(packet(100, 500))
    assert not op.error
    sent = []
    monkeypatch.setattr(card, "monotonic", lambda: 2)
    for _ in range(3):
        op.retry_calendar(lambda d, seq: sent.append((d, seq)))
    assert sent == [(op.month, 101)]
    op.observe(packet(101, 200))
    assert op.result[0] == 1 and not op.error


async def test_reopen_sd_during_cancel(monkeypatch):
    from datetime import datetime
    from custom_components.iegeek import card
    from custom_components.iegeek.backend import BackendUnavailable
    from custom_components.iegeek.backend.sd import SdClip
    from custom_components.iegeek.relay import Relay

    hub = Relay({}, None, None)
    sd = card.DirectCard(hub)
    clip = SdClip(datetime(2026, 1, 1), 10)
    started, cleanup, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []

    async def session(epoch, op):
        calls.append(op)
        if len(calls) == 1:
            started.set()
            try:
                await asyncio.Future()
            finally:
                cleanup.set()
                await release.wait()
        op.frames.extend([(0, b"a"), (9900, b"b")])

    hub.session = session
    monkeypatch.setattr(card, "remux", lambda frames, path: path.write_bytes(b"test"))
    try:
        async with asyncio.timeout(3):
            first = asyncio.create_task(sd.prepare(clip))
            await started.wait()
            feed = object()
            hub.feeds.add(feed)
            try:
                # A waiting live viewer must not block joining the current transfer.
                assert sd.playback_ticket(clip)
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
                await cleanup.wait()
                with pytest.raises(BackendUnavailable, match="Close live view"):
                    sd.playback_ticket(clip)
            finally:
                hub.feeds.discard(feed)
            retries = [asyncio.create_task(sd.prepare(clip)) for _ in range(2)]
            await asyncio.sleep(0)
            assert len(calls) == 1
            release.set()
            left, right = await asyncio.gather(*retries)
            assert left == right and len(calls) == 2
            async with hub.channel:
                assert await sd.prepare(clip) == left
                with pytest.raises(BackendUnavailable, match="Close live view"):
                    await sd.prepare(SdClip(datetime(2026, 1, 2), 10))
            assert len(calls) == 2 and not sd._pending and not sd._waiters
    finally:
        release.set()
        await sd.close()


async def test_sd_replay_keeps_recent_clips_and_tickets(monkeypatch):
    from datetime import datetime, timedelta
    from custom_components.iegeek import card
    from custom_components.iegeek.backend.sd import SdClip
    from custom_components.iegeek.relay import Relay

    hub = Relay({}, None, None)
    sd = card.DirectCard(hub)
    reads = []

    async def session(epoch, op):
        reads.append(op.clip)
        op.frames.extend([(0, b"a"), (9900, b"b")])

    hub.session = session
    monkeypatch.setattr(card, "remux", lambda frames, path: path.write_bytes(b"test"))
    clips = [SdClip(datetime(2026, 1, 1) + timedelta(minutes=i), 10) for i in range(131)]
    tokens = [sd.playback_ticket(clip) for clip in clips[:5]]
    try:
        paths = [await sd.playback_file(token) for token in tokens[:4]]
        assert await sd.playback_file(tokens[0]) == paths[0]
        await sd.playback_file(tokens[4])
        assert len(sd._clips) == 4
        assert await sd.playback_file(tokens[0]) == paths[0]
        assert reads == clips[:5]
        assert not await asyncio.to_thread(paths[1].exists)
        async with hub.channel:
            assert await sd.playback_file(tokens[0]) == paths[0]
            for clip in clips[5:128]:
                sd.playback_ticket(clip)
            assert sd.playback_ticket(clips[2]) == tokens[2]
            sd.playback_ticket(clips[128])
            sd.playback_ticket(clips[129])
            assert len(sd._tickets) == 128
            assert tokens[2] in sd._tickets
            assert await sd.playback_file(tokens[1]) is None
            assert await sd.playback_file(tokens[0]) == paths[0]
        assert reads == clips[:5]
    finally:
        await sd.close()
    assert not sd._clips and not sd._tickets


async def test_scan_reuses_fully_indexed_month(monkeypatch):
    from datetime import date
    from custom_components.iegeek import card
    from custom_components.iegeek.relay import Relay

    hub = Relay({}, None, None)
    sd = card.DirectCard(hub)
    now = [0]
    monkeypatch.setattr(card, "monotonic", lambda: now[0])
    anchor = date(2026, 1, 1)
    older = date(2025, 12, 1)
    days = [older, older.replace(day=5)]
    calls = []

    async def session(epoch, op):
        calls.append(op.month)
        if op.month == anchor:
            op.month_results[older] = days
            op.result = [0] * 31
        else:
            op.result = [1, 0, 0, 0, 1] + [0] * 26
            for day in days:
                if day not in op.fresh_days:
                    op.index[day] = ()

    hub.session = session
    try:
        assert await sd.recorded_months(anchor) == [older]
        assert await sd.month(older) == tuple(reversed(days))
        assert calls == [anchor, older]
        now[0] = 61
        assert await sd.recorded_months(anchor) == [older]
        async with hub.channel:
            assert await sd.month(older) == tuple(reversed(days))
            assert await sd.day(days[1]) == ()
        assert calls == [anchor, older, anchor]
        now[0] = 1801
        assert await sd.recorded_months(anchor) == [older]
        assert await sd.month(older) == tuple(reversed(days))
        assert calls == [anchor, older, anchor, anchor, older]
    finally:
        await sd.close()


async def test_sd_calendar_eviction_keeps_fresh_dates(monkeypatch):
    from datetime import date, timedelta
    from custom_components.iegeek import card
    from custom_components.iegeek.relay import Relay

    sd = card.DirectCard(Relay({}, None, None))
    now = [0]
    monkeypatch.setattr(card, "monotonic", lambda: now[0])
    days = [date(2020, 1, 1) + timedelta(days=i) for i in range(65)]
    for day in days[:63]:
        sd._remember(("day", day), ())
    sd._remember(("month", days[0]), ())
    now[0] = 61
    sd._remember(("day", days[63]), ())
    assert len(sd._calendar) == 64 and ("month", days[0]) not in sd._calendar
    assert await sd.day(days[0]) == ()
    sd._remember(("day", days[64]), ())
    assert ("day", days[1]) not in sd._calendar
    assert await sd.day(days[0]) == ()
    now[0] = 1800
    assert sd._cached(("day", days[0])) is None
    await sd.close()


async def test_sd_uses_home_assistant_date_for_cache_expiry(monkeypatch):
    from datetime import datetime, timedelta
    from custom_components.iegeek import card
    from custom_components.iegeek.relay import Relay

    local = datetime(2020, 3, 1, 23, 30)
    monkeypatch.setattr(card.dt_util, "now", lambda: local)
    monkeypatch.setattr(card, "monotonic", lambda: 0)
    sd = card.DirectCard(Relay({}, None, None))
    today = ("day", local.date())
    previous = ("day", local.date() - timedelta(days=1))
    sd._remember(today, ())
    sd._remember(previous, ())
    monkeypatch.setattr(card, "monotonic", lambda: 61)
    assert sd._cached(today) is None and sd._cached(previous) == ()
    await sd.close()


@pytest.mark.parametrize("case", [
    "joined", "missing", "ambiguous", "selected", "long", "incomplete", "declined", "cancel",
])
async def test_report_playback_transition(case, monkeypatch):
    from datetime import datetime
    from pathlib import Path
    import struct
    from custom_components.iegeek import card
    from custom_components.iegeek.backend import card_wire as wire
    from custom_components.iegeek.backend.sd import SdClip
    from custom_components.iegeek.runtime._cloudplus import kcp_tunnel
    from custom_components.iegeek.runtime._cloudplus.p2p_streamer.protocol import (
        VVP_CMD_START_LIVE, build_vvp_packet,
    )

    at = datetime(2025, 4, 2, 8, 0, 3)
    clip = SdClip(at.replace(second=0), 10)
    device = dict(hostKey="x"*32, snNum="1"*16)
    sends, sessions = [], []
    switched = asyncio.Event()
    release = asyncio.Event()
    monkeypatch.setattr(kcp_tunnel.KcpTunnel, "send_iva_data", lambda self, packet: sends.append(packet))
    monkeypatch.setattr(card, "remux", lambda frames, path: Path(path).write_bytes(frames[0][1]))

    async def session(epoch, op):
        sessions.append(op.clip)
        if op.clip:
            op.frames = [(0, b"fresh"), (9999, b"last")]
            return
        tunnel = object.__new__(op.tunnel(device))
        tunnel.send_iva_data(build_vvp_packet(VVP_CMD_START_LIVE, 0, device["hostKey"]))
        intervals = {"ambiguous": ["080000-080010", "080001-080011"],
                     "long": ["080000-080100"], "missing": []}.get(case, ["080000-080010"])
        body = json.dumps(dict(http_code=200, http_result=intervals)).encode()
        packet = wire.HEADER.pack(wire.VVP_MAGIC, 1, 100, wire.HTTP_RESPONSE_COMMAND,
                                  bytes(32), len(body)) + body
        tunnel.inspect_response(packet)
        tunnel.inspect_response(packet)
        if op.clip:
            assert op.clip == clip and op.result is None
            assert struct.unpack_from(">II", sends[-1], 8) == (0, 0x131a)
            switched.set()
            if case in ("joined", "cancel"):
                await release.wait()
            if case == "declined":
                raise card.BackendProtocolError("declined")
            op.frames = [(0, b"joined")]
            if case != "incomplete":
                op.frames.append((9999, b"last"))

    relay = Mock(channel=asyncio.Lock(), feeds=[], closed=False, session=session)
    sd = card.DirectCard(relay)
    try:
        if case in ("joined", "cancel"):
            task = asyncio.create_task(sd.report_day(at))
            async with asyncio.timeout(3):
                await switched.wait()
            if case == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                await sd.close()
                assert not relay.channel.locked() and sd.cached_file(clip) is None
                return
            duplicate = asyncio.create_task(sd.report_day(at))
            queued = asyncio.create_task(sd.prepare(clip))
            await asyncio.sleep(0)
            release.set()
            listing, other, key = await asyncio.gather(task, duplicate, queued)
            assert listing == other == [clip]
            assert sd.saved(key).read_bytes() == b"joined"
            assert await sd.day(at.date()) == listing
            assert await sd.prepare(clip) == key
        else:
            listing = await sd.report_day(at, clip if case == "selected" else None)
        assert sessions == [None]
        if case in ("incomplete", "declined"):
            assert listing == [clip] and sd.cached_file(clip) is None
            assert sd.saved(await sd.prepare(clip)).read_bytes() == b"fresh"
            assert sessions == [None, clip]
        assert len(sends) == (2 if case in ("joined", "incomplete", "declined") else 1)
    finally:
        await sd.close()
