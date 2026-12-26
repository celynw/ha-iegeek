"""Local history of PIR reports, including wakes with no saved video."""

from datetime import timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.dt import utc_from_timestamp

from .coordinator import BACKEND_ERRORS
from .entity import IeGeekEntity


async def async_setup_entry(hass, entry, async_add_entities):
    if "vendor_live" in entry.data:
        async_add_entities([VendorHistory(entry)])
        return
    async_add_entities([WakeHistory(entry, "pir_history")])
    if entry.runtime_data.sd_card is not None:
        async_add_entities([SDHistory(entry, "sd_history")])


class VendorHistory(CalendarEntity):
    """Reports received during this entry session, including repeated reports."""

    _attr_name = "ieGeek motion history (vendor)"
    _attr_should_poll = False

    def __init__(self, entry):
        self.cloud = entry.runtime_data.cloud
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.unique_id}:vendor_history"

    @property
    def event(self):
        return None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.cloud.events.add(self._report)
        self.async_on_remove(lambda: self.cloud.events.discard(self._report))

    @callback
    def _report(self, kind):
        self.async_update_event_listeners()

    async def async_get_events(self, hass, start_date, end_date):
        return [
            CalendarEvent(
                start=received, end=received + timedelta(seconds=1),
                summary="PIR report" if kind == "pir" else "Motion report",
                description="Received via ieGeek. Recording availability is unknown.",
                uid=f"vendor-{received.isoformat()}-{sequence}",
            )
            for received, kind, sequence in self.cloud.motion_history
            if start_date <= received < end_date
        ]


class WakeHistory(IeGeekEntity, CalendarEntity):
    _attr_translation_key = "pir_history"

    @property
    def event(self):
        # Historical markers have no scheduled upcoming event.
        return None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._media = self.coordinator.data.media
        self.async_on_remove(self.coordinator.async_add_wake_listener(self._wake))
        self.async_on_remove(self.coordinator.async_add_live_listener(self._wake))

    @callback
    def _wake(self, report):
        self.async_update_event_listeners()

    @callback
    def _handle_coordinator_update(self):
        super()._handle_coordinator_update()
        if self._media != self.coordinator.data.media:
            self._media = self.coordinator.data.media
            self.async_update_event_listeners()

    async def async_get_events(self, hass, start_date, end_date):
        try:
            events = await hass.async_add_executor_job(
                self._history, start_date.timestamp(), end_date.timestamp(),
            )
        except BACKEND_ERRORS as exc:
            raise HomeAssistantError("Could not read local PIR history") from exc

        for timestamp in self.coordinator.live_history:
            observed = utc_from_timestamp(timestamp)
            if start_date <= observed < end_date:
                events.append(CalendarEvent(
                    start=observed, end=observed + timedelta(seconds=1),
                    summary="Motion during live view",
                    description="Sampled during live view. Check SD recordings for video.",
                    uid=f"live-pir-{timestamp}",
                ))
        return sorted(events, key=lambda event: event.start)

    def _history(self, start, end):
        backend = self.coordinator.backend
        events = []
        for report in backend.wake_history(start, end):
            media = backend.media_for(report)
            if media and media.clip:
                detail = f"Open Media → ieGeek recordings → Event {report.sequence}."
            elif media and media.snapshot:
                detail = "Snapshot only. No NAS clip available."
            else:
                detail = "No saved NAS media available."
            observed = utc_from_timestamp(report.observed_at)
            events.append(CalendarEvent(
                start=observed, end=observed + timedelta(seconds=1),
                summary=f"PIR wake #{report.sequence}", description=detail,
                uid=f"pir-{report.sequence}-{report.observed_at}",
            ))
        return events


class SDHistory(IeGeekEntity, CalendarEntity):
    """Show only indexed recordings without starting a camera session."""

    _attr_translation_key = "sd_history"

    @property
    def event(self):
        return None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        listeners = self.coordinator.timeline.listeners
        listeners.add(self.async_update_event_listeners)
        self.async_on_remove(lambda: listeners.discard(self.async_update_event_listeners))

    async def async_get_events(self, hass, start_date, end_date):
        events = []
        for clip, start in self.coordinator.timeline.entries():
            if start is None or start >= end_date:
                continue
            try:
                end = start + timedelta(seconds=clip.seconds)
            except OverflowError:
                continue
            if end <= start_date:
                continue
            events.append(CalendarEvent(
                start=start, end=end, summary=f"SD recording · {clip.seconds}s",
                description=(f"Estimated time. Camera time {clip.start:%Y-%m-%d %H:%M:%S}. "
                             "Open Media → ieGeek recordings → Indexed SD recordings."),
                uid=f"sd-{clip.identifier}",
            ))
        return sorted(events, key=lambda event: event.start)
