"""NAS recording and local camera startup preferences."""

from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import HomeAssistantError

from .backend import BackendProtocolError, BackendUnavailable
from .backend.recording import save_seconds
from .backend.startup import OPTIONS

from .cloud import REQUESTS
from .entity import IeGeekEntity, NasPreference, watch_value

MODES = {"snapshot_only": 0, "ten_seconds": 10, "twenty_seconds": 20}


async def async_setup_entry(hass, entry, async_add_entities):
    if "vendor_live" in entry.data:
        async_add_entities([
            CloudSetting(entry, name) for name in REQUESTS
            if entry.runtime_data.cloud.setting_choices(name)
        ])
        return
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


class CloudSetting(SelectEntity):
    _attr_should_poll = False

    def __init__(self, entry, name):
        self.cloud = entry.runtime_data.cloud
        self.setting = name
        self.code = REQUESTS[name][0]
        self.choices = self.cloud.setting_choices(name)
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.unique_id}:vendor_request_{self.code}"
        self._attr_name = f"ieGeek Request {name} (vendor)"
        self._attr_options = list(self.choices)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        watch_value(self, self.cloud.listeners, lambda: self.current_option)

    @property
    def current_option(self):
        return next((key for key, val in self.choices.items()
                     if self.cloud.values.get(self.code) == val), None)

    async def async_select_option(self, option):
        await self.cloud.request(self.setting, option)
