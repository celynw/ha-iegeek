"""Report observed PIR wakes as discrete Home Assistant events."""

from datetime import UTC, datetime

from homeassistant.components.event import EventEntity
from homeassistant.core import callback

from .const import WAKE_EVENT
from .entity import IeGeekEntity


async def async_setup_entry(hass, entry, async_add_entities):
    if "vendor_live" in entry.data:
        async_add_entities([CloudMotion(entry)])
        return
    async_add_entities([WakeEvent(entry, "wake")])
    if entry.runtime_data.probe_command:
        async_add_entities([LiveMotion(entry, "live_motion")])


class WakeEvent(IeGeekEntity, EventEntity):
    _attr_name = "Wake report"
    _attr_event_types = [WAKE_EVENT]

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_wake_listener(self._handle_report))

    @callback
    def _handle_report(self, report):
        self._trigger_event(WAKE_EVENT, {
            "sequence": report.sequence,
            "observed_at": datetime.fromtimestamp(report.observed_at, UTC).isoformat(),
            "source": report.source,
        })
        self.async_write_ha_state()


class LiveMotion(IeGeekEntity, EventEntity):
    """A change during live view does not imply a new wake or NAS recording."""

    _attr_name = "Live view motion"
    _attr_event_types = ["live_pir"]

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_live_listener(self._handle_motion))

    @callback
    def _handle_motion(self, registration):
        self._trigger_event("live_pir", {
            "registered_at": datetime.fromtimestamp(registration, UTC).isoformat(),
        })
        self.async_write_ha_state()


class CloudMotion(EventEntity):
    _attr_name = "ieGeek Motion (vendor)"
    _attr_event_types = ["pir", "motion"]

    def __init__(self, entry):
        self.cloud = entry.runtime_data.cloud
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.unique_id}:vendor_motion"

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.cloud.events.add(self.report)
        self.async_on_remove(lambda: self.cloud.events.discard(self.report))

    @callback
    def report(self, kind):
        received, _, sequence = self.cloud.motion_history[-1]
        self._trigger_event(kind, {"sequence": sequence, "received_at": received.isoformat()})
        self.async_write_ha_state()
