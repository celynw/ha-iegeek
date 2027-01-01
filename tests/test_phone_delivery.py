"""Built-in Companion App delivery with real Core services and registry."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from homeassistant.core import SupportsResponse
from homeassistant.helpers import entity_registry

from custom_components.iegeek import cloud


@pytest.mark.parametrize("outcome", ["removed", "wrong_sequence", "replaced", "matched"])
async def test_delayed_phone_picture(hass, monkeypatch, outcome):
    """Keep the first alert and never attach an unrelated SD picture."""
    phone = "mobile_app_fixture"
    entry = SimpleNamespace(entry_id="test", unique_id="fixture", title="Camera")
    client = SimpleNamespace(hass=hass, entry=entry, closed=False)
    image = entity_registry.async_get(hass).async_get_or_create(
        "image", "iegeek", "fixture:sd_image"
    ).entity_id
    stamp = "2025-04-02T08:00:00"
    hass.states.async_set(image, "ready", {"recording_start": stamp})
    alerts, loads = [], []
    sent = asyncio.Event()
    resume = asyncio.Event()

    async def notify(call):
        alerts.append(call.data)
        sent.set()
        await resume.wait()

    async def load(call):
        loads.append(call.data)
        if outcome == "replaced":
            hass.states.async_set(image, "ready", {"recording_start": "2025-04-02T08:05:00"})
        return {image: {"loaded": True, "recording_start": stamp,
                        "sequence": 43 if outcome == "wrong_sequence" else 42}}

    hass.services.async_register("notify", phone, notify)
    hass.services.async_register("iegeek", "load_motion_image", load,
                                 supports_response=SupportsResponse.ONLY)
    monkeypatch.setattr(cloud, "_PICTURE_DELAY", 0)
    async with asyncio.timeout(5):
        task = asyncio.create_task(cloud.Cloud._phone_alert(
            client, phone + ":picture", datetime.now(UTC), "pir", 42
        ))
        try:
            await sent.wait()
            if outcome == "removed":
                hass.services.async_remove("notify", phone)
        finally:
            resume.set()
            await task
    assert alerts[0]["data"] == {"tag": "iegeek-test-42"}
    if outcome == "removed":
        assert loads == []
    else:
        assert loads == [{"entity_id": image, "sequence": 42, "cache_only": False}]
    if outcome == "matched":
        assert len(alerts) == 2
        assert alerts[1]["data"] == {
            "tag": alerts[0]["data"]["tag"], "alert_once": True,
            "image": f"/api/image_proxy/{image}",
        }
    else:
        assert len(alerts) == 1
