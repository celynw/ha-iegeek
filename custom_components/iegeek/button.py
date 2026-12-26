"""On-demand camera actions."""

import asyncio
from datetime import UTC, datetime

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError

from .backend import BackendProtocolError, BackendUnavailable
from .backend.firmware import check_offer
from .backend.live import capture_jpeg
from .backend.sd import wake_camera_time
from .backend.startup import deliver
from .backend.night_vision import MODES, request_mode

from .entity import IeGeekEntity


async def async_setup_entry(hass, entry, async_add_entities):
    if "vendor_live" in entry.data:
        buttons = [RefreshSnapshot(entry)]
        if entry.runtime_data.cloud:
            buttons.append(RefreshCloud(entry))
            if entry.runtime_data.cloud.controls:
                buttons.extend(VendorNightVision(entry, mode) for mode in MODES)
                if entry.runtime_data.cloud.red_blue_alarm:
                    buttons.extend(VendorAlarmLights(entry, enabled) for enabled in (False, True))
        async_add_entities(buttons)
        return
    if command := entry.runtime_data.probe_command:
        if entry.runtime_data.data.status.startup_preferences is not None:
            async_add_entities([DeliverPreferences(entry, "deliver_preferences")])
        async_add_entities([TakeSnapshot(entry, "take_snapshot")])
        async_add_entities([FirmwareCheck(entry, "check_firmware")])
        async_add_entities([CheckSD(entry, "check_sd"), RefreshSD(entry, "refresh_sd"),
                            *(NightVision(entry, command, mode) for mode in MODES)])


class DeliverPreferences(IeGeekEntity, ButtonEntity):
    _attr_translation_key = "deliver_preferences"
    _attr_icon = "mdi:sync"

    @property
    def available(self):
        status = self.coordinator.data.status
        return (super().available and status.mode == "dormancy"
                and bool(status.startup_preferences) and None not in status.startup_preferences.values())

    async def async_press(self):
        coordinator = self.coordinator
        try:
            await self.hass.async_add_executor_job(
                deliver, coordinator.backend.directory, coordinator.data.status.startup_preferences
            )
        except (OSError, ValueError) as exc:
            raise HomeAssistantError(
                "Camera did not confirm the saved requests. Retry after it returns to standby."
            ) from exc
        finally:
            await coordinator.async_refresh()


class NightVision(IeGeekEntity, ButtonEntity):
    _attr_icon = "mdi:weather-night"
    _attr_should_poll = False

    def __init__(self, entry, command, mode):
        super().__init__(entry, mode)
        self._attr_translation_key = mode
        self._command = command
        self._mode = mode

    async def async_press(self):
        try:
            await request_mode(self.coordinator.backend.directory, self._command, self._mode)
            await self.coordinator.async_refresh()
        except (OSError, EOFError, ValueError) as exc:
            raise HomeAssistantError(
                "Could not confirm the night vision request. Check camera availability "
                "and close any live view or playback before retrying."
            ) from exc


class CheckSD(IeGeekEntity, ButtonEntity):
    _attr_translation_key = "check_sd"
    _attr_icon = "mdi:micro-sd"

    async def async_press(self):
        coordinator = self.coordinator
        attrs = {}
        result = "failed"
        try:
            report = await self.hass.async_add_executor_job(coordinator.backend.latest_wake)
            if report is None:
                result = "no_wake"
                return
            attrs.update(sequence=report.sequence,
                         observed_at=datetime.fromtimestamp(report.observed_at, UTC).isoformat())
            if wake_camera_time(report) is None:
                result = "no_clock"
                return
            clip = await coordinator.sd_card.match_wake(report, fresh=True)
            if clip is None:
                result = "unmatched"
            else:
                result = "matched"
                attrs.update(camera_start=clip.start.isoformat(), playback_seconds=clip.seconds)
        except (BackendProtocolError, BackendUnavailable) as exc:
            raise HomeAssistantError("Could not check the latest PIR recording") from exc
        finally:
            attrs["checked_at"] = datetime.now(UTC).isoformat()
            coordinator.sd_check = (result, attrs)
            coordinator.async_update_listeners()


class FirmwareCheck(IeGeekEntity, ButtonEntity):
    """Contact the vendor only on explicit request."""

    _attr_translation_key = "check_firmware"
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:cloud-search-outline"

    async def async_press(self):
        coordinator = self.coordinator
        if coordinator.checking_firmware:
            raise HomeAssistantError("A firmware check is already running")
        installed = coordinator.data.status.firmware_version
        if not installed:
            raise HomeAssistantError("Wait for a local firmware reading before checking")
        coordinator.checking_firmware = True
        result = "failed"
        try:
            offered = await self.hass.async_add_executor_job(
                check_offer, coordinator.probe_command, installed
            )
            result = "offered" if offered else "not_offered"
        except RuntimeError as exc:
            raise HomeAssistantError(
                "Vendor firmware check failed. Check the saved owner login, "
                "full installed build and host network access."
            ) from exc
        finally:
            coordinator.checking_firmware = False
            coordinator.firmware_check = (result, {
                "installed_build": installed, "checked_at": datetime.now(UTC).isoformat(),
            })
            coordinator.async_update_listeners()


class RefreshSD(IeGeekEntity, ButtonEntity):
    _attr_translation_key = "refresh_sd"
    _attr_icon = "mdi:calendar-refresh"

    async def async_press(self):
        clock = self.coordinator.data.status.camera_clock
        if not clock or not clock.within_sd_matching_range:
            raise HomeAssistantError("Camera clock unavailable. Select a day in the SD browser.")
        day = datetime.fromtimestamp(datetime.now(UTC).timestamp() + clock.offset_seconds, UTC).date()
        try:
            await self.coordinator.async_sd_day(day)
        except (BackendProtocolError, BackendUnavailable) as exc:
            raise HomeAssistantError("Could not refresh the SD recording day") from exc


class TakeSnapshot(IeGeekEntity, ButtonEntity):
    _attr_translation_key = "take_snapshot"
    _attr_icon = "mdi:camera"

    async def async_press(self):
        coordinator = self.coordinator
        if coordinator.snapshot_task is not None:
            raise HomeAssistantError("A snapshot is already in progress")
        coordinator.snapshot_task = asyncio.create_task(capture_jpeg(coordinator.probe_command))
        try:
            coordinator.manual_image = await coordinator.snapshot_task
            coordinator.image_time = datetime.now(UTC)
            coordinator.async_update_listeners()
        except OSError as exc:
            raise HomeAssistantError(
                "Could not take a snapshot. Check that the camera is available and close live view."
            ) from exc
        finally:
            coordinator.snapshot_task = None


class RefreshSnapshot(ButtonEntity):
    """Explicitly request one still, sharing the live camera channel."""

    _attr_name = "ieGeek Refresh snapshot"
    _attr_icon = "mdi:camera"

    def __init__(self, entry):
        self._relay = entry.runtime_data
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.unique_id}:refresh_snapshot"

    async def async_press(self):
        try:
            await self._relay.refresh_snapshot()
        except (ConnectionError, TimeoutError, ValueError) as exc:
            raise HomeAssistantError(str(exc) or "No new camera frame received") from exc


class VendorAlarmLights(ButtonEntity):
    """The vendor may omit property 330, so expose no switch state."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:alarm-light"
    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, entry, enabled):
        self._cloud = entry.runtime_data.cloud
        self._enabled = enabled
        self._attr_device_info = entry.runtime_data.device_info
        key = "vendor_alarm_lights_on" if enabled else "vendor_alarm_lights_off"
        self._attr_unique_id = f"{entry.unique_id}:{key}"
        self._attr_translation_key = key

    async def async_press(self):
        await self._cloud.request_red_blue_alarm(self._enabled)


class VendorNightVision(ButtonEntity):
    """Send one vendor request. Never infer the current mode from button state."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:weather-night"
    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, entry, mode):
        self._cloud = entry.runtime_data.cloud
        self._mode = mode
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.unique_id}:vendor_night_{mode}"
        self._attr_translation_key = f"vendor_{mode}"

    async def async_press(self):
        await self._cloud.request_night_vision(self._mode)


class RefreshCloud(ButtonEntity):
    _attr_name = "ieGeek Refresh vendor status"

    def __init__(self, entry):
        self.cloud = entry.runtime_data.cloud
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.unique_id}:refresh_vendor"

    async def async_press(self):
        await self.cloud.refresh()
