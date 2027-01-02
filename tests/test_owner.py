"""Verify one-time account selection without contacting the vendor."""
import asyncio
import json
from threading import RLock

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from custom_components.iegeek.paired import load_profile

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enable_custom_integrations")]


async def test_owner_setup(hass, monkeypatch, hass_ws_client):
    from cloudedge.client import CloudEdgeClient

    attempts = []

    def login(client):
        attempts.append(True)
        if len(attempts) == 1:
            raise RuntimeError("temporary-password")
        client.session_data = {"userID": 34}
        return True

    def owned(client, enhance):
        assert not enhance
        assert client.app_profile.source_app == "81"
        assert not client.enable_network_ping
        if len(attempts) == 2:
            return []
        return [{}, dict(serial_number="987654321", device_id=11, host_key="unrelated"),
                dict(serial_number="123456789", device_id=12, host_key="media-key"),
                dict(serial_number="987654320", device_id=13, host_key="")]

    monkeypatch.setattr(CloudEdgeClient, "authenticate", login)
    monkeypatch.setattr(CloudEdgeClient, "_get_owned_devices", owned)
    manager = hass.config_entries
    flow = await manager.flow.async_init("iegeek", context={"source": config_entries.SOURCE_USER})
    step = await manager.flow.async_configure(flow["flow_id"], {"next_step_id": "owner"})
    form = dict(email="@".join(("fixture", "example.invalid")), password="temporary-password",
                bind_ip="192.0.2.10", camera_ip="192.0.2.11")
    failed = await manager.flow.async_configure(step["flow_id"], dict(form, camera_ip=form["bind_ip"]))
    assert failed["errors"] == {"camera_ip": "same_ip"}
    assert not attempts
    for error in ("owner_setup_failed", "no_cameras"):
        failed = await manager.flow.async_configure(step["flow_id"], form)
        assert failed["errors"] == {"base": error}
        assert form["password"] not in repr(failed)
    picker = await manager.flow.async_configure(step["flow_id"], form)
    assert picker["step_id"] == "camera"
    labels = next(iter(picker["data_schema"].schema.values())).container
    assert labels == {"1": "Camera · Serial ending 4321", "2": "Camera · Serial ending 6789"}
    result = await manager.flow.async_configure(step["flow_id"], {"camera": "2"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done()
    assert len(attempts) == 3
    assert entry.data == {"vendor_live": dict(
        bind_ip=form["bind_ip"], camera_ip=form["camera_ip"],
        identity=dict(serial_number="123456789", device_id=12,
                      host_key="media-key", owner_user_id=34))}
    assert load_profile(entry.data["vendor_live"])["device"]["hostKey"] == "media-key"
    assert await manager.async_reload(entry.entry_id)
    assert len(attempts) == 3
    from homeassistant.components.camera import StreamType
    from homeassistant.components.camera.helper import get_camera_from_entity_id
    from homeassistant.helpers import entity_registry
    ids = entity_registry.async_entries_for_config_entry(entity_registry.async_get(hass), entry.entry_id)
    camera_id, = [e.entity_id for e in ids if e.domain == "camera"]
    assert len([e for e in ids if e.domain == "sensor"]) == 3
    def formats():
        return get_camera_from_entity_id(hass, camera_id).camera_capabilities.frontend_stream_types

    from unittest.mock import Mock
    from homeassistant.exceptions import Unauthorized
    from custom_components.iegeek.talk import offer
    request = {"type": "iegeek/talk", "entity_id": camera_id, "offer": "invalid"}
    user = Mock()
    user.user.is_admin = False
    with pytest.raises(Unauthorized):
        offer(hass, user, request)
    ws = await hass_ws_client()
    await ws.send_json_auto_id(request)
    assert (await ws.receive_json())["error"]["code"] == "disabled"
    assert formats() == {StreamType.WEB_RTC, StreamType.HLS}
    options = await manager.options.async_init(entry.entry_id)
    await manager.options.async_configure(options["flow_id"], {"playback": "webrtc", "talk": True})
    await hass.async_block_till_done()
    assert formats() == {StreamType.WEB_RTC}
    assert entry.runtime_data.talk is not None
    await ws.send_json_auto_id(request)
    assert (await ws.receive_json())["success"]
    assert (await ws.receive_json())["event"]["type"] == "error"
    assert not get_camera_from_entity_id(hass, camera_id)._viewers
    assert not entry.runtime_data.feeds
    options = await manager.options.async_init(entry.entry_id)
    await manager.options.async_configure(options["flow_id"], {"playback": "hls"})
    await hass.async_block_till_done()
    assert formats() == {StreamType.HLS}
    manager.async_update_entry(entry, options={"use_hls": True})
    await manager.async_reload(entry.entry_id)
    assert formats() == {StreamType.HLS}
    options = await manager.options.async_init(entry.entry_id)
    playback = next(k for k in options["data_schema"].schema if str(k) == "playback")
    assert playback.default() == "hls"
    assert await manager.async_unload(entry.entry_id)


async def discover(hass, hostname="123456789", mac="dc1ed5000001", ip="192.0.2.11"):
    from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

    return await hass.config_entries.flow.async_init(
        "iegeek", context={"source": config_entries.SOURCE_DHCP},
        data=DhcpServiceInfo(ip=ip, macaddress=mac, hostname=hostname))


@pytest.mark.parametrize("changes", [
    {"hostname": "espressif"}, {"hostname": "12345678a"},
    {"mac": "aa0000000001"}, {"ip": "8.8.8.8"}, {"ip": "127.0.0.1"},
])
async def test_ignore_unrelated(hass, changes):
    assert (await discover(hass, **changes))["reason"] == "not_camera"


@pytest.mark.parametrize("override", [False, True])
async def test_dhcp(hass, monkeypatch, override):
    from unittest.mock import AsyncMock
    from homeassistant.components import network
    from cloudedge.client import CloudEdgeClient

    calls = []

    def login(client):
        calls.append(True)
        client.session_data = {"userID": 34}
        return True

    monkeypatch.setattr(CloudEdgeClient, "authenticate", login)
    monkeypatch.setattr(CloudEdgeClient, "_get_owned_devices",
        lambda client, enhance: [dict(serial_number="123456789", device_id=12, host_key="media-key")])
    lookup = AsyncMock(side_effect=["192.0.2.10", "192.0.2.30"])
    monkeypatch.setattr(network, "async_get_source_ip", lookup)
    step = await discover(hass)
    assert step["step_id"] == "owner"
    fields = {str(k): k for k in step["data_schema"].schema}
    assert fields["camera_ip"].description["suggested_value"] == "192.0.2.11"
    assert not calls
    configure = hass.config_entries.flow.async_configure
    form = dict(email="@".join(("fixture", "example.invalid")), password="temporary-password",
                camera_ip="192.0.2.12" if override else "192.0.2.11")
    picker = await configure(step["flow_id"], form)
    result = await configure(picker["flow_id"], {"camera": "1"})
    entry = result["result"]
    await hass.async_block_till_done()
    if override:
        assert "camera_mac" not in entry.data["vendor_live"]
    else:
        assert entry.data["vendor_live"]["camera_mac"] == "dc1ed5000001"
        assert (await discover(hass, ip="8.8.8.8"))["reason"] == "not_camera"
        assert entry.data["vendor_live"]["camera_ip"] == "192.0.2.11"
        changed = await discover(hass, ip="192.0.2.22", hostname="espressif")
        assert changed["reason"] == "already_configured"
        await hass.async_block_till_done()
        assert entry.data["vendor_live"]["camera_ip"] == "192.0.2.22"
        assert entry.data["vendor_live"]["bind_ip"] == "192.0.2.30"
    from homeassistant.helpers import device_registry, entity_registry
    registry = entity_registry.async_get(hass)
    def entity_devices():
        return {e.entity_id: e.device_id for e in
                entity_registry.async_entries_for_config_entry(registry, entry.entry_id)}
    before = entity_devices()
    device_id, = set(before.values())
    assert device_id
    device = device_registry.async_get(hass).async_get(device_id)
    assert device.identifiers == {("iegeek", entry.unique_id)}
    assert device.manufacturer == "ieGeek"
    original = entry.data["vendor_live"]
    manager = hass.config_entries
    async def start():
        return await manager.flow.async_init("iegeek", context={
            "source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id,
        })

    change = await start()
    assert change["step_id"] == "reconfigure"
    assert "media-key" not in repr(change)
    fields = {str(k): k for k in change["data_schema"].schema}
    assert fields["camera_ip"].description["suggested_value"] == original["camera_ip"]
    old = entry.runtime_data
    invalid = await configure(change["flow_id"], {"camera_ip": "8.8.8.8"})
    assert invalid["errors"] == {"camera_ip": "invalid_ip"}
    assert entry.runtime_data is old
    same = {"camera_ip": original["camera_ip"], "bind_ip": original["bind_ip"]}
    if not override:
        same.pop("bind_ip")
        lookup.side_effect = None
        lookup.return_value = original["bind_ip"]
    assert (await configure(change["flow_id"], same))["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.runtime_data is old and entry.data["vendor_live"] == original

    if not override:
        stale = await start()
        await discover(hass, ip="192.0.2.45")
        await hass.async_block_till_done()
        assert (await configure(stale["flow_id"], same))["reason"] == "network_changed"
        assert entry.data["vendor_live"]["camera_ip"] == "192.0.2.45"
        assert entry.data["vendor_live"]["camera_mac"] == original["camera_mac"]
        old = entry.runtime_data

    change = await start()
    fixed = {"camera_ip": "192.0.2.60", "bind_ip": "192.0.2.40"}
    assert (await configure(change["flow_id"], fixed))["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.runtime_data is not old
    assert before == entity_devices()
    assert entry.data["vendor_live"] == {**fixed, "identity": original["identity"]}
    assert len(calls) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("socket_enabled")
async def test_core_dhcp_matcher(hass, monkeypatch):
    from homeassistant import loader
    from homeassistant.components import dhcp
    from homeassistant.components.dhcp.models import DHCPData, DATA_DHCP

    matchers = [m for m in await loader.async_get_dhcp(hass) if m["domain"] == "iegeek"]
    assert matchers
    data = DHCPData(dhcp.async_index_integration_matchers(matchers))
    hass.data[DATA_DHCP] = data
    hass.config.components.add("dhcp")
    watcher = dhcp.WatcherBase(hass, data)
    flows = []
    monkeypatch.setattr(dhcp.discovery_flow, "async_create_flow",
                        lambda h, domain, context, info, **kwargs: flows.append(info))
    watcher.async_process_client("192.0.2.60", "123456789", "aa0000000001")
    assert not flows
    watcher.async_process_client("192.0.2.61", "123456789", "dc1ed5000001")
    assert len(flows) == 1
    assert flows[0].macaddress == "dc1ed5000001"

    async def suggestion():
        manager = hass.config_entries.flow
        flow = await manager.async_init("iegeek", context={"source": config_entries.SOURCE_USER})
        step = await manager.async_configure(flow["flow_id"], {"next_step_id": "owner"})
        field = next(k for k in step["data_schema"].schema if str(k) == "camera_ip")
        manager.async_abort(flow["flow_id"])
        return (field.description or {}).get("suggested_value")

    assert await suggestion() == "192.0.2.61"
    watcher.async_process_client("192.0.2.62", "123456780", "dc1ed5000002")
    assert await suggestion() is None


async def test_optional_vendor(hass, monkeypatch, hass_client):
    from homeassistant.setup import async_setup_component
    assert await async_setup_component(hass, "diagnostics", {})
    from homeassistant.helpers.entity import Entity
    from homeassistant.core import callback
    writes = []
    original = Entity.async_write_ha_state
    @callback
    def count(entity):
        if hasattr(entity, "cloud") or getattr(entity, "_field", None) in ("state", "reconnects"):
            writes.append(entity.entity_id)
        original(entity)
    monkeypatch.setattr(Entity, "async_write_ha_state", count)

    from unittest.mock import Mock
    from homeassistant.helpers import entity_registry
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.iegeek import cloud
    from cloudedge.mqtt import CloudEdgeMqttListener

    manager = hass.config_entries
    settings = dict(bind_ip="192.0.2.10", camera_ip="192.0.2.11",
                    identity=dict(serial_number="123456789", device_id=12,
                                  host_key="media-key", owner_user_id=34))
    entry = MockConfigEntry(domain="iegeek", unique_id="camera:fixture",
                            data={"vendor_live": settings})
    entry.add_to_hass(hass)
    client = Mock(_state_lock=RLock(), session_data={"userID": 34, "apiServer": "fixture", "openapiServer": "fixture"},
                  _device_tokens={"serial": {"token": "fixture", "t":"1"}})
    client._format_sn.return_value = "serial"
    client._get_owned_devices.return_value = [dict(serial_number="123456789", device_id=12, host_key="media-key")]
    client._get_owned_devices.return_value[0].update(
        capability_version=91, capabilities={"lwm": 1, "lwm3": 15, "afq": 53, "sla": 7, "rbl": 1, "sdv": 7, "flk": 3, "flp": 1, "led": 1})
    client.get_device_config.return_value = {"iot": {"102": 0, "103": 1, "202": 2,
        "182": 0, "183": 0, "152": 70, "231": 1,
        "178": 0, "201": 2, "154": 27, "156": 2, "1007": 98, "114": 1, "105": 5,
        "115": "57.915G", "116": "57.914G"}}
    client.set_device_config.return_value = True
    from custom_components.iegeek import owner  # Import before patching the status client.
    monkeypatch.setattr(cloud, "account", lambda *args: client)
    monkeypatch.setattr(CloudEdgeMqttListener, "start", lambda self: True)
    client.get_mqtt_config.return_value = dict(mqtt_host="fixture.invalid", mqtt_port=443,
        mqtt_access_id="id", mqtt_signature="example", user_id=34)
    assert await manager.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client.authenticate.assert_not_called()

    async def options(**values):
        step = await manager.options.async_init(entry.entry_id)
        result = await manager.options.async_configure(step["flow_id"], values)
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        if entry.runtime_data.cloud:
            async with asyncio.timeout(4):
                while entry.runtime_data.cloud.listener is None:
                    await asyncio.sleep(.01)

    from custom_components.iegeek.diagnostics import async_get_config_entry_diagnostics
    assert (await async_get_config_entry_diagnostics(hass, entry))["vendor"] is None
    form = await manager.options.async_init(entry.entry_id)
    invalid = await manager.options.async_configure(form["flow_id"], {
        "vendor": True, "motion_alerts": True, "motion_push": False,
    })
    assert invalid["errors"] == {"motion_alerts": "motion_required"}
    client.authenticate.assert_not_called()
    manager.options.async_abort(form["flow_id"])

    await options(vendor=True, email="@".join(("user","example.invalid")),
                  password="not-saved", motion_push=True, motion_alerts=True, vendor_controls=True)
    assert "not-saved" not in repr((entry.data,entry.options))
    state = entry.runtime_data.cloud
    client.set_device_config.assert_not_called()
    assert state.status == "ready"
    ids = entity_registry.async_entries_for_config_entry(entity_registry.async_get(hass), entry.entry_id)
    device_id, = {e.device_id for e in ids}
    assert device_id
    def lookup(suffix):
        return hass.states.get(next(e.entity_id for e in ids if e.unique_id.endswith(suffix)))
    assert all(lookup(":vendor_" + code).state == "unknown" for code in ("106", "150", "151"))
    assert lookup(":vendor_request_102").state == "Off"
    assert lookup(":vendor_request_103").state == "On"
    flicker = lookup(":vendor_request_202")
    assert flicker.attributes["options"] == ["50 Hz", "60 Hz"]
    assert flicker.state == "60 Hz"
    assert lookup(":vendor_request_182").state == "Off"
    assert lookup(":vendor_request_183").state == "Audio"
    assert lookup(":vendor_request_231").state == "Audio 1"
    volume = lookup(":vendor_request_152")
    assert float(volume.state) == 70
    assert set(cloud.ALARM_CODES) <= set(client.get_device_config.call_args.args[1])
    interval = lookup(":vendor_request_178")
    assert interval.state == "Off"
    assert interval.attributes["options"] == ["Off", "2 minutes", "5 minutes", "10 minutes"]
    assert "178" in client.get_device_config.call_args.args[1]
    alarm_mode = lookup(":vendor_request_201")
    assert alarm_mode.state == "Custom"
    assert alarm_mode.attributes["options"] == ["Power Saving", "Performance", "Custom"]
    assert "201" in client.get_device_config.call_args.args[1]
    assert lookup(":vendor_154").state == "27"
    assert lookup(":vendor_156").state == "charged"
    assert lookup(":vendor_1007").state == "98"
    assert lookup(":vendor_114").state == "normal"
    assert {"115", "116"} <= set(client.get_device_config.call_args.args[1])
    free = lookup(":vendor_sd_free")
    assert float(free.state) == 99.998
    assert free.attributes["total_capacity"] == "57.915G"
    assert free.attributes["free_capacity"] == "57.914G"
    assert lookup(":vendor_105").state == "10"
    assert lookup(":vendor_motion").state == "unknown"
    writes.clear()
    entry.runtime_data.update("connecting")
    entry.runtime_data.update("connecting")
    entry.runtime_data.update("idle")
    assert writes == [lookup(":stream_state").entity_id] * 2
    writes.clear()
    state.connection(True)
    state.connection(True)
    assert writes == [lookup(":vendor_connected").entity_id]
    writes.clear()
    report = await async_get_config_entry_diagnostics(hass, entry)
    assert report["vendor"]["controls_enabled"]
    assert report["vendor"]["profile_choices"]["Anti-flicker"] == ["50 Hz", "60 Hz"]
    assert "PIR sensitivity" not in report["vendor"]["profile_choices"]
    state.controls = False
    disabled = await async_get_config_entry_diagnostics(hass, entry)
    assert not disabled["vendor"]["controls_enabled"]
    assert disabled["vendor"]["profile_choices"] == report["vendor"]["profile_choices"]
    assert not state.setting_choices("Anti-flicker")
    state.controls = True
    browser = await hass_client()
    async with browser.get(f"/api/diagnostics/config_entry/{entry.entry_id}") as response:
        assert response.status == 200
        assert (await response.json())["data"] == report
    assert report["vendor"]["motion_connected"] and report["vendor"]["status"] == "ready"
    assert report["video"]["subscriptions"] == report["sd"]["pending_reads"] == 0
    assert not any(value in json.dumps(report) for value in
                   ("fixture", "123456789", "192.0.2.", "media-key", "example.invalid"))
    assert client.get_device_config.call_count == 1
    for device, code in (("99", 1), ("12", 11)):
        state.listener._dispatch(json.dumps({"evt": code,"deviceID": device}).encode())
    await hass.async_block_till_done()
    assert lookup(":vendor_motion").state == "unknown"
    state.listener._dispatch(b'{"params":{"result":{"evt":"1","deviceID":"12"}}}')
    await hass.async_block_till_done()
    assert lookup(":vendor_motion").attributes["event_type"] == "pir"
    from datetime import timedelta
    calendar = lookup(":vendor_history").entity_id
    async def reports(start, end):
        result = await hass.services.async_call(
            "calendar", "get_events",
            {"entity_id": calendar, "start_date_time": start, "end_date_time": end},
            blocking=True, return_response=True,
        )
        return result[calendar]["events"]

    assert len(state.motion_history) == 1
    received = state.motion_history[0][0]
    assert lookup(":vendor_motion").attributes["sequence"] == state.motion_history[0][2]
    assert lookup(":vendor_motion").attributes["received_at"] == received.isoformat()
    minute = timedelta(minutes=1)
    assert not await reports(received - minute, received)
    assert [item["summary"] for item in await reports(received, received + minute)] == ["PIR report"]
    from unittest.mock import AsyncMock, patch
    from homeassistant.components.media_player import BrowseError
    from homeassistant.util.dt import as_local
    from custom_components.iegeek.media_source import IeGeekMediaSource
    media = IeGeekMediaSource(hass)
    card = entry.runtime_data.sd_card
    target = as_local(received)
    from custom_components.iegeek.backend.sd import SdClip
    image_id = lookup(":sd_image").entity_id
    seq = state.motion_history[0][2]
    async def motion_picture(number, **options):
        result = await hass.services.async_call("iegeek", "load_motion_image",
            {"entity_id": image_id, "sequence": number, **options}, blocking=True, return_response=True)
        return result[image_id]

    clip = SdClip(target.replace(tzinfo=None, microsecond=0), 10)
    with patch.object(card, "report_day", AsyncMock(return_value=[clip])) as fresh, \
            patch.object(card, "cached_day", return_value=[]) as cached, \
            patch.object(card, "cached_file", return_value=None), \
            patch.object(card, "prepare", AsyncMock(return_value="file")) as prepare, \
            patch.object(card, "saved", return_value="fixture.mp4"), \
            patch("custom_components.iegeek.image._recording_picture", return_value=(b"jpeg", [1.04])):
        assert not (await motion_picture(seq + 1, cache_only=False))["loaded"]
        assert not (await motion_picture(seq))["loaded"]
        fresh.assert_not_awaited()
        assert (await motion_picture(seq, cache_only=False))["frame_offset"] == 1.04
        fresh.assert_awaited_once_with(target.replace(tzinfo=None), None)
        cached.return_value = [clip]
        assert (await motion_picture(seq))["loaded"]
        cached.return_value = [clip, SdClip(clip.start, 20)]
        assert not (await motion_picture(seq, cache_only=False))["loaded"]
        fresh.return_value = [SdClip(clip.start - timedelta(seconds=10), 10)]
        cached.return_value = []
        assert not (await motion_picture(seq, cache_only=False))["loaded"]
        prepare.assert_awaited_once_with(clip)
    intervals = ["000000-000010", "115900-115910", "235900-235910"]
    with patch.object(card, "execute", AsyncMock(return_value=intervals)) as execute:
        root = await media.async_browse_media(Mock(identifier=None))
        motion, = [folder for folder in root.children if folder.identifier.endswith("/motion")]
        history = await media.async_browse_media(motion)
        report, = history.children
        assert "PIR received" in report.title
        with pytest.raises(BrowseError, match="no longer available"):
            await media.async_browse_media(Mock(identifier=report.identifier + "x"))
        execute.assert_not_awaited()
        result = await media.async_browse_media(report)
        await media.async_browse_media(report)
        execute.assert_awaited_once()
        assert execute.await_args.args[0].day == target.date()
        assert len([child for child in result.children if child.can_play]) == 3
        seconds = target.hour * 3600 + target.minute * 60 + target.second + target.microsecond / 1e6
        choices = {0: "00:00:00", 43140: "11:59:00", 86340: "23:59:00"}
        closest = min(choices, key=lambda value: (abs(seconds - value), -value))
        assert choices[closest] in result.children[0].title
        assert "camera time" in result.children[0].title
        assert (await media.async_resolve_media(result.children[0])).mime_type == "video/mp4"
        from custom_components.iegeek.media_source import SdClip
        stamp = target.replace(tzinfo=None, microsecond=0)
        covering = SdClip(stamp - timedelta(seconds=8), 10)
        later = SdClip(stamp + timedelta(seconds=2), 10)
        with patch.object(card, "day", AsyncMock(return_value=[later, covering])):
            overlap = await media.async_browse_media(report)
            assert overlap.children[0].identifier.endswith(covering.identifier)
            assert "Includes report time" in overlap.children[0].title
            assert overlap.children[1].identifier.endswith(later.identifier)
            assert "Includes report time" not in overlap.children[1].title
            with patch("custom_components.iegeek.media_source.as_local",
                       return_value=target.replace(microsecond=0) + timedelta(seconds=12)):
                gap = await media.async_browse_media(report)
                assert "No clip covers report time" in gap.title
                assert gap.children[0].identifier.endswith(later.identifier)
        midnight = target.replace(hour=0, minute=0, second=3)
        with patch("custom_components.iegeek.media_source.as_local", return_value=midnight):
            early = await media.async_browse_media(report)
            assert early.children[-1].identifier.endswith("/sd/" + (target.date() - timedelta(days=1)).isoformat())
        execute.assert_awaited_once()
    assert client.get_device_config.call_count == 1
    await state.request("SD recording length", "20 seconds")
    assert writes == [lookup(":vendor_motion").entity_id, lookup(":vendor_observed").entity_id]
    client.set_device_config.assert_called_once_with("123456789", {"104":0, "105":3}, False)
    assert lookup(":vendor_105").state == "10"
    # Setup and the setting readback suppress automatic refreshes for an hour.
    assert client.get_device_config.call_count == 2
    assert state.cancel_pending is None
    relay = entry.runtime_data
    # Advance the activity gate relative to the loop's monotonic clock.
    assert 3590 < state.next_read - hass.loop.time() <= 3600
    state.next_read -= 3500
    state.motion("pir")
    assert state.cancel_pending is None
    state.next_read -= 100
    relay.update("connecting")
    assert state.cancel_pending is None
    relay.update("live")
    pending = state.cancel_pending
    assert pending is not None
    state.motion("pir")
    relay.update("live")
    assert state.cancel_pending is pending
    client.get_device_config.return_value = {"iot": {"154": "19", "156": 0}}
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    async def fire():
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
        await hass.async_block_till_done(wait_background_tasks=True)

    await fire()
    assert client.get_device_config.call_count == 3
    assert lookup(":vendor_154").state == "19"
    assert lookup(":vendor_sd_free").state == "unknown"
    assert "free_capacity" not in lookup(":vendor_sd_free").attributes
    assert state.cancel_pending is None and relay.task is None
    state.motion("pir")
    assert state.cancel_pending is None
    previous = state.observed
    state.next_read = 0
    state.motion("motion")
    client.get_device_config.return_value = {"iot": {"154": "999"}}
    await fire()
    assert state.status == "refresh_failed" and state.observed == previous
    assert lookup(":vendor_154").state == "19"
    state.motion("pir")
    assert state.cancel_pending is None
    from homeassistant.exceptions import HomeAssistantError
    for partial in ({"156": 2}, {"154": "bad", "156": 2}):
        client.get_device_config.return_value = {"iot": partial}
        with pytest.raises(HomeAssistantError):
            await state.refresh()
        assert lookup(":vendor_154").state == "19" and state.observed == previous
    client.get_device_config.return_value = {"iot": {"154": 0}}
    await state.refresh()
    assert state.status == "ready" and lookup(":vendor_154").state == "0"
    state.next_read = 0
    state.motion("pir")
    await state.refresh()
    assert state.cancel_pending is None
    state.next_read = 0
    state.motion("pir")
    assert state.cancel_pending is not None
    events = await reports(received, received + minute)
    assert [event["summary"] for event in events[-3:]] == ["PIR report"] * 3
    assert "Motion report" in {event["summary"] for event in events}
    assert state.motion_history.maxlen == 500
    old_motion_state = lookup(":vendor_motion").state
    await options(vendor=False)
    assert not state.events and hass.states.is_state(calendar, "unavailable")
    await fire()
    assert client.get_device_config.call_count == 8
    assert state.cancel_pending is None and state.video_changed not in relay.listeners
    client.set_device_config.assert_called_once()
    assert "vendor_session" not in entry.data and state.closed and not state.listeners
    assert entry.runtime_data.cloud is None
    camera = lookup(":live").entity_id
    async def area(points=None):
        data = {"entity_id": camera}
        if points is not None:
            data["points"] = points
        await hass.services.async_call(
            "iegeek", "clear_human_area" if points is None else "set_human_area", data, blocking=True)

    with pytest.raises(HomeAssistantError, match="Enable vendor"):
        await area()
    client.set_device_config.assert_called_once()
    saved = list(state.motion_history)
    await options(vendor=True, email="@".join(("user","example.invalid")),
                  password="not-saved", motion_push=True, motion_alerts=True, vendor_controls=True)
    resumed = entry.runtime_data.cloud
    assert list(resumed.motion_history) == saved
    assert await reports(received, received + minute) == events
    assert lookup(":vendor_motion").state in ("unknown", old_motion_state)
    assert hass.states.get(camera).attributes["vendor_human_area_supported"]
    calls_before = client.get_device_config.call_count
    with pytest.raises(HomeAssistantError, match="overlapping"):
        await area([50, 50] * 8)
    client.set_device_config.assert_called_once()
    shape = [40, 40, 50, 40, 60, 40, 60, 50, 60, 60, 50, 60, 40, 60, 40, 50]
    await area(shape)
    client.set_device_config.assert_called_with("123456789", {
        "232": '[{"type":1,"points":[40,40,50,40,60,40,60,50,60,60,50,60,40,60,40,50]}]'
    }, False)
    attrs = hass.states.get(camera).attributes
    assert attrs["last_vendor_human_area_request"] == shape
    assert "human_area_acknowledged_at" not in attrs
    client.set_device_config.return_value = False
    with pytest.raises(HomeAssistantError, match="vendor did not confirm"):
        await area()
    assert hass.states.get(camera).attributes["last_vendor_human_area_request"] == shape
    client.set_device_config.return_value = True
    await area()
    client.set_device_config.assert_called_with("123456789", {"232": "[]"}, False)
    assert hass.states.get(camera).attributes["last_vendor_human_area_request"] == []
    assert client.get_device_config.call_count == calls_before
    assert all("232" not in call.args[1] for call in client.get_device_config.call_args_list)
    async def press(mode):
        await hass.services.async_call("button", "press", {
            "entity_id": lookup(":vendor_night_" + mode).entity_id}, blocking=True)

    count = client.set_device_config.call_count
    for mode, value in (("full_color", 1), ("black_and_white", 2), ("intelligent_vision", 0)):
        await press(mode)
        client.set_device_config.assert_called_with("123456789", {"209": value}, False)
    assert client.set_device_config.call_count == count + 3
    client.set_device_config.return_value = False
    with pytest.raises(HomeAssistantError, match="vendor did not confirm"):
        await press("intelligent_vision")
    assert client.get_device_config.call_count == calls_before
    assert all("209" not in call.args[1] for call in client.get_device_config.call_args_list)
    assert lookup(":vendor_request_201").state == "unknown"
    client.set_device_config.return_value = True
    client.get_device_config.return_value = {"iot": {"154": 42, "201": "2"}}
    for option, value in (("Power Saving", 0), ("Performance", 1), ("Custom", 2)):
        await hass.services.async_call("select", "select_option", {
            "entity_id": alarm_mode.entity_id, "option": option}, blocking=True)
        client.set_device_config.assert_called_with("123456789", {"201": value}, False)
        assert lookup(":vendor_request_201").state == "Custom"
    assert all("369" not in call.args[1] for call in client.get_device_config.call_args_list)
    assert lookup(":vendor_request_178").state == "unknown"
    before = client.set_device_config.call_count
    with pytest.raises(HomeAssistantError, match="unavailable"):
        await resumed.request("Alarm interval", "1 minute")
    assert client.set_device_config.call_count == before
    client.get_device_config.return_value["iot"]["178"] = "4"
    for label, code in (("2 minutes", 2), ("5 minutes", 4), ("10 minutes", 5), ("Off", 0)):
        await hass.services.async_call("select", "select_option", {
            "entity_id": interval.entity_id, "option": label}, blocking=True)
        client.set_device_config.assert_called_with("123456789", {"178": code}, False)
        assert lookup(":vendor_request_178").state == "5 minutes"
    assert client.set_device_config.call_count == before + 4
    assert lookup(":vendor_request_152").state == "unknown"
    client.get_device_config.return_value["iot"].update({"152": "70", "182": 0, "183": 0, "231": 1})
    before = client.set_device_config.call_count
    for prop, labels in (("183", ["Audio", "Light", "Both"]), ("231", ["Audio 1", "Audio 2", "Audio 3"]),
                          ("182", ["Off", "On"])):
        for value, option in enumerate(labels, start=int(prop == "231")):
            await hass.services.async_call("select", "select_option", {
                "entity_id": lookup(":vendor_request_" + prop).entity_id, "option": option}, blocking=True)
            client.set_device_config.assert_called_with("123456789", {prop: value}, False)
    assert lookup(":vendor_request_182").state == "Off"
    for value in (0, 42, 100):
        await hass.services.async_call("number", "set_value", {
            "entity_id": volume.entity_id, "value": value}, blocking=True)
        client.set_device_config.assert_called_with("123456789", {"152": value}, False)
        assert float(lookup(":vendor_request_152").state) == 70
    for value in (-1, 101, 0.5, True):
        with pytest.raises(HomeAssistantError):
            await resumed.request_alarm_volume(value)
    assert client.set_device_config.call_count == before + 11
    duration = lookup(":vendor_request_325")
    assert duration.attributes["options"] == ["10 seconds", "20 seconds", "30 seconds"]
    await hass.services.async_call("select", "select_option", {
        "entity_id": duration.entity_id, "option": "20 seconds"}, blocking=True)
    client.set_device_config.assert_called_with("123456789", {"325": 1}, False)
    with pytest.raises(HomeAssistantError):
        await resumed.request("Alarm duration", "Keep on")
    reads = client.get_device_config.call_count
    for key, value in (("on", 1), ("off", 0)):
        await hass.services.async_call("button", "press", {
            "entity_id": lookup(":vendor_alarm_lights_" + key).entity_id}, blocking=True)
        client.set_device_config.assert_called_with("123456789", {"330": value}, False)
    assert client.get_device_config.call_count == reads
    assert all(not {"125", "209", "230", "232", "330"}.intersection(call.args[1])
               for call in client.get_device_config.call_args_list)
    client.get_device_config.return_value["iot"].update({"102": "0", "103": 1, "202": "2"})
    writes_before = client.set_device_config.call_count
    for prop, label, value in (("102", "On", 1), ("103", "Off", 0),
                               ("202", "50 Hz", 1), ("202", "60 Hz", 2)):
        await hass.services.async_call("select", "select_option", {
            "entity_id": lookup(":vendor_request_" + prop).entity_id, "option": label}, blocking=True)
        client.set_device_config.assert_called_with("123456789", {prop: value}, False)
        assert lookup(":vendor_request_202").state == "60 Hz"
    with pytest.raises(HomeAssistantError):
        await resumed.request("Anti-flicker", "Auto")
    assert client.set_device_config.call_count == writes_before + 4
    resumed.motion("pir")
    assert resumed.motion_history[-1][2] == saved[-1][2] + 1
    count = client.set_device_config.call_count
    client.get_device_config.return_value["iot"].update({"106": "0", "150": 1, "151": "6", "207": "1", "208": 0, "211": "0"})
    reads_before = client.get_device_config.call_count
    phone_messages = []
    fail_text = False
    async def phone_notify(call):
        if fail_text:
            raise RuntimeError("fixture delivery failed")
        phone_messages.append(call.data)
    hass.services.async_register("notify", "mobile_app_example", phone_notify)
    await options(vendor=True, motion_push=True, vendor_controls=False,
                  motion_phone="mobile_app_example", phone_cooldown=60)
    state = entry.runtime_data.cloud
    start_sequence = state.motion_sequence
    now = 100
    monkeypatch.setattr(cloud, "monotonic", lambda: now)
    state.motion("pir")
    state.motion("motion")
    now = 159
    state.motion("pir")
    assert state.motion_sequence == start_sequence + 3
    assert len(state.phone_tasks) == 1
    await hass.async_block_till_done()
    assert len(phone_messages) == 1 and "image" not in phone_messages[0]["data"]
    assert client.get_device_config.call_count == reads_before + 1
    assert {"106", "150", "151", "207", "208", "211"} <= set(client.get_device_config.call_args.args[1])
    assert lookup(":vendor_106").state == "off"
    assert lookup(":vendor_150").state == "on"
    assert lookup(":vendor_151").state == "6"
    assert lookup(":vendor_207").state == "on"
    assert lookup(":vendor_208").state == "off"
    assert lookup(":vendor_211").state == "off"
    assert client.set_device_config.call_count == count
    client.get_device_config.return_value["iot"].update({"106": 2, "150": 9, "151": 11, "207": 2, "208": True, "211": "bad"})
    await entry.runtime_data.cloud.refresh()
    assert all(lookup(":vendor_" + code).state == "unknown" for code in ("106", "150", "151", "207", "208", "211"))
    assert resumed.closed and not resumed.listeners
    assert hass.states.get(volume.entity_id) is None or hass.states.is_state(volume.entity_id, "unavailable")
    assert not set(cloud.BASIC_FLAGS).intersection(client.get_device_config.call_args.args[1])
    assert not set(cloud.ALARM_CODES).intersection(client.get_device_config.call_args.args[1])
    now = 160
    state.motion("motion")
    await asyncio.gather(*state.phone_tasks)
    assert len(phone_messages) == 2
    now = 220
    fail_text = True
    state.motion("pir")
    await asyncio.gather(*state.phone_tasks)
    fail_text = False
    state.motion("pir")
    await asyncio.gather(*state.phone_tasks)
    assert len(phone_messages) == 3
    await options(vendor=True, motion_push=True, vendor_controls=True, motion_phone="off")
    entry.runtime_data.cloud.motion("pir")
    await hass.async_block_till_done()
    assert len(phone_messages) == 3
    assert float(hass.states.get(volume.entity_id).state) == 70
    original_session = entry.data["vendor_session"]
    device = client._get_owned_devices.return_value[0]
    client.authenticate.reset_mock()
    client._get_owned_devices.reset_mock()
    with patch.object(client, "_get_owned_devices", return_value=[dict(device, host_key="wrong")]):
        step = await manager.options.async_init(entry.entry_id)
        failed = await manager.options.async_configure(step["flow_id"], {
            "vendor": True, "motion_push": True, "vendor_controls": True, "refresh_features": True})
        assert failed["errors"] == {"base": "features_failed"}
        assert entry.data["vendor_session"] == original_session
        manager.options.async_abort(step["flow_id"])
    device["capabilities"]["flk"] = 15
    await options(vendor=True, motion_push=True, vendor_controls=True, refresh_features=True)
    assert "refresh_features" not in entry.options
    assert lookup(":vendor_request_202").attributes["options"] == ["Off", "50 Hz", "60 Hz", "Auto"]
    assert entry.data["vendor_session"]["token"] == original_session["token"]
    client._get_owned_devices.assert_called_once_with(enhance=False)
    client.authenticate.assert_not_called()
    assert client.set_device_config.call_count == count
    await manager.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert await cloud.motion_store(hass, entry.entry_id).async_load() is None


@pytest.mark.parametrize("route", ["automatic", "manual", "unload", "exhausted", "disabled"])
async def test_motion_start_recovery(hass, monkeypatch, route):
    from datetime import timedelta
    from unittest.mock import Mock
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
    from custom_components.iegeek import cloud
    import cloudedge.mqtt as mqtt

    entry = MockConfigEntry(domain="iegeek", data={"vendor_session": {"serial": "fixture"}},
                            options={"motion_push": route != "disabled"})
    entry.add_to_hass(hass)
    entry.runtime_data = Mock(listeners=set())
    client = Mock(_state_lock=RLock(), _device_tokens={})
    client.get_device_config.return_value = {"iot": {"154": 42}}
    monkeypatch.setattr(cloud, "restore", lambda saved: client)
    listeners = [Mock() for _ in range(5)]
    for listener in listeners:
        listener.start.return_value = False
    listeners[-1].start.return_value = True
    if route == "automatic":
        listeners[1].start.side_effect = OSError
        listeners[2].start.return_value = True
    if route == "manual":
        listeners[1].start.return_value = True
    factory = Mock(side_effect=listeners)
    monkeypatch.setattr(mqtt, "CloudEdgeMqttListener", factory)
    state = cloud.Cloud(hass, entry)

    async def advance(seconds):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done(wait_background_tasks=True)

    await state.start()
    assert state.status == "ready" and state.listener is None
    if route == "disabled":
        await state.refresh()
        await state.close()
        factory.assert_not_called()
        return
    listeners[0].stop.assert_called_once()
    await advance(20)
    assert factory.call_count == 1
    if route == "unload":
        await state.close()
        await advance(31)
        assert factory.call_count == 1 and state.cancel_retry is None
        return
    if route == "manual":
        await state.refresh()
    else:
        await advance(31)
        listeners[1].stop.assert_called_once()
        await advance(121)
        if route == "exhausted":
            await advance(601)
            await advance(1200)
            assert factory.call_count == 4 and state.cancel_retry is None
            await state.refresh()
    active = state.listener
    assert active is listeners[{"automatic": 2, "manual": 1, "exhausted": 4}[route]]
    assert client.get_device_config.call_count == (1 if route == "automatic" else 2)
    state.connection(False)
    await state.refresh()
    await advance(1200)
    assert state.listener is active and state.cancel_retry is None
    await state.close()
    active.stop.assert_called_once()


async def test_status_rejection_and_recovery(hass):
    from unittest.mock import Mock
    from cloudedge.client import AuthenticationError
    from homeassistant.exceptions import HomeAssistantError
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.iegeek.cloud import Cloud

    entry = MockConfigEntry(domain="iegeek", data={"vendor_session": {"serial": "fixture"}})
    entry.runtime_data = Mock(listeners=set())
    state = Cloud(hass, entry)
    state.client = Mock(_state_lock=RLock(), _device_tokens={})
    rejected = AuthenticationError("private response", details={"error_code": "1023"})
    state.client.get_device_config.side_effect = [
        {"iot": {"154": 37}}, rejected, rejected,
        AuthenticationError("platform credentials"), {"iot": {"154": 36}},
    ]
    await state.refresh()
    previous = state.observed
    state.next_read = 0
    await state._refresh_after_activity()
    assert state.status == "reconnect_required"
    with pytest.raises(HomeAssistantError, match="rejected the saved session") as exc:
        await state.refresh()
    assert "private response" not in str(exc.value)
    with pytest.raises(HomeAssistantError, match="Check connectivity"):
        await state.refresh()
    assert state.status == "refresh_failed"
    assert state.observed == previous and state.values == {"154": 37}
    await state.refresh()
    assert state.status == "ready" and state.values == {"154": 36}
    await state.close()


async def test_renewed_credentials_survive_restart(hass, monkeypatch):
    from copy import deepcopy
    from unittest.mock import Mock
    from homeassistant.exceptions import HomeAssistantError
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.iegeek import cloud

    original = dict(email="@".join(("user", "example.invalid")), serial="123456789", device="12",
                    session=dict(apiServer="fixture", openapiServer="fixture",
                                 userID=34, userToken="owner",
                                 iotPlatformKeys={"accessid": "old", "accesskey": "key"}),
                    token={"token": "old-device", "t": "1"})
    entry = MockConfigEntry(domain="iegeek", data={"vendor_session": deepcopy(original)})
    entry.add_to_hass(hass)
    entry.runtime_data = Mock(listeners=set())
    state = cloud.Cloud(hass, entry)
    client = state.client = cloud.restore(state.saved)
    serial = client._format_sn(original["serial"])
    client._get_signature_for_openapi = Mock(return_value=("fixture", 1))
    client.authenticate = Mock(side_effect=AssertionError)

    def rotate(**kwargs):
        client.session_data["iotPlatformKeys"]["accessid"] = "new"
        client.session_data["mqtt"] = {"mqtt_access_id": "new"}
        client.session_data["unrelated"] = "ignore"

    def devices(**kwargs):
        client._device_tokens[serial] = {"token": "renewed", "t": "2"}
        client._device_tokens["other"] = {"token": "ignore", "t": "3"}

    def response(code):
        r = Mock(status_code=200)
        r.json.return_value = {"errid": code, "iot": {"154": 42}}
        return r

    client._fetch_iot_config = Mock(side_effect=rotate)
    client._refresh_device_tokens = Mock(side_effect=devices)
    client._make_request = Mock(side_effect=[response(401), response(0)])
    await state.refresh()
    assert client._make_request.call_count == 2
    client.authenticate.assert_not_called()
    assert "ignore" not in repr(entry.data)
    assert original["token"]["token"] == "old-device"
    await state.close()

    restarted = cloud.Cloud(hass, entry)
    client = restarted.client = cloud.restore(restarted.saved)
    assert client._device_tokens[serial] == {"token": "renewed", "t": "2"}
    assert client.session_data["mqtt"]["mqtt_access_id"] == "new"
    client._get_signature_for_openapi = Mock(return_value=("fixture", 1))
    client._make_request = Mock(return_value=response(0))
    saved = entry.data
    await restarted.refresh()
    assert entry.data is saved and client._make_request.call_count == 1
    assert client._make_request.call_args.kwargs["params"]["accessid"] == "new"
    client._device_tokens[serial]["token"] = "later"
    client.get_device_config = Mock(return_value={"iot": {}})
    with pytest.raises(HomeAssistantError):
        await restarted.refresh()
    assert entry.data is saved
    hass.config_entries.async_update_entry(entry, data={})
    client.get_device_config.return_value = {"iot": {"154": 41}}
    await restarted.refresh()
    assert "vendor_session" not in entry.data
    await restarted.close()


async def test_motion_history_burst(hass):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from custom_components.iegeek.cloud import Cloud, motion_store

    entry = SimpleNamespace(entry_id="history", data={"vendor_session": {}},
                            options={"motion_push": True},
                            runtime_data=SimpleNamespace(listeners=set()))
    store = motion_store(hass, entry.entry_id)
    await store.async_save([["broken", "pir", 1], ["2026-12-25", "motion", 2],
                            None, ["2026-12-25T00:00:00+00:00", "other", 3]])
    cloud = Cloud(hass, entry)
    await cloud.load_history()
    assert not cloud.motion_history
    cloud._history_store.async_delay_save = Mock(wraps=cloud._history_store.async_delay_save)
    for _ in range(502):
        cloud.motion("pir")
    assert cloud._history_store.async_delay_save.call_count == 1
    assert len(cloud.motion_history) == 500
    assert cloud.motion_history[0][2] == 3
    from datetime import timedelta
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done(wait_background_tasks=True)
    rows = await store.async_load()
    assert len(rows) == 500 and rows[-1][2] == 502
    cloud.motion("motion")
    assert cloud._history_store.async_delay_save.call_count == 2
    await cloud.close()
    fresh = Cloud(hass, entry)
    await fresh.load_history()
    assert fresh.motion_history == cloud.motion_history
    await fresh.close()


@pytest.mark.parametrize("mode", ["default", "status", "missing", "phone", "picture"])
async def test_setup_status_session(hass, monkeypatch, mode):
    from cloudedge.client import CloudEdgeClient

    calls = []

    def login(client):
        calls.append("login")
        client.session_data = {"userID": 34, "apiServer": "fixture", "openapiServer": "fixture"}
        return True

    def owned(client, enhance):
        calls.append("list")
        for sn, token in [("987654321", "other-token"), ("123456789", "chosen-token")]:
            if mode != "missing" or token == "other-token":
                client._remember_device_token({"snNum": sn, "deviceSignature": token, "t": "1"})
        return [dict(serial_number="987654321", device_id=11, host_key="other-key"),
                dict(serial_number="123456789", device_id=12, host_key="chosen-key", capability_version=91, capabilities={"lwm": "1", "afq": "53"})]

    def status(client, sn, codes):
        assert "178" not in codes and "201" not in codes and "369" not in codes
        calls.append(("status", sn))
        assert client._device_tokens == {"0000000123456789": {"token": "chosen-token", "t": "1"}}
        return {"iot": {"154": 43}}

    monkeypatch.setattr(CloudEdgeClient, "authenticate", login)
    monkeypatch.setattr(CloudEdgeClient, "_get_owned_devices", owned)
    monkeypatch.setattr(CloudEdgeClient, "get_device_config", status)
    manager = hass.config_entries
    flow = await manager.flow.async_init("iegeek", context={"source": config_entries.SOURCE_USER})
    async def submit(data):
        return await manager.flow.async_configure(flow["flow_id"], data)
    notifications = []
    async def notify(call):
        notifications.append(call.data)
    hass.services.async_register("notify", "mobile_app_fixture", notify)
    await submit({"next_step_id": "owner"})
    form = dict(email="@".join(("fixture", "example.invalid")), password="temporary-password",
                bind_ip="192.0.2.10", camera_ip="192.0.2.11")
    if mode in ("phone", "picture", "missing"):
        from cloudedge.mqtt import CloudEdgeMqttListener
        monkeypatch.setattr(CloudEdgeMqttListener, "start", lambda self: True)
        monkeypatch.setattr(CloudEdgeClient, "get_mqtt_config", lambda self: {
            "mqtt_host": "fixture.invalid", "mqtt_port": 443, "mqtt_access_id": "id",
            "mqtt_signature": "example", "user_id": 34})
        form["motion_phone"] = "mobile_app_fixture" + (":picture" if mode == "picture" else "")
    elif mode == "status":
        form["keep_status"] = True
    picker = await submit(form)
    assert picker["step_id"] == "camera"
    assert all(secret not in repr(picker) for secret in ("chosen-token", "other-token", form["password"]))
    result = await submit({"camera": "2"})
    if mode == "missing":
        assert result["step_id"] == "video_only"
        assert not manager.async_entries("iegeek")
        result = await submit({})
    entry = result["result"]
    await hass.async_block_till_done(wait_background_tasks=True)
    assert all(secret not in repr((entry.data, entry.options))
               for secret in ("other-token", "other-key", form["password"], "keep_status"))
    assert calls[:2] == ["login", "list"]
    if mode in ("phone", "picture"):
        from unittest.mock import AsyncMock
        from homeassistant.helpers import entity_registry
        from homeassistant.util.dt import as_local
        from custom_components.iegeek import cloud
        from custom_components.iegeek.backend.sd import SdClip
        assert entry.options["motion_push"] and not entry.runtime_data.cloud.controls
        state = entry.runtime_data.cloud
        image = entity_registry.async_get(hass).async_get_entity_id(
            "image", "iegeek", f"{entry.unique_id}:sd_image")
        card = entry.runtime_data.sd_card
        async def day(target, selected):
            if state.motion_sequence != 1:
                return []
            return [SdClip(as_local(state.motion_history[-1][0]).replace(tzinfo=None, microsecond=0), 10)]
        fresh, prepare = AsyncMock(side_effect=day), AsyncMock(return_value="file")
        monkeypatch.setattr(card, "report_day", fresh)
        monkeypatch.setattr(card, "prepare", prepare)
        monkeypatch.setattr(card, "saved", lambda key: "fixture.mp4")
        monkeypatch.setattr("custom_components.iegeek.image._recording_picture", lambda *args: (b"jpeg", [1]))
        monkeypatch.setattr(cloud, "_PICTURE_DELAY", 0)
        for _ in range(2):
            state.motion("pir")
            await asyncio.gather(*state.phone_tasks)
        assert notifications[0]["message"].startswith("PIR")
        assert "image" not in notifications[0]["data"]
        assert notifications[0]["data"]["tag"] != notifications[-1]["data"]["tag"]
        if mode == "picture":
            assert len(notifications) == 3
            assert notifications[1]["data"]["image"] == f"/api/image_proxy/{image}"
            assert notifications[1]["data"]["tag"] == notifications[0]["data"]["tag"]
            assert fresh.await_count == 2 and prepare.await_count == 1
        else:
            assert len(notifications) == 2
            fresh.assert_not_awaited()
        monkeypatch.setattr(cloud, "_PICTURE_DELAY", 60)
        state.motion("motion")
        await hass.async_block_till_done()
        assert len(state.phone_tasks) == (mode == "picture")
    elif mode == "status":
        assert calls[2:] == [("status", "123456789")]
        assert entry.runtime_data.cloud.status == "ready"
        assert not entry.runtime_data.cloud.push and not entry.runtime_data.cloud.controls
        from homeassistant.helpers import entity_registry
        entities = entity_registry.async_entries_for_config_entry(entity_registry.async_get(hass), entry.entry_id)
        assert not any(":vendor_night_" in entity.unique_id for entity in entities)
        assert entry.data["vendor_session"]["alarm_interval_mask"] == 53
        assert entry.data["vendor_session"]["alarm_modes"] is True
        assert entry.data["vendor_session"]["token"]["token"] == "chosen-token"
    else:
        assert len(calls) == 2 and "vendor_session" not in entry.data
        assert not entry.options.get("motion_phone")
    assert await manager.async_unload(entry.entry_id)
    if mode == "picture":
        assert not state.phone_tasks


@pytest.mark.parametrize("case", ["ok", "denied", "missing", "cancel"])
async def test_new_camera_qr(hass, monkeypatch, case):
    from unittest.mock import Mock
    from cloudedge.client import CloudEdgeClient
    import requests

    calls = []
    def login(client):
        calls.append("login")
        client.session_data = {"userID": 34, "userToken": "session-fixture",
                               "apiServer": "https://example.invalid",
                               "openapiServer": "https://example.invalid"}
        client.BASE_URL = client.session_data["apiServer"]
        return True

    def request(session, url, **kwargs):
        calls.append("token")
        assert url == "https://example.invalid/v1/app/token/get"
        assert not kwargs["allow_redirects"]
        assert kwargs["timeout"] == 15
        params = kwargs["params"]
        assert params["timezone"] == "UTC0:0" and params["region"] == "Europe/London"
        assert params["phoneCode"] == "44" and params["countryCode"] == "GB"
        assert params["timestamp"].endswith("Z") and params["userID"] == "34"
        assert params["signature"] and kwargs["headers"]["X-Ca-Sign"]
        assert "account-password" not in repr(kwargs)
        response = Mock(status_code=200)
        data = {"resultCode": 1001, "token": "qr-fixture"}
        if case == "denied":
            data["resultCode"] = 400
        if case == "missing":
            data = {"resultCode": 1001, "result": {"token": "qr-fixture"}}
        response.json.return_value = data
        return response

    def devices(client, enhance):
        calls.append("list")
        assert client.session_data["userToken"] == "session-fixture"
        return [dict(serial_number="123456789", device_id=12, host_key="fresh-media-key")]

    monkeypatch.setattr(CloudEdgeClient, "authenticate", login)
    monkeypatch.setattr(CloudEdgeClient, "_get_owned_devices", devices)
    monkeypatch.setattr(requests.Session, "get", request)
    manager = hass.config_entries
    flow = await manager.flow.async_init("iegeek", context={"source": config_entries.SOURCE_USER})
    async def submit(data):
        return await manager.flow.async_configure(flow["flow_id"], data)
    step = await submit({"next_step_id": "pair"})
    assert not calls and step["step_id"] == "pair"
    wifi = await submit({"email": "@".join(("test", "example.invalid")), "password": "account-password"})
    assert calls == ["login", "token"]
    assert all(s not in repr(wifi) for s in ("account-password", "session-fixture", "qr-fixture"))
    if case in ("denied", "missing"):
        assert wifi["errors"] == {"base": "token_failed"}
        manager.flow.async_abort(flow["flow_id"])
        return
    assert wifi["step_id"] == "wifi"
    bad = await submit({"ssid": "example", "wifi_password": 'invalid"secret'})
    assert bad["errors"] == {"base": "wifi_invalid"} and "secret" not in repr(bad)
    scan = await submit({"ssid": "café", "wifi_password": "wifi-fixture"})
    assert scan["step_id"] == "scan"
    qr, = scan["data_schema"].schema.values()
    assert qr.config["data"] == 's:"café",p:"wifi-fixture",t:"qr-fixture"'
    assert qr.config["error_correction_level"] == "medium"
    assert calls == ["login", "token"]
    if case == "cancel":
        manager.flow.async_abort(flow["flow_id"])
        assert not manager.async_entries("iegeek")
        return
    network = await submit({})
    assert network["step_id"] == "network"
    assert "password" not in network["data_schema"].schema
    assert "wifi-fixture" not in repr(network)
    assert calls == ["login", "token"]
    picker = await submit({"camera_ip": "192.0.2.11", "bind_ip": "192.0.2.10"})
    assert picker["step_id"] == "camera"
    result = await submit({"camera": "1"})
    entry = result["result"]
    assert calls == ["login", "token", "list"]
    assert entry.data["vendor_live"]["identity"]["host_key"] == "fresh-media-key"
    assert all(s not in repr((entry.data, entry.options)) for s in
               ("account-password", "wifi-fixture", "session-fixture", "qr-fixture", "café"))
    await hass.async_block_till_done()
    assert await manager.async_unload(entry.entry_id)


async def test_setup_qr_admin_form(hass, hass_client, monkeypatch):
    from homeassistant.setup import async_setup_component
    from custom_components.iegeek import pairing

    monkeypatch.setattr(pairing, "setup_token", lambda *args: ("qr-example", {"userID": 34}))
    assert await async_setup_component(hass, "config", {})
    assert await async_setup_component(hass, "iegeek", {})
    client = await hass_client()
    base = "/api/config/config_entries/flow"
    async with client.post(base, json={"handler": "iegeek"}) as response:
        assert response.status == 200
        url = base + "/" + (await response.json())["flow_id"]
    async def submit(data):
        async with client.post(url, json=data) as response:
            assert response.status == 200
            return await response.json()

    await submit({"next_step_id": "pair"})
    wifi = await submit({"email": "@".join(("test", "example.invalid")), "password": "account-fixture"})
    assert "account-fixture" not in repr(wifi)
    scan = await submit({"ssid": "fixture-network", "wifi_password": "private-fixture"})
    qr = scan["data_schema"][0]["selector"]["qr_code"]
    assert qr["data"] == 's:"fixture-network",p:"private-fixture",t:"qr-example"'
    network = await submit({})
    assert network["step_id"] == "network"
    async with client.get(url) as response:
        assert response.status == 200
        current = await response.json()
        assert all(value not in repr((network, current)) for value in
                   ("private-fixture", "fixture-network", "qr-example", "account-fixture"))
    async with client.delete(url) as response:
        assert response.status == 200
    assert not hass.config_entries.async_entries("iegeek")


@pytest.mark.parametrize("recovery", ["login", "refresh", "disable"])
async def test_optional_reauth_keeps_media_loaded(hass, monkeypatch, recovery):
    from unittest.mock import Mock
    from cloudedge.client import AuthenticationError
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers import issue_registry
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.iegeek import cloud

    manager = hass.config_entries
    settings = dict(bind_ip="192.0.2.10", camera_ip="192.0.2.11",
                    identity=dict(serial_number="123456789", device_id=12,
                                  host_key="media-key", owner_user_id=34))
    email = "@".join(("account", "example.invalid"))
    saved = dict(session={"userID": 34, "userToken": "old", "apiServer": "fixture",
                          "openapiServer": "fixture"}, email=email, serial="123456789",
                 device="12", token={"token": "old", "t": "1"})
    entry = MockConfigEntry(domain="iegeek", unique_id="camera:fixture",
                            data={"vendor_live": settings, "vendor_session": saved},
                            options={"vendor": True, "playback": "webrtc"})
    entry.add_to_hass(hass)
    client = Mock(_state_lock=RLock(), _device_tokens={})
    client._format_sn.return_value = "fixture"
    client.get_device_config.side_effect = AuthenticationError("private", details={"error_code": "1023"})
    monkeypatch.setattr(cloud, "account", lambda *args: client)
    assert await manager.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    relay = entry.runtime_data
    assert entry.state == config_entries.ConfigEntryState.LOADED
    assert relay.cloud.status == "reconnect_required" and not relay.closed
    assert not relay.feeds and not relay.sd_card._pending
    relay.cloud.next_read = 0
    relay.cloud.activity()
    assert relay.cloud.cancel_pending is None
    with pytest.raises(HomeAssistantError, match="Reconnect"):
        await relay.cloud.request("SD recording length", "10 seconds")
    client.set_device_config.assert_not_called()
    def active():
        return list(entry.async_get_active_flows(hass, {config_entries.SOURCE_REAUTH}))
    prompt, = active()
    assert prompt["step_id"] == "reauth_confirm"
    issue = "config_entry_reauth_iegeek_" + entry.entry_id
    issues = issue_registry.async_get(hass)
    assert issues.async_get_issue("homeassistant", issue)
    with pytest.raises(HomeAssistantError):
        await relay.cloud.refresh()
    await hass.async_block_till_done()
    assert active() == [prompt] and entry.runtime_data is relay
    client.get_device_config.side_effect = None
    client.get_device_config.return_value = {"iot": {"154": 47}}
    if recovery == "refresh":
        await relay.cloud.refresh()
        assert entry.runtime_data is relay and relay.cloud.status == "ready"
    elif recovery == "disable":
        options = await manager.options.async_init(entry.entry_id)
        await manager.options.async_configure(options["flow_id"], {"vendor": False, "playback": "webrtc"})
        await hass.async_block_till_done()
        assert "vendor_session" not in entry.data and entry.runtime_data.cloud is None
    else:
        credentials = {"email": email, "password": "fixture-password"}
        client._get_owned_devices.return_value = [dict(serial_number="123456789", device_id=12, host_key="media-key")]
        def login():
            client.session_data = dict(saved["session"], userToken="new", userID=35)
            return True
        client.authenticate.side_effect = login
        failed = await manager.flow.async_configure(prompt["flow_id"], credentials)
        assert failed["errors"] == {"base": "reauth_failed"}
        assert "fixture-password" not in repr(failed)
        assert entry.data["vendor_session"] == saved and entry.runtime_data is relay
        client.authenticate.side_effect = None
        client.session_data = dict(saved["session"], userToken="new")
        client._device_tokens["fixture"] = {"token": "new", "t": "2"}
        result = await manager.flow.async_configure(prompt["flow_id"], credentials)
        assert result["reason"] == "reauth_successful"
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.data["vendor_session"]["session"]["userToken"] == "new"
        assert "fixture-password" not in repr((entry.data, entry.options))
        assert entry.runtime_data.cloud.status == "ready"
    assert entry.data["vendor_live"] == settings and entry.options["playback"] == "webrtc"
    assert not active() and not issues.async_get_issue("homeassistant", issue)
    assert await manager.async_unload(entry.entry_id)


@pytest.mark.parametrize("caps", [None, {}, {"lwm": 0}, {"lwm": 2}, {"lwm": True}, {"lwm3": 15}])
async def test_unsupported_alarm_profile(hass, caps):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from homeassistant.exceptions import HomeAssistantError
    from custom_components.iegeek import cloud

    client = Mock(session_data={"userID": 34}, _device_tokens={"camera": {"token": "test", "t": "1"}})
    client._format_sn.return_value = "camera"
    config = {"device": {"snNum": "camera", "deviceID": 12},
              "profile": {"extra_params": {"clientid": 34}}}
    saved = cloud.camera_session(client, config, "fixture", {"capabilities": caps})
    state = cloud.Cloud(hass, SimpleNamespace(
        options={"vendor_controls": True}, data={"vendor_session": saved}))
    state.client = client
    assert not state.alarm_modes and "201" not in state.status_codes and "369" not in state.status_codes
    with pytest.raises(HomeAssistantError, match="unavailable"):
        await state.request("Alarm work mode", "Custom")
    client.set_device_config.assert_not_called()


@pytest.mark.parametrize("version, mask, expected", [
    (21, 53, 0), (22, "64", 64), (91, None, 0), (91, True, 0),
    (91, -1, 0), (91, 128, 0), (None, 53, 0), (91, "bad", 0),
])
async def test_interval_capabilities(version, mask, expected):
    from custom_components.iegeek.cloud import _interval_mask

    assert _interval_mask({"capability_version": version}, {"afq": mask}) == expected


async def test_interval_legacy_and_partial_profiles(hass):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from homeassistant.exceptions import HomeAssistantError
    from custom_components.iegeek.cloud import Cloud

    state = Cloud(hass, SimpleNamespace(options={"vendor_controls": True},
                                        data={"vendor_session": {"alarm_modes": True}}))
    state.client = Mock()
    assert not state.sound_light and not set(("152", "182", "183", "231")).intersection(state.status_codes)
    with pytest.raises(HomeAssistantError):
        await state.request_alarm_volume(50)
    with pytest.raises(HomeAssistantError):
        await state.request("Sound and light alarm", "On")
    assert not state.setting_choices("Alarm interval")
    assert "178" not in state.status_codes
    with pytest.raises(HomeAssistantError, match="unavailable"):
        await state.request("Alarm interval", "Off")
    state.client.set_device_config.assert_not_called()
    state.saved["alarm_interval_mask"] = 75
    assert list(state.setting_choices("Alarm interval")) == ["30 seconds", "Off", "1 minute", "3 minutes"]
    assert "178" in state.status_codes


@pytest.mark.parametrize("version,sla,sdv,supported,duration", [
    (76, 7, 7, False, 0), (77, "7", "15", True, 15), (91, True, 7, False, 0),
    (91, 3, 7, False, 0), (91, 7, 5, True, 0), (91, 7, None, True, 0),
])
async def test_alarm_capabilities(version, sla, sdv, supported, duration):
    from unittest.mock import Mock
    from custom_components.iegeek.cloud import camera_session

    client = Mock(session_data={"userID": 34}, _device_tokens={"camera": {"token": "test", "t": "1"}})
    client._format_sn.return_value = "camera"
    config = {"device": {"snNum": "camera", "deviceID": 12},
              "profile": {"extra_params": {"clientid": 34}}}
    saved = camera_session(client, config, "fixture", {
        "capability_version": version, "capabilities": {"sla": sla, "sdv": sdv}})
    assert saved["sound_light"] is supported
    assert not saved["red_blue_alarm"]
    assert saved["alarm_duration_mask"] == duration


async def test_basic_camera_capabilities(hass):
    from types import SimpleNamespace
    from custom_components.iegeek.cloud import Cloud, _basic_features

    assert _basic_features(5, {"flp": 1, "led": False, "flk": -1}) == {}
    assert _basic_features(6, {"flp": "1", "led": 1, "other": 1}) == {"flp": 1, "led": 1}
    state = Cloud(hass, SimpleNamespace(options={"vendor_controls": True}, data={"vendor_session": {}}))
    assert not set(("102", "103", "202")).intersection(state.status_codes)
    state.saved["basic_features"] = _basic_features(91, {"flk": "12"})
    assert state.setting_choices("Anti-flicker") == {"Off": 0, "Auto": 3}
    assert "202" in state.status_codes and "102" not in state.status_codes


async def test_refresh_capabilities_transport(hass, monkeypatch):
    from unittest.mock import Mock
    from cloudedge.client import CloudEdgeClient
    from custom_components.iegeek.cloud import refresh_features

    saved = dict(session={"userID": 34, "userToken": "existing", "apiServer": "fixture",
                          "openapiServer": "fixture"}, email="@".join(("fixture", "example.invalid")), serial="123456789",
                 device="12", token={"token": "old", "t": "1"})
    settings = dict(bind_ip="192.0.2.10", camera_ip="192.0.2.11",
                    identity=dict(serial_number="123456789", device_id=12,
                                  host_key="media-key", owner_user_id=34))
    row = dict(snNum="123456789", deviceID=12, hostKey="media-key",
               capability=json.dumps({"ver": 91, "caps": {"flk": 3, "sla": 7, "unused": "private"}}))
    reply = Mock()
    reply.json.return_value = {"resultCode": "1001", "ipc": [
        dict(row, snNum="other", capability={"ver": 91, "caps": {"flk": 15}}), row]}
    request = Mock(return_value=reply)
    monkeypatch.setattr(CloudEdgeClient, "_make_request", request)
    monkeypatch.setattr(CloudEdgeClient, "authenticate", Mock(side_effect=AssertionError))
    flags = await hass.async_add_executor_job(refresh_features, settings, saved)
    request.assert_called_once()
    assert request.call_args.args[1].endswith("/getDevice.action")
    assert request.call_args.kwargs["data"]["userToken"] == "existing"
    assert flags["basic_features"] == {"flk": 3} and flags["sound_light"]
    assert "private" not in repr(flags) and "token" not in flags and "session" not in flags
    row.pop("capability")
    with pytest.raises(ValueError):
        await hass.async_add_executor_job(refresh_features, settings, saved)


@pytest.mark.parametrize("address", ["192.0.2.12", "192.0.2.99"])
async def test_multiple_dhcp_choices(hass, monkeypatch, address):
    from homeassistant.components import dhcp
    from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
    from custom_components.iegeek import owner

    hass.config.components.add("dhcp")
    monkeypatch.setattr(dhcp, "async_discovered_service_info", lambda hass: [
        DhcpServiceInfo(ip=f"192.0.2.{index}", macaddress=f"dc1ed50000{index}",
                        hostname="123456789" if index != 13 else "other")
        for index in (12, 13, 11)
    ])
    seen = []
    monkeypatch.setattr(owner, "owner_choices", lambda form, session: seen.append(form) or {})
    flow = hass.config_entries.flow
    start = await flow.async_init("iegeek", context={"source": config_entries.SOURCE_USER})
    step = await flow.async_configure(start["flow_id"], {"next_step_id": "owner"})
    form = dict(email="fixture", password="temporary", bind_ip="192.0.2.10", camera_ip=address)
    for value in ("8.8.8.8", address):
        field = step["data_schema"].schema["camera_ip"]
        assert field.config["options"] == ["192.0.2.11", "192.0.2.12"]
        step = await flow.async_configure(step["flow_id"], dict(form, camera_ip=value))
        if value != address:
            assert step["errors"] == {"camera_ip": "invalid_ip"}
            assert not seen
    assert step["errors"] == {"base": "no_cameras"}
    assert len(seen) == 1 and seen[0]["camera_ip"] == address
    assert "camera_mac" not in seen[0]
