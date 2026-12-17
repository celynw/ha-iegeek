"""Show the last manually requested frame without waking on image reads."""

from homeassistant.components.image import ImageEntity
from homeassistant.core import callback

from .entity import IeGeekEntity


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.runtime_data.probe_command:
        async_add_entities([ManualSnapshot(hass, entry)])


class ManualSnapshot(IeGeekEntity, ImageEntity):
    _attr_name = "Manual snapshot"
    _attr_content_type = "image/jpeg"

    def __init__(self, hass, entry):
        super().__init__(entry, "manual_snapshot")
        ImageEntity.__init__(self, hass)
        self._attr_image_last_updated = self.coordinator.image_time

    @callback
    def _handle_coordinator_update(self):
        self._attr_image_last_updated = self.coordinator.image_time
        super()._handle_coordinator_update()

    async def async_image(self):
        return self.coordinator.manual_image
