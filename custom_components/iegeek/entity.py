"""Shared device identity for the ieGeek entities."""

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import IeGeekCoordinator


def watch_value(entity, listeners, value):
    """Write only when a shared callback changes the exposed value."""
    previous = value()

    def changed():
        nonlocal previous
        current = value()
        if previous != current:
            previous = current
            entity.async_write_ha_state()

    listeners.add(changed)
    entity.async_on_remove(lambda: listeners.discard(changed))


class IeGeekEntity(CoordinatorEntity[IeGeekCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, entry, suffix):
        super().__init__(entry.runtime_data)
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}:{suffix}"
        self._attr_device_info = self.coordinator.device_info


class NasPreference(IeGeekEntity):
    """Control only the same-host worker's next capture."""

    @property
    def available(self):
        return super().available and self.coordinator.data.recording is not None

    async def _save(self, writer, value):
        try:
            await self.hass.async_add_executor_job(writer, self.coordinator.backend.directory, value)
        except (OSError, ValueError) as exc:
            raise HomeAssistantError("Could not save NAS recording preferences") from exc
        await self.coordinator.async_refresh()
