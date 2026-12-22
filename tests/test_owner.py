"""Verify one-time account selection without contacting the vendor."""

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enable_custom_integrations")]


async def test_owner_setup(hass, monkeypatch):
    from cloudedge.client import CloudEdgeClient
    from custom_components.iegeek.paired import load_profile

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
    assert labels == {"1": "1. Camera (…4321)", "2": "2. Camera (…6789)"}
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
    assert await manager.async_unload(entry.entry_id)
