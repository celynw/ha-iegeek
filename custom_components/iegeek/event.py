"""Report observed PIR wakes as discrete Home Assistant events."""

from datetime import UTC, datetime

from homeassistant.components.event import EventEntity
from homeassistant.core import callback

from .const import WAKE_EVENT
from .entity import IeGeekEntity


async def async_setup_entry(hass, entry, async_add_entities):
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
