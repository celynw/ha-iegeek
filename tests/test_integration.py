"""Exercise the component on Home Assistant Core with a synthetic NAS router."""

import asyncio
from datetime import datetime, timedelta
import json
import subprocess
import sys
from urllib.parse import urlsplit

from aiohttp import ClientSession
import pytest
from pytest_socket import socket_allow_hosts

from homeassistant import config_entries
from homeassistant.components import camera, media_source
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry, entity_registry
from homeassistant.util import dt as dt_util
from custom_components.iegeek.backend import BackendUnavailable

from custom_components.iegeek.const import DOMAIN

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enable_custom_integrations")]


class FixtureRouter:
    def __init__(self):
        self.observed_at = {1: 100.5}
        self.event_clocks = {}
        self.wake_time = 100.5
        self.preferences = None
        self.night_ack = None
        self.mode = "dormancy"
        self.reachable = True
        self.camera_id = "fixture-camera"
        self.battery = {}
        self.sd_card = None
        self.wifi_strength = None
        self.firmware_version = None
        self.camera_clock = None

    def request(self, path, command, timeout):
        if not self.reachable:
            raise ConnectionRefusedError
        if "startup_preference" in command:
            self.preferences[command["startup_preference"]] = command["option"]
            return {"ok": True, "startup_preferences": self.preferences.copy()}
        if command == {"status": True}:
            return {"ok": True, "camera_mode": self.mode, "camera_active": False,
                    "night_ack": self.night_ack,
                    "startup_preferences": self.preferences.copy() if self.preferences else None,
                    "camera_id": self.camera_id,
                    "battery": self.battery,
                    "sd_card": self.sd_card,
                    "wifi_strength": self.wifi_strength,
                    "firmware_version": self.firmware_version,
                    "camera_clock": self.camera_clock,
                    "last_wake_probe": {"ok": True, "wake_type": "Power on", "observed_at": self.wake_time}}
        after = command["motion_events_after"]
        return {
            "ok": True, "store_id": "fixture-store",
            "oldest_sequence": min(self.observed_at),
            "latest_sequence": max(self.observed_at),
            "events": [
                {"sequence": seq, "observed_at": timestamp, "source": "camera_pir_wake",
                 "type": "pir_wake", "camera_clock": self.event_clocks.get(seq)}
                for seq, timestamp in self.observed_at.items() if seq > after
            ],
        }


@pytest.fixture
def backend(monkeypatch):
    router = FixtureRouter()
    monkeypatch.setattr("custom_components.iegeek.backend.unix_request", router.request)
    return router


async def start_flow(hass, path):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER},
        data={"private_directory": str(path)},
    )


async def configure(hass, path):
    result = await start_flow(hass, path)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state is config_entries.ConfigEntryState.LOADED
    return entry


def entity_id(hass, entry, platform, suffix):
    registry = entity_registry.async_get(hass)
    return registry.async_get_entity_id(platform, DOMAIN, f"{entry.unique_id}:{suffix}")


def clip_header(path):
    with path.open("rb") as clip:
        return clip.read(16)


async def test_config_flow_validates_path_and_router(hass, tmp_path, backend):
    form = await start_flow(hass, "relative")
    assert form["type"] is FlowResultType.FORM
    assert form["errors"] == {"private_directory": "invalid_path"}
    backend.reachable = False
    form = await hass.config_entries.flow.async_configure(
        form["flow_id"], {"private_directory": str(tmp_path)},
    )
    assert form["errors"] == {"base": "cannot_connect"}
    backend.reachable = True
    backend.mode = "offline"
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"], {"private_directory": str(tmp_path)},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    duplicate = await start_flow(hass, tmp_path)
    assert duplicate["type"] is FlowResultType.ABORT


async def test_dormancy_event_delivery_reconnect_and_reload(hass, tmp_path, backend):
    entry = await configure(hass, tmp_path)
    mode = entity_id(hass, entry, "sensor", "mode")
    wake = entity_id(hass, entry, "event", "wake")
    registry = device_registry.async_get(hass)
    assert registry.async_get_device_by_identifier((DOMAIN, "camera:fixture-camera"), entry.entry_id)
    assert hass.states.get(mode).state == "dormancy"
    reason = entity_id(hass, entry, "sensor", "wake_reason")
    assert hass.states.get(reason).state == "Power on"
    assert hass.states.get(wake).state == STATE_UNKNOWN
    runtime = entry.runtime_data

    assert hass.states.get(reason).attributes["observed_at"] == "1970-01-01T00:01:40.500000+00:00"
    backend.wake_time = 105
    await runtime.async_poll(dt_util.utcnow())
    assert hass.states.get(reason).attributes["observed_at"] == "1970-01-01T00:01:45+00:00"
    backend.reachable = False
    backend.observed_at[2] = 101.5
    await runtime.async_poll(dt_util.utcnow())
    assert hass.states.get(mode).state == STATE_UNAVAILABLE
    backend.reachable = True
    await runtime.async_poll(dt_util.utcnow())
    delivered = hass.states.get(wake)
    assert delivered.attributes["sequence"] == 2
    assert delivered.attributes["event_type"] == "pir_wake"
    await runtime.async_poll(dt_util.utcnow())
    assert hass.states.get(wake).state == delivered.state

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert hass.states.get(wake).state == STATE_UNAVAILABLE
    backend.observed_at[3] = 102.5
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await entry.runtime_data.async_poll(dt_util.utcnow())
    assert hass.states.get(wake).attributes["sequence"] == 3


async def test_notification_matches_fractional_wake_time(hass, tmp_path, backend):
    from tests.test_notifications import load_notifications

    entry = await configure(hass, tmp_path)
    wake = entity_id(hass, entry, "event", "wake")
    clip = entity_id(hass, entry, "sensor", "last_nas_clip")
    notes = await load_notifications(hass, wake, clip)
    baseline = set(notes)
    observed = 1797343572.470710
    backend.observed_at[2] = observed
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    (recordings / "event-2.mp4").write_bytes(b"saved clip")
    (recordings / "event-2.json").write_text(json.dumps({
        "event_sequence": 2, "event_observed_at": observed, "video_complete": True,
    }))
    await entry.runtime_data.async_poll(dt_util.utcnow())
    await hass.async_block_till_done()
    key, = set(notes) - baseline
    assert "Event 2" in notes[key]["message"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_clock_and_clip_diagnostics_use_cached_local_data(hass, tmp_path, backend):
    entry = await configure(hass, tmp_path)
    clock = entity_id(hass, entry, "sensor", "camera_clock_status")
    last_clip = entity_id(hass, entry, "sensor", "last_nas_clip")
    assert hass.states.get(clock).state == STATE_UNKNOWN
    assert hass.states.get(last_clip).state == STATE_UNKNOWN

    backend.camera_clock = {"observed_at": 1797282397.23, "offset_seconds": -345674558}
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    (recordings / "event-1.mp4").write_bytes(b"saved clip")
    (recordings / "event-1.json").write_text(json.dumps({
        "event_sequence": 1, "event_observed_at": 100.5, "video_complete": True,
        "audio_saved": True, "audio_silent": True, "first_video_delay_seconds": 1.743,
        "first_frame_saturation": 0.0,
    }))
    await entry.runtime_data.async_refresh()
    assert hass.states.get(clock).state == "out_of_range"
    assert hass.states.get(clock).attributes["offset_seconds"] == -345674558
    assert hass.states.get(clock).attributes["observed_at"] == dt_util.utc_from_timestamp(1797282397.23).isoformat()
    assert dt_util.parse_datetime(hass.states.get(last_clip).state).timestamp() == 100

    backend.camera_clock = {"observed_at": 1797282577, "offset_seconds": -1.25}
    backend.observed_at[2] = 200
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    (snapshots / "event-2.jpg").write_bytes(b"newer snapshot")
    await entry.runtime_data.async_refresh()
    assert hass.states.get(clock).state == "in_range"
    assert hass.states.get(clock).attributes["offset_seconds"] == -1.25
    assert entry.runtime_data.data.media.report.sequence == 2
    assert dt_util.parse_datetime(hass.states.get(last_clip).state).timestamp() == 100
    assert hass.states.get(last_clip).attributes["sequence"] == 1
    assert hass.states.get(last_clip).attributes["full_length"] is True
    assert hass.states.get(last_clip).attributes["audio_silent"] is True
    assert hass.states.get(last_clip).attributes["first_frame_saturation"] == 0.0
    assert hass.states.get(last_clip).attributes["first_video_delay_seconds"] == 1.743

    (recordings / "event-2.mp4").write_bytes(b"newer clip")
    (recordings / "event-2.json").write_text(json.dumps({
        "event_sequence": 2, "event_observed_at": 200, "video_complete": False,
        "requested_video_seconds": 20, "camera_video_seconds": 9.5, "audio_saved": False,
    }))
    await entry.runtime_data.async_refresh()
    assert dt_util.parse_datetime(hass.states.get(last_clip).state).timestamp() == 200
    assert hass.states.get(last_clip).attributes["sequence"] == 2
    assert hass.states.get(last_clip).attributes["full_length"] is False
    assert hass.states.get(last_clip).attributes["requested_video_seconds"] == 20
    assert hass.states.get(last_clip).attributes["camera_video_seconds"] == 9.5
    assert hass.states.get(last_clip).attributes["audio_saved"] is False
    assert "audio_silent" not in hass.states.get(last_clip).attributes
    assert "first_frame_saturation" not in hass.states.get(last_clip).attributes
    assert "first_video_delay_seconds" not in hass.states.get(last_clip).attributes


async def test_battery_diagnostics_use_last_reported_values(hass, tmp_path, backend):
    entry = await configure(hass, tmp_path)
    percent = entity_id(hass, entry, "sensor", "battery_percent")
    voltage = entity_id(hass, entry, "sensor", "battery_voltage")
    charge = entity_id(hass, entry, "sensor", "battery_charge_status")
    assert hass.states.get(percent).state == STATE_UNKNOWN
    assert hass.states.get(voltage).state == STATE_UNKNOWN
    assert hass.states.get(charge).state == STATE_UNKNOWN

    backend.battery = {"voltage_mv": {"value": 4110, "observed_at": 1796313083.08}}
    await entry.runtime_data.async_poll(dt_util.utcnow())
    assert hass.states.get(percent).state == STATE_UNKNOWN
    state = hass.states.get(voltage)
    assert float(state.state) == 4.11
    assert state.attributes["observed_at"] == "2026-12-03T15:51:23.080000+00:00"

    backend.battery["percent"] = {"value": 0, "observed_at": 1796313090}
    await entry.runtime_data.async_poll(dt_util.utcnow())
    assert hass.states.get(percent).state == "0"
    assert hass.states.get(percent).attributes["unit_of_measurement"] == "%"
    assert float(hass.states.get(voltage).state) == 4.11
    for value, expected in enumerate(("not_charging", "charging", "charged")):
        backend.battery["charge_status"] = {"value": value, "observed_at": 1796313100}
        await entry.runtime_data.async_poll(dt_util.utcnow())
        assert hass.states.get(charge).state == expected
        assert hass.states.get(charge).attributes["observed_at"] == "2026-12-03T15:51:40+00:00"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_device_firmware_updates_from_cached_camera_status(hass, tmp_path, backend):
    entry = await configure(hass, tmp_path)
    registry = device_registry.async_get(hass)
    identifier = (DOMAIN, entry.unique_id)
    assert registry.async_get_device_by_identifier(identifier, entry.entry_id).sw_version is None

    backend.firmware_version = "6.1.2"
    await entry.runtime_data.async_poll(dt_util.utcnow())
    assert registry.async_get_device_by_identifier(identifier, entry.entry_id).sw_version == "6.1.2"

    backend.firmware_version = None
    await entry.runtime_data.async_poll(dt_util.utcnow())
    assert registry.async_get_device_by_identifier(identifier, entry.entry_id).sw_version == "6.1.2"

    assert await hass.config_entries.async_unload(entry.entry_id)
    backend.firmware_version = "6.1.3"
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get_device_by_identifier(identifier, entry.entry_id).sw_version == "6.1.3"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_sd_card_status_keeps_reported_capacity_and_observation_time(hass, tmp_path, backend):
    entry = await configure(hass, tmp_path)
    status = entity_id(hass, entry, "sensor", "sd_card_status")
    wifi = entity_id(hass, entry, "sensor", "wifi_strength")
    assert hass.states.get(status).state == STATE_UNKNOWN
    assert hass.states.get(wifi).state == STATE_UNKNOWN

    backend.sd_card = {"status": 1, "total_capacity": "57.915G", "free_capacity": "57.906G",
                       "observed_at": 1796680327.218343}
    backend.wifi_strength = {"value": 87, "observed_at": 1796680327.218343}
    await entry.runtime_data.async_poll(dt_util.utcnow())
    state = hass.states.get(status)
    assert state.state == "normal"
    assert state.attributes["total_capacity"] == "57.915G"
    assert state.attributes["free_capacity"] == "57.906G"
    assert state.attributes["observed_at"] == "2026-12-07T21:52:07.218343+00:00"
    state = hass.states.get(wifi)
    assert state.state == "87"
    assert state.attributes["unit_of_measurement"] == "%"
    assert state.attributes["observed_at"] == "2026-12-07T21:52:07.218343+00:00"

    backend.sd_card = {"status": 4, "observed_at": 1796680328}
    await entry.runtime_data.async_poll(dt_util.utcnow())
    state = hass.states.get(status)
    assert state.state == "unsupported_filesystem"
    assert "total_capacity" not in state.attributes
    assert "free_capacity" not in state.attributes

    backend.sd_card = {"status": True, "observed_at": 1796680329}
    backend.wifi_strength = {"value": True, "observed_at": 1796680329}
    await entry.runtime_data.async_poll(dt_util.utcnow())
    assert hass.states.get(status).state == STATE_UNKNOWN
    assert hass.states.get(wifi).state == STATE_UNKNOWN
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_card_free_space_requires_comparable_healthy_readings(hass, tmp_path, backend):
    entry = await configure(hass, tmp_path)
    free = entity_id(hass, entry, "sensor", "sd_card_free")
    assert hass.states.get(free).state == STATE_UNKNOWN
    for code, total, remaining, expected in (
        (1, "57.915G", "57.839G", 99.869), (1, "32G", "0G", 0),
        (1, "32G", "32G", 100), (1, "0G", "0G", None),
        (1, "32G", "33G", None), (1, "32G", "12M", None),
        (1, "32G", None, None), (1, "32G", "NaNG", None), (2, "32G", "2G", None),
    ):
        backend.sd_card = {"status": code, "total_capacity": total, "free_capacity": remaining,
                           "observed_at": 1796680327.218343}
        await entry.runtime_data.async_poll(dt_util.utcnow())
        state = hass.states.get(free)
        assert state.attributes["unit_of_measurement"] == "%"
        if expected is None:
            assert state.state == STATE_UNKNOWN
        else:
            assert float(state.state) == expected
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_saved_snapshot_and_authenticated_clip_history(
    hass, tmp_path, backend, hass_client, hass_client_no_auth, hass_ws_client,
):
    snapshots = tmp_path / "snapshots"
    recordings = tmp_path / "recordings"
    snapshots.mkdir()
    recordings.mkdir()
    image_bytes = b"synthetic jpeg"
    clip_bytes = b"synthetic mp4"
    (snapshots / "event-1.jpg").write_bytes(image_bytes)
    (recordings / "event-1.mp4").write_bytes(clip_bytes)
    (recordings / "event-1.json").write_text(json.dumps({
        "event_sequence": 1, "event_observed_at": 100.5, "capture_started_at": 101,
        "video_complete": True,
    }))
    entry = await configure(hass, tmp_path)
    snapshot = entity_id(hass, entry, "camera", "snapshot")
    assert (await camera.async_get_image(hass, snapshot)).content == image_bytes
    library = await media_source.async_browse_media(hass, "media-source://iegeek")
    assert len(library.children) == 1
    resolved = await media_source.async_resolve_media(
        hass, library.children[0].media_content_id, None
    )
    assert resolved.mime_type == "video/mp4"
    websocket = await hass_ws_client()
    await websocket.send_json_auto_id({
        "type": "media_source/resolve_media",
        "media_content_id": library.children[0].media_content_id,
    })
    response = await websocket.receive_json()
    assert response["success"]
    signed_url = response["result"]["url"]
    assert "authSig=" in signed_url
    client = await hass_client()
    reply = await client.get(resolved.url)
    assert reply.status == 200
    assert await reply.read() == clip_bytes
    unauthenticated = await hass_client_no_auth()
    denied = await unauthenticated.get(resolved.url)
    assert denied.status == 401
    signed = await unauthenticated.get(signed_url, headers={"Range": "bytes=0-3"})
    assert signed.status == 206
    assert await signed.read() == clip_bytes[:4]

    backend.observed_at[2] = 101.5
    (recordings / "event-2.mp4").write_bytes(b"new synthetic mp4")
    (recordings / "event-2.json").write_text(json.dumps({
        "event_sequence": 2, "event_observed_at": 101.5,
    }))
    (recordings / "event-3.mp4").write_bytes(b"unassociated mp4")
    await entry.runtime_data.async_poll(dt_util.utcnow())
    history = await media_source.async_browse_media(hass, "media-source://iegeek")
    assert [item.title.rsplit(" ", 1)[-1] for item in history.children] == ["2", "1"]
    assert history.children[1].media_content_id == library.children[0].media_content_id
    older = await unauthenticated.get(signed_url)
    assert older.status == 200
    assert await older.read() == clip_bytes

    assert await hass.config_entries.async_unload(entry.entry_id)
    removed = await client.get(resolved.url)
    assert removed.status == 404


async def test_sd_timeline_and_authenticated_clip_playback(
    hass, tmp_path, backend, monkeypatch, hass_client_no_auth, hass_ws_client,
):
    month_end = datetime.fromisoformat("2026-12-31T23:50:00+00:00")
    monkeypatch.setattr("custom_components.iegeek.media_source.now", lambda: month_end)
    backend.camera_clock = {"observed_at": month_end.timestamp(), "offset_seconds": 1484.714}
    transport = tmp_path / "card.ts"
    probe = tmp_path / "probe.py"
    calls = tmp_path / "probe-args.jsonl"
    observed_at = datetime.fromisoformat("2026-12-03T15:19:21+00:00").timestamp()
    backend.observed_at[2] = observed_at
    backend.event_clocks[2] = {"observed_at": observed_at - 0.25, "offset_seconds": -1.25}

    def prepare_fixture():
        subprocess.run([
            "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "color=size=32x32:rate=5",
            "-f", "lavfi", "-i", "anullsrc", "-t", "1", "-c:v", "libx264", "-c:a", "aac", str(transport),
        ], check=True, timeout=10)
        recordings = tmp_path / "recordings"
        recordings.mkdir()
        for sequence, timestamp in backend.observed_at.items():
            (recordings / f"event-{sequence}.mp4").write_bytes(b"saved NAS recording")
            (recordings / f"event-{sequence}.json").write_text(json.dumps({
                "event_sequence": sequence, "event_observed_at": timestamp,
            }))
        probe.write_text(
            "import json, sys\nfrom pathlib import Path\n"
            "args = sys.argv[1:]\n"
            f"with Path({str(calls)!r}).open('a') as log:\n"
            "    print(json.dumps(args), file=log)\n"
            "if '--sd-recordings-on' in args:\n"
            "    day = args[args.index('--sd-recordings-on') + 1]\n"
            "    print(json.dumps({'day': day, 'intervals': ['151917-151927', '235900-000130']}))\n"
            "elif '--sd-days-in' in args:\n"
            "    month = args[args.index('--sd-days-in') + 1]\n"
            "    assert '--prefetch-latest-sd-day' in args\n"
            "    print(json.dumps({'month': month, 'days': [3, 7], 'latest':\n"
            "        {'day': month + '-07', 'intervals': ['224116-224126']}}))\n"
            "else:\n"
            f"    sys.stdout.buffer.write(Path({str(transport)!r}).read_bytes())\n"
        )

    await hass.async_add_executor_job(prepare_fixture)
    monkeypatch.setattr("custom_components.iegeek.local_probe_command",
                        lambda directory: (sys.executable, str(probe)))
    entry = await configure(hass, tmp_path)
    library = await media_source.async_browse_media(hass, "media-source://iegeek")
    event = next(item for item in library.children if item.title.endswith("Event 2"))
    legacy = next(item for item in library.children if item.title.endswith("Event 1"))
    assert event.can_expand and not event.can_play
    assert legacy.can_play and not legacy.can_expand
    folder = next(item for item in library.children if item.title.endswith("SD card"))
    month = await media_source.async_browse_media(hass, folder.media_content_id)
    assert month.children[0].can_expand
    assert month.children[0].media_content_id == f"{folder.media_content_id}/2027-01"
    assert month.children[1].media_content_id == f"{folder.media_content_id}/2026-12"
    assert not calls.exists()

    calendar = await media_source.async_browse_media(hass, f"{folder.media_content_id}/2026-12")
    assert [item.title for item in calendar.children] == [
        "2026-12-07", "2026-12-03", "Previous month", "Next month",
    ]
    assert calendar.children[-1].media_content_id == month.children[0].media_content_id
    latest = await media_source.async_browse_media(hass, calendar.children[0].media_content_id)
    assert [clip.title for clip in latest.children] == ["22:41:16 · 10s"]
    assert len((await hass.async_add_executor_job(calls.read_text)).splitlines()) == 1
    revisited = await media_source.async_browse_media(hass, calendar.children[0].media_content_id)
    assert [clip.title for clip in revisited.children] == [
        "00:01:00 · 30s", "23:59:00 · 120s", "15:19:17 · 10s",
    ]
    day = await media_source.async_browse_media(hass, calendar.children[1].media_content_id)
    assert [clip.title for clip in day.children] == [
        "00:01:00 · 30s", "23:59:00 · 120s", "15:19:17 · 10s",
    ]
    event_folder = await media_source.async_browse_media(hass, event.media_content_id)
    assert [item.title for item in event_folder.children] == [
        "NAS recording", "SD recording · 10s · 2026-12-03 15:19:17 camera time",
    ]
    nas, event_sd = event_folder.children
    nas_media = await media_source.async_resolve_media(hass, nas.media_content_id, None)
    assert nas_media.url == f"/api/iegeek/{entry.entry_id}/clip/2-{observed_at}"
    clip_id = event_sd.media_content_id
    assert clip_id == day.children[-1].media_content_id
    websocket = await hass_ws_client()
    await websocket.send_json_auto_id({
        "type": "media_source/resolve_media", "media_content_id": clip_id,
    })
    result = await websocket.receive_json()
    assert result["success"], result
    signed_url = result["result"]["url"]
    assert "authSig=" in signed_url
    resolved = await media_source.async_resolve_media(hass, clip_id, None)
    assert resolved.mime_type == "video/mp4"
    commands = (await hass.async_add_executor_job(calls.read_text)).splitlines()
    assert len(commands) == 5
    assert json.loads(commands[1])[-2:] == ["--sd-recordings-on", "2026-12-07"]
    assert json.loads(commands[-1])[-4:] == [
        "--sd-playback-at", "2026-12-03T15:19:17", "--stop-after-media-seconds", "10",
    ]

    unauthenticated = await hass_client_no_auth()
    assert (await unauthenticated.get(resolved.url)).status == 401
    reply = await unauthenticated.get(signed_url, headers={"Range": "bytes=0-15"})
    assert reply.status == 206
    assert b"ftyp" in await reply.read()
    path = entry.runtime_data.sd_card.saved(resolved.url.rsplit("/", 1)[1])

    # A report with no NAS media can still locate the SD recording.
    from homeassistant.components.media_player import BrowseError

    backend.observed_at[3] = observed_at + 86400
    backend.event_clocks[3] = {"observed_at": observed_at + 86399, "offset_seconds": -1.25}
    finder = next(item for item in library.children if item.title.endswith("by PIR report"))
    history = await media_source.async_browse_media(hass, finder.media_content_id)
    assert [item.title.split(" · ")[0] for item in history.children] == ["Event 3", "Event 2"]
    assert len((await hass.async_add_executor_job(calls.read_text)).splitlines()) == 5
    selected = history.children[0].media_content_id
    match = await media_source.async_browse_media(hass, selected)
    assert match.children[0].can_play
    assert match.children[0].media_content_id.endswith("/sd/2026-12-04T15:19:17/10")
    backend.observed_at[3] += 1
    with pytest.raises(BrowseError):
        await media_source.async_browse_media(hass, selected)
    assert len((await hass.async_add_executor_job(calls.read_text)).splitlines()) == 6

    async def no_match(report, *, fresh):
        assert fresh and report.sequence == 3
        return None

    monkeypatch.setattr(entry.runtime_data.sd_card, "match_wake", no_match)
    history = await media_source.async_browse_media(hass, finder.media_content_id)
    with pytest.raises(BrowseError, match="No unique SD recording"):
        await media_source.async_browse_media(hass, history.children[0].media_content_id)

    async def unavailable(_report):
        raise BackendUnavailable

    monkeypatch.setattr(entry.runtime_data.sd_card, "match_wake", unavailable)
    fallback = await media_source.async_browse_media(hass, event.media_content_id)
    assert [item.media_content_id for item in fallback.children] == [nas.media_content_id]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert (await unauthenticated.get(signed_url)).status == 404
    assert not await hass.async_add_executor_job(path.exists)


@pytest.mark.usefixtures("socket_enabled")
async def test_live_source_starts_on_read_and_stops_on_disconnect_or_unload(
    hass, tmp_path, backend, monkeypatch,
):
    socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    stopped = tmp_path / "stopped"
    started = tmp_path / "started"
    media = bytes([0x47]) + bytes(187)
    script = r"""
from pathlib import Path
import signal
import sys

started, stopped = map(Path, sys.argv[1:])
def stop(_signum, _frame):
    with stopped.open("a") as output:
        output.write("stopped\n")
    raise SystemExit(0)

signal.signal(signal.SIGTERM, stop)
started.touch()
sys.stdout.buffer.write(bytes([0x47]) + bytes(187))
sys.stdout.buffer.flush()
while True:
    signal.pause()
"""
    command = (sys.executable, "-u", "-c", script, str(started), str(stopped))
    monkeypatch.setattr("custom_components.iegeek.camera.live_capture_command",
                        lambda _directory: command)
    entry = await configure(hass, tmp_path)
    snapshot = entity_id(hass, entry, "camera", "snapshot")
    url = await camera.async_get_stream_source(hass, snapshot)
    assert urlsplit(url).hostname == "127.0.0.1"
    assert not await asyncio.to_thread(started.exists)

    async def wait_for_stops(count):
        async with asyncio.timeout(5):
            while (not await asyncio.to_thread(stopped.exists)
                   or (await asyncio.to_thread(stopped.read_text)).count("stopped") != count):
                await asyncio.sleep(0.02)

    async with ClientSession() as client:
        wrong_url = url.rsplit("/", 1)[0] + "/wrong-token"
        async with client.get(wrong_url) as response:
            assert response.status == 404
        assert not await asyncio.to_thread(started.exists)
        async with client.get(url) as response:
            assert response.status == 200
            assert response.content_type == "video/mp2t"
            assert await response.content.readexactly(len(media)) == media
            async with client.get(url) as busy:
                assert busy.status == 503
        await wait_for_stops(1)

        # The signal handler writes the marker before the producer exits.
        # The previous request still owns the stream during that interval.
        async with asyncio.timeout(5):
            while True:
                async with client.get(url) as response:
                    if response.status == 503:
                        await asyncio.sleep(0.02)
                        continue
                    assert response.status == 200
                    assert await response.content.readexactly(len(media)) == media
                    assert await hass.config_entries.async_unload(entry.entry_id)
                    break
        await wait_for_stops(2)








async def history_events(hass, entry, start, end):
    calendar = entity_id(hass, entry, "calendar", "pir_history")
    response = await hass.services.async_call(
        "calendar", "get_events", {
            "entity_id": calendar, "start_date_time": start, "end_date_time": end,
        }, blocking=True, return_response=True,
    )
    return response[calendar]["events"]


async def test_history_includes_missing_and_snapshot_only_wakes(hass, tmp_path, backend):
    backend.observed_at = {1: 100.5, 2: 120.0, 3: 130.0, 4: 150.0}
    entry = await configure(hass, tmp_path)
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    (snapshots / "event-2.jpg").write_bytes(b"snapshot")
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    (recordings / "event-3.mp4").write_bytes(b"video")
    (recordings / "event-3.json").write_text(json.dumps({
        "event_sequence": 3, "event_observed_at": 130.0, "video_complete": True,
    }))
    events = await history_events(hass, entry, dt_util.utc_from_timestamp(100), dt_util.utc_from_timestamp(150))
    assert [event["summary"] for event in events] == ["PIR wake #1", "PIR wake #2", "PIR wake #3"]
    assert "No saved" in events[0]["description"]
    assert "Snapshot only" in events[1]["description"]
    assert "Event 3" in events[2]["description"]
    assert hass.states.get(entity_id(hass, entry, "event", "wake")).state == STATE_UNKNOWN
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_nas_controls_persist_across_reload(hass, tmp_path, backend, monkeypatch):
    from custom_components.iegeek.backend.recording import read_preferences

    monkeypatch.setattr("custom_components.iegeek.local_probe_command", lambda directory: ("fixture",))
    entry = await configure(hass, tmp_path)
    mode = entity_id(hass, entry, "select", "nas_recording")
    audio = entity_id(hass, entry, "switch", "nas_audio")
    capture = entity_id(hass, entry, "switch", "nas_capture")
    assert hass.states.get(capture).state == "on"
    await hass.services.async_call("switch", "turn_off", {"entity_id": capture}, blocking=True)
    assert hass.states.get(mode).state == "ten_seconds"
    assert hass.states.get(audio).state == "on"
    await hass.services.async_call("switch", "turn_off", {"entity_id": audio}, blocking=True)
    for option, seconds in (("snapshot_only", 0), ("twenty_seconds", 20)):
        await hass.services.async_call("select", "select_option", {
            "entity_id": mode, "option": option,
        }, blocking=True)
        prefs = await hass.async_add_executor_job(read_preferences, tmp_path)
        assert prefs.seconds == seconds and not prefs.audio
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(capture).state == "off"
    await hass.services.async_call("switch", "turn_on", {"entity_id": capture}, blocking=True)
    assert hass.states.get(capture).state == "on"
    assert hass.states.get(mode).state == "twenty_seconds"
    assert hass.states.get(audio).state == "off"
    await hass.services.async_call("switch", "turn_on", {"entity_id": audio}, blocking=True)
    assert hass.states.get(audio).state == "on"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_night_buttons_request_modes(hass, tmp_path, backend, monkeypatch):
    from homeassistant.exceptions import HomeAssistantError

    requests = []

    async def request(directory, command, mode):
        assert directory == tmp_path and command == ("fixture",)
        requests.append(mode)
        if mode == "black_and_white":
            raise ConnectionError
        backend.night_ack = {"value": int(mode == "full_color"), "observed_at": 123.0}

    monkeypatch.setattr("custom_components.iegeek.local_probe_command", lambda directory: ("fixture",))
    monkeypatch.setattr("custom_components.iegeek.button.request_mode", request)
    entry = await configure(hass, tmp_path)

    async def press(mode):
        await hass.services.async_call("button", "press", {
            "entity_id": entity_id(hass, entry, "button", mode),
        }, blocking=True)

    ack = entity_id(hass, entry, "sensor", "night_ack")
    assert hass.states.get(ack).state == STATE_UNKNOWN
    await press("intelligent_vision")
    assert hass.states.get(ack).state == "intelligent_vision"
    await press("full_color")
    with pytest.raises(HomeAssistantError, match="night vision"):
        await press("black_and_white")
    assert hass.states.get(ack).state == "full_color"
    assert hass.states.get(ack).attributes["observed_at"] == "1970-01-01T00:02:03+00:00"
    assert requests == ["intelligent_vision", "full_color", "black_and_white"]
    assert await hass.config_entries.async_unload(entry.entry_id)




async def test_check_latest_sd_without_nas_media(hass, tmp_path, backend, monkeypatch):
    from homeassistant.exceptions import HomeAssistantError
    from custom_components.iegeek.backend.sd import SdClip

    monkeypatch.setattr("custom_components.iegeek.local_probe_command", lambda directory: ("fixture",))
    entry = await configure(hass, tmp_path)
    result = entity_id(hass, entry, "sensor", "last_sd_check")
    button = entity_id(hass, entry, "button", "check_sd")
    assert hass.states.get(result).state == STATE_UNKNOWN
    calls = []

    async def match(report, *, fresh):
        calls.append((report.sequence, fresh))
        if len(calls) == 1:
            return SdClip(datetime(2026, 12, 16, 9, 29, 57), 10)
        if len(calls) == 2:
            return None
        raise BackendUnavailable

    monkeypatch.setattr(entry.runtime_data.sd_card, "match_wake", match)

    async def press():
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
        return hass.states.get(result)

    assert (await press()).state == "no_clock"
    assert not calls
    backend.observed_at[2] = 1797411922.75
    backend.event_clocks[2] = {"observed_at": 1797411922.53, "offset_seconds": 1477.11}
    state = await press()
    assert state.state == "matched"
    assert calls == [(2, True)]
    assert state.attributes["sequence"] == 2
    assert state.attributes["playback_seconds"] == 10
    assert state.attributes["camera_start"] == "2026-12-16T09:29:57"
    state = await press()
    assert state.state == "unmatched"
    assert "playback_seconds" not in state.attributes
    with pytest.raises(HomeAssistantError):
        await press()
    assert hass.states.get(result).state == "failed"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_motion_only_during_same_live_registration(hass, tmp_path, backend, monkeypatch):
    monkeypatch.setattr("custom_components.iegeek.local_probe_command", lambda directory: ("fixture",))
    entry = await configure(hass, tmp_path)
    runtime = entry.runtime_data
    live = entity_id(hass, entry, "event", "live_motion")
    wake = entity_id(hass, entry, "event", "wake")
    samples = []
    backend.camera_clock = {"observed_at": 100.0, "offset_seconds": 1477.1}

    def request(path, command, timeout):
        if command == {"get_camera_property": 810}:
            reason = samples.pop(0)
            if reason == "reconnect":
                backend.camera_clock = {"observed_at": 200.0, "offset_seconds": 1477.0}
                reason = "Pir alarm"
            return {"ok": True, "properties": {"810": json.dumps({"wakeup_type": reason})}}
        return backend.request(path, command, timeout)

    monkeypatch.setattr("custom_components.iegeek.backend.unix_request", request)
    await runtime.async_poll(dt_util.utcnow())
    runtime.live_session = object()
    for reason in ("Pir alarm", "by APP", "reconnect", "Pir alarm", "by APP"):
        samples.append(reason)
        await runtime.async_poll(dt_util.utcnow())
        assert hass.states.get(live).state == STATE_UNKNOWN
    runtime.live_session = object()
    samples.extend(["Pir alarm", "by APP", "Pir alarm"])
    for _ in range(2):
        await runtime.async_poll(dt_util.utcnow())
        assert hass.states.get(live).state == STATE_UNKNOWN
    await runtime.async_poll(dt_util.utcnow())
    state = hass.states.get(live)
    assert state.attributes["event_type"] == "live_pir"
    assert state.attributes["registered_at"] == "1970-01-01T00:03:20+00:00"
    await runtime.async_poll(dt_util.utcnow())
    assert hass.states.get(live).state == state.state
    assert hass.states.get(wake).state == STATE_UNKNOWN
    assert not samples
    assert len(runtime.live_history) == 1
    observed = dt_util.utc_from_timestamp(runtime.live_history[0])
    runtime.live_session = None
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    events = await history_events(hass, entry, observed - timedelta(seconds=2),
                                  observed + timedelta(seconds=2))
    assert [event["summary"] for event in events] == ["Motion during live view"]
    assert hass.states.get(wake).state == STATE_UNKNOWN
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_firmware_check_requires_explicit_press(hass, tmp_path, backend, monkeypatch):
    from homeassistant.exceptions import HomeAssistantError

    backend.firmware_version = "6.1.2.20250215"
    calls = []

    def check(command, installed):
        calls.append(installed)
        if len(calls) == 3:
            raise RuntimeError
        return len(calls) == 2

    monkeypatch.setattr("custom_components.iegeek.local_probe_command", lambda directory: ("fixture", "probe"))
    monkeypatch.setattr("custom_components.iegeek.button.check_offer", check)
    entry = await configure(hass, tmp_path)
    button = entity_id(hass, entry, "button", "check_firmware")
    sensor = entity_id(hass, entry, "sensor", "last_firmware_check")
    assert entity_registry.async_get(hass).async_get(button).disabled
    assert not calls
    assert await hass.config_entries.async_unload(entry.entry_id)
    entity_registry.async_get(hass).async_update_entity(button, disabled_by=None)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert not calls
    for expected in ("not_offered", "offered"):
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
        state = hass.states.get(sensor)
        assert state.state == expected
        assert state.attributes["installed_build"] == backend.firmware_version
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    assert hass.states.get(sensor).state == "failed"
    assert calls == [backend.firmware_version] * 3
    assert await hass.config_entries.async_unload(entry.entry_id)


async def indexed_events(hass, entry, start, end):
    calendar = entity_id(hass, entry, "calendar", "sd_history")
    response = await hass.services.async_call(
        "calendar", "get_events",
        {"entity_id": calendar, "start_date_time": start, "end_date_time": end},
        blocking=True, return_response=True,
    )
    return response[calendar]["events"]


async def test_sd_index_survives_reload_without_additional_wakes(hass, tmp_path, backend, monkeypatch):
    from datetime import timedelta
    from custom_components.iegeek.backend.sd import SdClip

    backend.camera_clock = {"observed_at": 1797413576, "offset_seconds": 1477.0}
    monkeypatch.setattr("custom_components.iegeek.local_probe_command", lambda directory: ("fixture",))
    entry = await configure(hass, tmp_path)
    calls = []

    async def day(requested):
        calls.append(requested)
        return [SdClip(datetime.combine(requested, datetime.min.time()), 10)]

    monkeypatch.setattr(entry.runtime_data.sd_card, "day", day)
    button = entity_id(hass, entry, "button", "refresh_sd")
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    assert len(calls) == 1
    start = dt_util.utc_from_timestamp(
        datetime.combine(calls[0], datetime.min.time(), dt_util.UTC).timestamp() - 1477
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    events = await indexed_events(hass, entry, start + timedelta(seconds=2), start + timedelta(seconds=9))
    assert len(events) == 1 and "10s" in events[0]["summary"]
    assert dt_util.parse_datetime(events[0]["start"]) == start
    assert not await indexed_events(hass, entry, start + timedelta(seconds=10), start + timedelta(seconds=15))
    library = await media_source.async_browse_media(hass, "media-source://iegeek")
    folder = next(child for child in library.children if child.title.endswith("Indexed SD recordings"))
    items = await media_source.async_browse_media(hass, folder.media_content_id)
    assert len(items.children) == 1
    assert items.children[0].media_content_id.endswith(f"/sd/{calls[0]}T00:00:00/10")
    await entry.runtime_data.timeline.replace(calls[0], [], None)
    assert not await indexed_events(hass, entry, start, start + timedelta(seconds=20))
    assert await hass.config_entries.async_unload(entry.entry_id)


async def press_snapshot(hass, entry, client):
    button = entity_id(hass, entry, "button", "take_snapshot")
    image = entity_id(hass, entry, "image", "manual_snapshot")
    assert hass.states.get(image).state == STATE_UNKNOWN
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    assert dt_util.parse_datetime(hass.states.get(image).state)
    response = await client.get(f"/api/image_proxy/{image}")
    assert response.status == 200
    assert response.content_type == "image/jpeg"
    frame = await response.read()
    assert frame.startswith(b"\xff\xd8") and frame.endswith(b"\xff\xd9")
    return frame


async def test_manual_snapshot_is_separate(hass, tmp_path, backend, monkeypatch, hass_client):
    from homeassistant.exceptions import HomeAssistantError

    calls = []

    async def capture(command):
        calls.append(command)
        if len(calls) > 1:
            raise OSError
        return b"\xff\xd8fixture\xff\xd9"

    monkeypatch.setattr("custom_components.iegeek.local_probe_command", lambda directory: ("fixture",))
    monkeypatch.setattr("custom_components.iegeek.button.capture_jpeg", capture)
    entry = await configure(hass, tmp_path)
    frame = await press_snapshot(hass, entry, await hass_client())
    assert calls == [("fixture",)]
    assert entry.runtime_data.data.media is None
    button = entity_id(hass, entry, "button", "take_snapshot")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    assert entry.runtime_data.manual_image == frame
    runtime = entry.runtime_data
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert runtime.manual_image is None




async def test_requested_settings(hass, tmp_path, backend, monkeypatch):
    monkeypatch.setattr("custom_components.iegeek.local_probe_command", lambda directory: ("fixture",))
    backend.preferences = {"pir_sensitivity": "6", "sd_duration": "ten_seconds"}
    entry = await configure(hass, tmp_path)
    for key, option in (("pir_sensitivity", "1"), ("sd_duration", "twenty_seconds")):
        target = entity_id(hass, entry, "select", key)
        assert hass.states.get(target).state == backend.preferences[key]
        await hass.services.async_call("select", "select_option",
                                       {"entity_id": target, "option": option}, blocking=True)
        assert hass.states.get(target).state == option
    assert backend.preferences == {"pir_sensitivity": "1", "sd_duration": "twenty_seconds"}
    from homeassistant.exceptions import HomeAssistantError
    calls = []

    def sync(path, command, timeout):
        calls.append(command)
        return {"ok": True, "synced": backend.preferences if len(calls) == 1 else {}}

    monkeypatch.setattr("custom_components.iegeek.backend.startup.unix_request", sync)
    service = {"entity_id": entity_id(hass, entry, "button", "deliver_preferences")}
    assert not calls
    await hass.services.async_call("button", "press", service, blocking=True)
    assert calls == [{"deliver_startup_preferences": True}]
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("button", "press", service, blocking=True)
    assert backend.mode == "dormancy"
    assert await hass.config_entries.async_unload(entry.entry_id)




async def test_opt_in_detection_requests(hass, tmp_path, backend, monkeypatch):
    monkeypatch.setattr("custom_components.iegeek.local_probe_command", lambda directory: ("fixture",))
    human = {"general_motion": "enabled", "human_detection": "enabled", "human_day": "enabled",
             "human_night": "disabled", "human_precision": "3"}
    backend.preferences = {"pir_sensitivity": "6", "sd_duration": "ten_seconds", **human}
    entry = await configure(hass, tmp_path)
    registry = entity_registry.async_get(hass)
    targets = {key: entity_id(hass, entry, "select", key) for key in human}
    assert await hass.config_entries.async_unload(entry.entry_id)
    for target in targets.values():
        assert registry.async_get(target).disabled
        registry.async_update_entity(target, disabled_by=None)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for key, target in targets.items():
        assert hass.states.get(target).state == human[key]
    await hass.services.async_call("select", "select_option", {
        "entity_id": targets["human_night"], "option": "enabled",
    }, blocking=True)
    assert hass.states.get(targets["human_night"]).state == "enabled"
    await hass.services.async_call("select", "select_option", {
        "entity_id": targets["general_motion"], "option": "disabled",
    }, blocking=True)
    assert hass.states.get(targets["general_motion"]).state == "disabled"
    assert backend.preferences["pir_sensitivity"] == "6"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_human_area_actions(hass, tmp_path, backend, monkeypatch, hass_client):
    from homeassistant.exceptions import HomeAssistantError
    from custom_components.iegeek.backend import human_area

    sent = []

    async def send(directory, command, payload, value):
        assert directory == tmp_path and command == ("fixture",)
        if len(sent) == 2:
            raise ConnectionError
        sent.append((payload, value))

    monkeypatch.setattr("custom_components.iegeek.local_probe_command", lambda directory: ("fixture",))
    monkeypatch.setattr(human_area, "request_setting", send)
    entry = await configure(hass, tmp_path)
    target = entity_id(hass, entry, "camera", "snapshot")
    client = await hass_client()
    response = await client.get("/iegeek/human-area.js")
    assert response.status == 200
    assert "iegeek-human-area" in await response.text()

    async def apply(points=None):
        data = {"entity_id": target}
        if points is not None:
            data["points"] = points
        await hass.services.async_call(DOMAIN, "set_human_area" if points is not None
                                       else "clear_human_area", data, blocking=True)

    area = [10, 10, 50, 10, 90, 10, 90, 50, 90, 90, 50, 90, 10, 90, 10, 50]
    attr = "last_acknowledged_human_area"
    assert attr not in hass.states.get(target).attributes
    with pytest.raises(HomeAssistantError):
        await apply([0]*16)
    await apply(area)
    assert hass.states.get(target).attributes[attr] == area
    assert hass.states.get(target).attributes["human_area_supported"]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(target).attributes[attr] == area
    assert len(sent) == 1
    await apply()
    assert hass.states.get(target).attributes[attr] == []
    with pytest.raises(HomeAssistantError, match="unconfirmed"):
        await apply(area)
    assert hass.states.get(target).attributes[attr] == []
    assert sent == [({"set_human_area": area}, human_area.encode_area(area)),
                    ({"set_human_area": []}, "[]")]
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("socket_enabled")
async def test_vendor_live_entry(hass, monkeypatch):
    from contextlib import asynccontextmanager
    from unittest.mock import Mock

    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.iegeek import direct

    socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    opened = asyncio.Event()
    closed = asyncio.Event()
    transport = Mock()
    frames = await asyncio.to_thread(subprocess.check_output, [
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240",
        "-frames:v", "35", "-c:v", "libx264", "-tune", "zerolatency",
        "-bf", "0", "-f", "h264", "pipe:1",
    ])

    @asynccontextmanager
    async def connect(host, port, camera_id, profile):
        assert camera_id == "fixture"
        opened.set()
        try:
            yield Mock(session=Mock(status="dormancy"))
        finally:
            closed.set()

    async def stream(connection, lan, device, *, on_video):
        assert lan is transport.return_value
        await asyncio.to_thread(on_video, frames, 0)
        await asyncio.Future()

    from custom_components.iegeek import relay
    monkeypatch.setattr(relay, "load_profile", lambda settings: settings)
    from custom_components.iegeek import paired
    monkeypatch.setattr(paired, "resolve", lambda: ("fixture.invalid", 1234))
    monkeypatch.setattr(direct, "load_runtime", lambda: (connect, transport, stream))
    entry = MockConfigEntry(domain=DOMAIN, unique_id="camera:fixture", data={
        "vendor_live": {"device": {"deviceUUID": "fixture"}, "profile": {},
                        "host": "fixture.invalid", "port": 1234,
                        "bind_ip": "192.0.2.1", "camera_ip": "192.0.2.2"},
    })
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    url = await camera.async_get_stream_source(hass, entity_id(hass, entry, "camera", "live"))
    assert not opened.is_set()
    async with asyncio.timeout(12), ClientSession() as client, client.get(url) as response:
        assert response.status == 200
        data = await response.content.readexactly(188 * 200)
        assert await hass.config_entries.async_unload(entry.entry_id)
        await closed.wait()
    transport.return_value.close.assert_called_once()
    decoded = await asyncio.to_thread(subprocess.run, [
        "ffmpeg", "-v", "error", "-f", "mpegts", "-i", "pipe:0", "-frames:v", "1",
        "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1",
    ], input=data, capture_output=True, check=True)
    assert len(decoded.stdout) == 320 * 240 * 3 // 2
