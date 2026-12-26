"""Opt-in vendor alarm volume for standalone cameras."""

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory, PERCENTAGE

from .entity import watch_value


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.runtime_data.cloud.sound_light:
        async_add_entities([AlarmVolume(entry)])


class AlarmVolume(NumberEntity):
    """Show only the vendor's reported speaker volume."""

    _attr_should_poll = False
    _attr_name = "ieGeek Request alarm volume (vendor)"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:volume-high"

    def __init__(self, entry):
        self.cloud = entry.runtime_data.cloud
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.unique_id}:vendor_request_152"

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        watch_value(self, self.cloud.listeners, lambda: self.native_value)

    @property
    def native_value(self):
        value = self.cloud.values.get("152")
        return value if value is not None and 0 <= value <= 100 else None

    async def async_set_native_value(self, value):
        await self.cloud.request_alarm_volume(value)
