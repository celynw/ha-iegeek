"""Load the real automation blueprint with synthetic camera states."""

import asyncio
from pathlib import Path
import shutil

from homeassistant.components.persistent_notification import _async_get_or_create_notifications
from homeassistant.setup import async_setup_component


async def load_notifications(hass, wake, clip, **inputs):
    path = "blueprints/automation/iegeek/pir.yaml"
    target = Path(hass.config.path(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(Path(__file__).resolve().parents[1] / path, target)
    assert await async_setup_component(hass, "persistent_notification", {})
    assert await async_setup_component(hass, "automation", {"automation": [{
        "alias": "Example PIR", "use_blueprint": {"path": "iegeek/pir.yaml",
        "input": {"wake": wake, "clip": clip, "seconds": 1, **inputs}},
    }]})
    await hass.async_block_till_done()
    return _async_get_or_create_notifications(hass)


async def test_wake_notification(hass):
    wake, clip = "event.example", "sensor.clip"
    hass.states.async_set(wake, "unknown")
    alerts = []
    hass.bus.async_listen("test_pir_alert", lambda event: alerts.append(event.data))
    notes = await load_notifications(hass, wake, clip, extra_actions=[{
        "event": "test_pir_alert",
        "event_data": {"ready": "{{ clip_ready }}", "message": "{{ alert_message }}",
                       "id": "{{ alert_id }}", "sequence": "{{ report.sequence }}"},
    }])
    baseline = set(notes)

    async def fire(second, sequence):
        hass.states.async_set(wake, f"2026-12-15T13:00:{second:02}+00:00", {
            "event_type": "pir_wake", "sequence": sequence,
            "observed_at": f"2026-12-15T13:00:0{sequence}+00:00",
        })
        await hass.async_block_till_done()

    hass.loop.call_later(0.05, hass.states.async_set, clip, "2026-12-15T13:00:01+00:00", {"sequence": 1})
    await fire(3, 1)
    key, = set(notes) - baseline
    assert "Event 1" in notes[key]["message"]
    original = notes[key]
    await fire(4, 1)
    assert notes[key] is original
    # Same sequence and displayed second, different underlying wake.
    hass.states.async_set(clip, "2026-12-15T13:00:02+00:00", {
        "sequence": 2, "observed_at": "2026-12-15T13:00:02.500000+00:00",
    })
    await fire(5, 2)
    await hass.async_block_till_done()
    missing, = set(notes) - baseline - {key}
    assert "No matching" in notes[missing]["message"]
    assert [alert["ready"] for alert in alerts] == [True, False]
    assert [alert["sequence"] for alert in alerts] == [1, 2]
    for alert in alerts:
        assert notes[alert["id"]]["message"] == alert["message"]


async def test_schedule_filter_and_phone_only(hass):
    wake, clip = "event.example", "sensor.clip"
    schedule = "schedule.camera_alerts"
    hass.states.async_set(wake, "unknown")
    hass.states.async_set(schedule, "off")
    alerts = []
    hass.bus.async_listen("test_pir_alert", lambda event: alerts.append(event.data))
    notes = await load_notifications(
        hass, wake, clip, seconds=0, panel=False,
        alert_conditions=[{"condition": "state", "entity_id": schedule, "state": "on"}],
        extra_actions=[{"event": "test_pir_alert", "event_data": {"id": "{{ report.sequence }}"}}],
    )
    baseline = set(notes)
    for sequence in (1, 2):
        timestamp = f"2026-12-16T09:00:0{sequence}+00:00"
        hass.states.async_set(wake, timestamp, {
            "event_type": "pir_wake", "sequence": sequence, "observed_at": timestamp,
        })
        await hass.async_block_till_done()
        hass.states.async_set(schedule, "on")
    assert alerts == [{"id": 2}]
    assert set(notes) == baseline


async def test_live_pir_skips_nas_wait(hass):
    wake = "event.live_motion"
    hass.states.async_set(wake, "unknown")
    alerts = []
    hass.bus.async_listen("test_live_alert", lambda event: alerts.append(event.data))
    notes = await load_notifications(hass, wake, "sensor.clip", seconds=90, extra_actions=[{
        "event": "test_live_alert",
        "event_data": {"ready": "{{ clip_ready }}", "live": "{{ live_motion }}"},
    }])
    baseline = set(notes)
    for second in (5, 6):
        hass.states.async_set(wake, f"2026-12-16T09:11:0{second}+00:00", {
            "event_type": "live_pir", "registered_at": "2026-12-16T09:10:44+00:00",
        })
        await hass.async_block_till_done()
    assert alerts == [{"ready": False, "live": True}]
    key, = set(notes) - baseline
    assert "SD timeline" in notes[key]["message"]


async def verify_live_notification(hass, live, clip):
    """Stage a local panel notification for the opt-in physical test."""
    notes = await load_notifications(hass, live, clip, seconds=90)
    baseline = set(notes)
    print("LIVE_PIR_READY", flush=True)
    async with asyncio.timeout(85):
        while not any("SD timeline" in notes[key]["message"] for key in set(notes) - baseline):
            await asyncio.sleep(0.5)
    assert hass.states.get(live).attributes["event_type"] == "live_pir"
    print("LIVE_PIR_ALERT", flush=True)
    await asyncio.sleep(10)


async def test_vendor_alerts(hass, freezer):
    path = "blueprints/automation/iegeek/vendor_motion.yaml"
    target = Path(hass.config.path(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(Path(__file__).resolve().parents[1] / path, target)
    entity = "event.vendor_motion"
    limited = []
    hass.bus.async_listen("limited_alert", lambda event: limited.append(event.data))
    hass.states.async_set(entity, "unknown")
    alerts = []
    hass.bus.async_listen("test_vendor_alert", lambda event: alerts.append(event.data))
    assert await async_setup_component(hass, "automation", {"automation": [{
        "alias": "Vendor alert", "use_blueprint": {"path": "iegeek/vendor_motion.yaml",
        "input": {"motion": entity, "conditions": [
            {"condition": "state", "entity_id": "schedule.alerts", "state": "on"},
        ], "delivery": [{
            "event": "test_vendor_alert",
            "event_data": {"message": "{{ alert_message }}", "title": "{{ alert_title }}"},
        }]}},
    }, {
        "alias": "Limited alert", "use_blueprint": {"path": "iegeek/vendor_motion.yaml",
        "input": {"motion": entity, "cooldown_seconds": 60, "conditions": [
            {"condition": "state", "entity_id": "schedule.alerts", "state": "on"},
        ], "delivery": [{"event": "limited_alert"}]}},
    }]})
    await hass.async_block_till_done()

    async def report(second, kind):
        hass.states.async_set(entity, f"2026-12-15T13:00:{second:02}+00:00",
                              {"event_type": kind, "friendly_name": "Garden"})
        await hass.async_block_till_done()

    hass.states.async_set("schedule.alerts", "on")
    await report(1, "pir")
    freezer.tick(59)
    await report(2, "motion")
    assert len(limited) == 1
    freezer.tick(1)
    await report(3, "live_pir")
    hass.states.async_set("schedule.alerts", "off")
    await report(4, "pir")
    hass.states.async_set("schedule.alerts", "on")
    hass.states.async_set(entity, "unavailable")
    await report(5, "pir")
    assert [item["message"].split()[0] for item in alerts] == ["PIR", "Motion"]
    assert all(item["title"] == "Garden" for item in alerts)
    assert len(limited) == 1
    await report(6, "motion")
    assert len(limited) == 2


async def test_motion_picture_followup(hass):
    from homeassistant.core import SupportsResponse
    from homeassistant.helpers import device_registry, entity_registry
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    path = "blueprints/automation/iegeek/vendor_motion.yaml"
    target = Path(hass.config.path(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(Path(__file__).resolve().parents[1] / path, target)
    entry = MockConfigEntry(domain="iegeek")
    entry.add_to_hass(hass)
    device = device_registry.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("iegeek", "fixture")})
    registry = entity_registry.async_get(hass)
    event, image = [registry.async_get_or_create(
        domain, "iegeek", domain, device_id=device.id, config_entry=entry,
    ).entity_id for domain in ("event", "image")]
    hass.states.async_set(event, "unknown")
    hass.states.async_set(image, "unknown")
    calls = []

    async def load(call):
        seq = call.data["sequence"]
        calls.append(seq)
        assert not call.data["cache_only"]
        return {image: {"loaded": seq == 1, "sequence": seq, "recording_start": "start"}}

    hass.services.async_register("iegeek", "load_motion_image", load, supports_response=SupportsResponse.ONLY)
    hass.bus.async_listen("initial_alert", lambda _: calls.append("text"))
    hass.bus.async_listen("picture_alert", lambda e: calls.append(e.data["entity"]))
    assert await async_setup_component(hass, "automation", {"automation": [{
        "alias": "Motion with picture", "use_blueprint": {"path": "iegeek/vendor_motion.yaml",
        "input": {"motion": event, "delivery": [{"event": "initial_alert"}],
                  "recording_image": image, "recording_delay": 1, "picture_delivery": [
                      {"event": "picture_alert", "event_data": {"entity": "{{ alert_image }}"}}]}},
    }]})
    await hass.async_block_till_done()
    hass.states.async_set(image, "ready", {"recording_start": "start"})
    for seq in (1, 2):
        hass.states.async_set(event, dt_util.utcnow().isoformat(), {"event_type": "pir", "sequence": seq})
        await hass.async_block_till_done()

    assert calls == ["text", 1, image, "text", 2]
