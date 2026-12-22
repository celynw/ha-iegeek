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

    @asynccontextmanager
    async def connect(*args):
        yield Mock(session=Mock(status="dormancy"))

    async def stream(connection, lan, device, *, on_video):
        assert device["hostKey"] == "example"
        for _ in range(3):
            await asyncio.to_thread(on_video, frames, 0)
        await asyncio.Future()

    from custom_components.iegeek import paired
    monkeypatch.setattr(paired, "resolve", lambda: ("fixture.invalid", 1234))
    monkeypatch.setattr(direct, "load_runtime", lambda: (connect, Mock(), stream))

    await check_player(hass, hass_client, hass_ws_client, settings)


async def check_player(hass, hass_client, hass_ws_client, settings, before_play=None):
    manager = hass.config_entries
    flow = await manager.flow.async_init("iegeek", context={"source": config_entries.SOURCE_USER})
    if flow["type"] is FlowResultType.MENU:
        assert flow["menu_options"] == ["owner", "paired"]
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
    entities = entity_registry.async_entries_for_config_entry(entity_registry.async_get(hass), entry.entry_id)
    camera_id, = [entity.entity_id for entity in entities if entity.entity_id.startswith("camera.")]
    try:
        websocket = await hass_ws_client()
        client = await hass_client()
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
    finally:
        assert await manager.async_unload(entry.entry_id)
