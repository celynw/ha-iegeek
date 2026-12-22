"""Home Assistant integration for the local ieGeek backend."""

from pathlib import Path

import voluptuous as vol
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.service import async_register_platform_entity_service

from .backend import LocalBackend
from .backend.live import local_probe_command
from .backend.sd import SdCard

from .const import CONF_PRIVATE_DIRECTORY, DOMAIN, UPDATE_INTERVAL
from .coordinator import IeGeekCoordinator, live_history_store
from .media_source import SavedClipView, SdClipView
from .timeline import SDTimeline

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = (Platform.BUTTON, Platform.CALENDAR, Platform.CAMERA, Platform.EVENT, Platform.IMAGE, Platform.SELECT, Platform.SENSOR, Platform.SWITCH)
type IeGeekEntry = ConfigEntry[IeGeekCoordinator]


async def async_setup(hass, config):
    await hass.http.async_register_static_paths([
        StaticPathConfig("/iegeek/human-area.js", str(Path(__file__).with_name("human-area.js")), False)
    ])
    for name, schema in (
        ("set_human_area", {vol.Required("points"): vol.All([int], vol.Length(min=16, max=16))}),
        ("clear_human_area", {}),
    ):
        async_register_platform_entity_service(
            hass, DOMAIN, name, entity_domain="camera", func=f"async_{name}", schema=schema,
        )
    hass.http.register_view(SavedClipView(hass))
    hass.http.register_view(SdClipView(hass))
    return True


async def async_setup_entry(hass, entry: IeGeekEntry):
    if "vendor_live" in entry.data:
        from .direct import load_runtime
        from .paired import resolve
        from .relay import Relay

        runtime = await hass.async_add_executor_job(load_runtime)
        entry.runtime_data = Relay(entry.data["vendor_live"], runtime, resolve)
        await hass.config_entries.async_forward_entry_setups(entry, [Platform.CAMERA, Platform.SENSOR])
        return True
    backend = LocalBackend(entry.data[CONF_PRIVATE_DIRECTORY])
    coordinator = IeGeekCoordinator(hass, entry, backend)
    if command := await hass.async_add_executor_job(local_probe_command, backend.directory):
        coordinator.sd_card = SdCard(command)
        coordinator.probe_command = command
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(async_track_time_interval(hass, coordinator.async_poll, UPDATE_INTERVAL))
    return True


async def async_unload_entry(hass, entry: IeGeekEntry):
    if "vendor_live" in entry.data:
        return await hass.config_entries.async_unload_platforms(entry, [Platform.CAMERA, Platform.SENSOR])
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_stop_polling()
    if entry.runtime_data.sd_card is not None:
        await entry.runtime_data.sd_card.close()
    return True


async def async_remove_entry(hass, entry: IeGeekEntry):
    from .camera import area_store

    await area_store(hass, entry.entry_id).async_remove()
    await SDTimeline(hass, entry.entry_id).remove()
    await live_history_store(hass, entry.entry_id).async_remove()
