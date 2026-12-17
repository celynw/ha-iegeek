"""Control capture and audio retention for new NAS events."""

from homeassistant.components.switch import SwitchEntity

from .backend.recording import save_audio, save_capture

from .entity import NasPreference


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.runtime_data.probe_command:
        async_add_entities([NasAudio(entry, "nas_audio"), NasCapture(entry, "nas_capture")])


class NasCapture(NasPreference, SwitchEntity):
    _attr_translation_key = "nas_capture"
    _attr_icon = "mdi:camera"

    @property
    def is_on(self):
        prefs = self.coordinator.data.recording
        return prefs.enabled if prefs else None

    async def async_turn_on(self, **kwargs):
        await self._save(save_capture, True)

    async def async_turn_off(self, **kwargs):
        await self._save(save_capture, False)


class NasAudio(NasPreference, SwitchEntity):
    _attr_translation_key = "nas_audio"
    _attr_icon = "mdi:volume-high"

    @property
    def is_on(self):
        prefs = self.coordinator.data.recording
        return prefs.audio if prefs else None

    async def async_turn_on(self, **kwargs):
        await self._save(save_audio, True)

    async def async_turn_off(self, **kwargs):
        await self._save(save_audio, False)
