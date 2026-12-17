"""NAS recording and local camera startup preferences."""

from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import HomeAssistantError

from .backend import BackendProtocolError, BackendUnavailable
from .backend.recording import save_seconds
from .backend.startup import OPTIONS

from .entity import IeGeekEntity, NasPreference

MODES = {"snapshot_only": 0, "ten_seconds": 10, "twenty_seconds": 20}


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.runtime_data.probe_command:
        async_add_entities([NasRecording(entry, "nas_recording")])
        if prefs := entry.runtime_data.data.status.startup_preferences:
            async_add_entities([StartupPreference(entry, key) for key in prefs])


class StartupPreference(IeGeekEntity, SelectEntity):
    """Report router intent even while the camera sleeps."""

    def __init__(self, entry, key):
        super().__init__(entry, key)
        self._attr_translation_key = key
        self._attr_options = list(OPTIONS[key])
        self._attr_entity_registry_enabled_default = key in {"pir_sensitivity", "sd_duration"}

    @property
    def available(self):
        return super().available and self.translation_key in (self.coordinator.data.status.startup_preferences or {})

    @property
    def current_option(self):
        prefs = self.coordinator.data.status.startup_preferences
        return prefs.get(self.translation_key) if prefs else None

    async def async_select_option(self, option):
        try:
            await self.hass.async_add_executor_job(
                self.coordinator.backend.save_startup_preference, self.translation_key, option
            )
        except (BackendProtocolError, BackendUnavailable, ValueError) as exc:
            raise HomeAssistantError("Could not save camera startup preference") from exc
        await self.coordinator.async_refresh()


class NasRecording(NasPreference, SelectEntity):
    _attr_translation_key = "nas_recording"
    _attr_options = list(MODES)
    _attr_icon = "mdi:video-outline"

    @property
    def current_option(self):
        prefs = self.coordinator.data.recording
        if prefs is None:
            return None
        return next(name for name, seconds in MODES.items() if seconds == prefs.seconds)

    async def async_select_option(self, option):
        await self._save(save_seconds, MODES[option])
