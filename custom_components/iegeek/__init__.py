"""Home Assistant integration for the local ieGeek backend."""

from pathlib import Path

import voluptuous as vol
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import DeviceInfo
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
def standalone_platforms(entry):
    platforms = [Platform.CAMERA, Platform.SENSOR, Platform.BUTTON, Platform.IMAGE]
    if entry.runtime_data.cloud:
        if entry.runtime_data.cloud.push:
            platforms.extend((Platform.EVENT, Platform.CALENDAR))
        if entry.runtime_data.cloud.controls:
            platforms.append(Platform.SELECT)
            if entry.runtime_data.cloud.sound_light:
                platforms.append(Platform.NUMBER)
    return platforms


type IeGeekEntry = ConfigEntry[IeGeekCoordinator]


async def async_setup(hass, config):
    from .talk import register
    register(hass)
    await hass.http.async_register_static_paths([
        StaticPathConfig("/iegeek/talk.js", str(Path(__file__).with_name("talk.js")), False),
        StaticPathConfig("/iegeek/human-area.js", str(Path(__file__).with_name("human-area.js")), False)
    ])
    async_register_platform_entity_service(
        hass, DOMAIN, "load_sd_image", entity_domain="image", func="async_load_sd_image",
        schema={
            vol.Required("media_content_id"): cv.string,
            vol.Optional("offset_seconds", default=0): vol.All(vol.Coerce(float), vol.Range(min=0, max=120)),
            vol.Optional("contact_sheet", default=False): cv.boolean,
            vol.Optional("cache_only", default=True): cv.boolean,
        },
    )
    async_register_platform_entity_service(
        hass, DOMAIN, "load_motion_image", entity_domain="image", func="async_load_motion_image",
        schema={
            vol.Required("sequence"): vol.All(vol.Coerce(int), vol.Range(min=1)),
            vol.Optional("cache_only", default=True): cv.boolean,
        },
        supports_response=SupportsResponse.ONLY,
    )
    for name, schema in (
        ("set_human_area", {vol.Required("points"): vol.All([int], vol.Length(min=16, max=16))}),
        ("clear_human_area", {}),
    ):
        async_register_platform_entity_service(
            hass, DOMAIN, name, entity_domain="camera", func=f"async_{name}", schema=schema,
        )
    async_register_platform_entity_service(
        hass, DOMAIN, "check_sd_year", entity_domain="camera", func="async_check_sd_year",
        schema={vol.Required("year"): vol.All(vol.Coerce(int), vol.Range(min=1, max=9999))},
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_platform_entity_service(
        hass, DOMAIN, "list_sd_recordings", entity_domain="camera", func="async_list_sd_recordings",
        schema={
            vol.Required("day"): cv.date,
            vol.Optional("include_motion", default=False): cv.boolean,
            vol.Optional("cache_only", default=False): cv.boolean,
            vol.Optional("offset", default=0): cv.positive_int,
            vol.Optional("limit", default=50): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
        },
        supports_response=SupportsResponse.ONLY,
    )
    hass.http.register_view(SavedClipView(hass))
    hass.http.register_view(SdClipView(hass))
    return True


async def async_setup_entry(hass, entry: IeGeekEntry):
    if "vendor_live" in entry.data:
        from .card import DirectCard
        from .direct import load_runtime
        from .paired import resolve
        from .relay import Relay

        runtime = await hass.async_add_executor_job(load_runtime)
        entry.runtime_data = Relay(entry.data["vendor_live"], runtime, resolve)
        from .cloud import Cloud

        runtime = entry.runtime_data
        if entry.options.get("talk"):
            from .runtime.talk import Talk
            runtime.talk = Talk()
        runtime.live_audio = entry.options.get("live_audio", False)
        runtime.device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
            manufacturer="ieGeek", name=entry.title,
        )
        runtime.sd_card = DirectCard(runtime)
        runtime.cloud = Cloud(hass, entry) if "vendor_session" in entry.data else None
        if runtime.cloud and runtime.cloud.push:
            await runtime.cloud.load_history()
        await hass.config_entries.async_forward_entry_setups(entry, standalone_platforms(entry))
        if runtime.cloud:
            entry.async_create_background_task(hass, runtime.cloud.start(), "ieGeek owner session")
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
        runtime = entry.runtime_data
        if not await hass.config_entries.async_unload_platforms(entry, standalone_platforms(entry)):
            return False
        await runtime.sd_card.close()
        if runtime.cloud:
            await runtime.cloud.close()
        return True
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_stop_polling()
    if entry.runtime_data.sd_card is not None:
        await entry.runtime_data.sd_card.close()
    return True


async def async_remove_entry(hass, entry: IeGeekEntry):
    from .camera import area_store

    if "vendor_live" in entry.data:
        from .cloud import motion_store

        await motion_store(hass, entry.entry_id).async_remove()
    await area_store(hass, entry.entry_id).async_remove()
    await SDTimeline(hass, entry.entry_id).remove()
    await live_history_store(hass, entry.entry_id).async_remove()
