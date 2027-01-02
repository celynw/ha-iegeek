"""Camera diagnostics from the local router."""

import re

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, PERCENTAGE, UnitOfElectricPotential
from homeassistant.util.dt import utc_from_timestamp

from .backend.night_vision import MODES

from .entity import IeGeekEntity, watch_value


async def async_setup_entry(hass, entry, async_add_entities):
    if "vendor_live" in entry.data:
        if entry.runtime_data.cloud:
            async_add_entities([CloudReading(entry, *args) for args in (
                ("154", "Battery", SensorDeviceClass.BATTERY, PERCENTAGE),
                ("156", "Charge status", None, None),
                ("1007", "Wi-Fi strength", None, PERCENTAGE),
                ("114", "SD card", None, None),
                ("sd_free", "SD card free", None, PERCENTAGE),
                ("106", "Motion detection", None, None),
                ("150", "PIR detection", None, None),
                ("151", "PIR sensitivity", None, None),
                ("207", "Microphone", None, None),
                ("208", "Speaker", None, None),
                ("211", "Recording audio", None, None),
                ("140", "SD recording", None, None),
                ("105", "SD recording length", None, "s"),
                ("status", "Vendor status", None, None),
                ("observed", "Last vendor refresh", SensorDeviceClass.TIMESTAMP, None),
            )])
            if entry.runtime_data.cloud.push:
                async_add_entities([CloudReading(entry, "connected", "Motion connection", None, None)])
        async_add_entities([
            StreamDiagnostic(entry, "state", "Video connection"),
            StreamDiagnostic(entry, "reconnects", "Video retries"),
            StreamDiagnostic(entry, "first_frame_seconds", "First video frame", "s"),
        ])
        return
    if entry.runtime_data.sd_card is not None:
        async_add_entities([LastSDCheck(entry, "last_sd_check")])
        async_add_entities([LastFirmwareCheck(entry, "last_firmware_check")])
    async_add_entities([
        CameraMode(entry, "mode"), WakeReason(entry, "wake_reason"),
        BatteryPercentage(entry, "battery_percent"), BatteryVoltage(entry, "battery_voltage"),
        BatteryChargeStatus(entry, "battery_charge_status"),
        SDCardStatus(entry, "sd_card_status"), SDCardFree(entry, "sd_card_free"),
        WifiStrength(entry, "wifi_strength"), CameraClockStatus(entry, "camera_clock_status"),
        NightAcknowledgment(entry, "night_ack"),
        LastNasClip(entry, "last_nas_clip"),
    ])


class CameraMode(IeGeekEntity, SensorEntity):
    _attr_name = "Camera mode"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["online", "dormancy", "offline"]

    @property
    def native_value(self):
        return self.coordinator.data.status.mode


class WakeReason(IeGeekEntity, SensorEntity):
    _attr_name = "Last reported wake reason"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        return self.coordinator.data.status.wake_reason

    @property
    def extra_state_attributes(self):
        observed = self.coordinator.data.status.wake_observed_at
        if observed is not None:
            return {"observed_at": utc_from_timestamp(observed).isoformat()}
        return None


class ObservedDiagnostic(IeGeekEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def extra_state_attributes(self):
        reading = self.reading
        if reading is not None:
            return {"observed_at": utc_from_timestamp(reading.observed_at).isoformat()}
        return None


class NightAcknowledgment(ObservedDiagnostic):
    _attr_translation_key = "night_ack"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(MODES)
    _attr_icon = "mdi:weather-night"

    @property
    def reading(self):
        return self.coordinator.data.status.night_ack

    @property
    def native_value(self):
        if self.reading is None:
            return None
        return next(name for name, code in MODES.items() if code == self.reading.value)


class BatteryPercentage(ObservedDiagnostic):
    _attr_name = "Battery"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE

    @property
    def reading(self):
        return self.coordinator.data.status.battery_percent

    @property
    def native_value(self):
        return self.reading.value if self.reading is not None else None


class WifiStrength(ObservedDiagnostic):
    _attr_name = "Wi-Fi signal strength"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:wifi"

    @property
    def reading(self):
        return self.coordinator.data.status.wifi_strength

    @property
    def native_value(self):
        return self.reading.value if self.reading is not None else None


class CameraClockStatus(ObservedDiagnostic):
    _attr_translation_key = "camera_clock_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["in_range", "out_of_range"]

    @property
    def reading(self):
        return self.coordinator.data.status.camera_clock

    @property
    def native_value(self):
        if self.reading is None:
            return None
        return "in_range" if self.reading.within_sd_matching_range else "out_of_range"

    @property
    def extra_state_attributes(self):
        attrs = super().extra_state_attributes
        if attrs is not None:
            attrs["offset_seconds"] = self.reading.offset_seconds
        return attrs


class LastNasClip(IeGeekEntity, SensorEntity):
    _attr_translation_key = "last_nas_clip"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        clip = self.coordinator.data.latest_clip
        return utc_from_timestamp(clip.report.observed_at) if clip is not None else None

    @property
    def extra_state_attributes(self):
        clip = self.coordinator.data.latest_clip
        if clip is None:
            return None
        # Core serializes timestamp sensor states to whole seconds.
        attrs = {
            "sequence": clip.report.sequence,
            "observed_at": utc_from_timestamp(clip.report.observed_at).isoformat(),
        }
        if clip.clip_full_length is not None:
            attrs["full_length"] = clip.clip_full_length
        for name in ("first_frame_saturation", "first_video_delay_seconds",
                     "requested_video_seconds", "camera_video_seconds", "audio_saved", "audio_silent"):
            if (value := getattr(clip, name)) is not None:
                attrs[name] = value
        return attrs


class BatteryVoltage(ObservedDiagnostic):
    _attr_name = "Battery voltage"
    _attr_device_class = SensorDeviceClass.VOLTAGE
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_suggested_display_precision = 3

    @property
    def reading(self):
        return self.coordinator.data.status.battery_voltage_mv

    @property
    def native_value(self):
        return self.reading.value / 1000 if self.reading is not None else None


CHARGE_STATES = ["not_charging", "charging", "charged"]


class BatteryChargeStatus(ObservedDiagnostic):
    _attr_translation_key = "battery_charge_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = CHARGE_STATES

    @property
    def reading(self):
        return self.coordinator.data.status.battery_charge_status

    @property
    def native_value(self):
        reading = self.reading
        return self._attr_options[reading.value] if reading is not None else None


SD_STATES = [
        "no_card", "normal", "read_write_error", "formatting", "unsupported_filesystem",
        "recognizing", "unformatted", "failure", "write_protected",
    ]


class SDCardStatus(ObservedDiagnostic):
    _attr_translation_key = "sd_card_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = SD_STATES

    @property
    def reading(self):
        return self.coordinator.data.status.sd_card

    @property
    def native_value(self):
        reading = self.reading
        return self._attr_options[reading.status] if reading is not None else None

    @property
    def extra_state_attributes(self):
        reading = self.reading
        attrs = super().extra_state_attributes
        if reading is None:
            return attrs
        if reading.total_capacity is not None:
            attrs["total_capacity"] = reading.total_capacity
        if reading.free_capacity is not None:
            attrs["free_capacity"] = reading.free_capacity
        return attrs


def _free_percent(total_capacity, free_capacity):
    """Compare matching firmware units without assuming a byte conversion."""
    capacities = (total_capacity, free_capacity)
    if not all(isinstance(text, str) and re.fullmatch(r"[0-9]{1,6}(?:[.][0-9]{1,6})?G", text)
               for text in capacities):
        return None
    total, free = (float(text[:-1]) for text in capacities)
    if total <= 0 or free > total:
        return None
    return round(100 * free / total, 3)


class SDCardFree(ObservedDiagnostic):
    """Report a ratio only for comparable readings on a healthy card."""

    _attr_translation_key = "sd_card_free"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:micro-sd"
    _attr_suggested_display_precision = 1

    @property
    def reading(self):
        return self.coordinator.data.status.sd_card

    @property
    def native_value(self):
        card = self.reading
        if card is None or card.status != 1:
            return None
        return _free_percent(card.total_capacity, card.free_capacity)


class CheckResult(IeGeekEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM

    @property
    def native_value(self):
        if check := self.result:
            return check[0]
        return None

    @property
    def extra_state_attributes(self):
        if check := self.result:
            return check[1]
        return None


class LastSDCheck(CheckResult):
    _attr_translation_key = "last_sd_check"
    _attr_options = ["matched", "unmatched", "no_wake", "no_clock", "failed"]
    _attr_icon = "mdi:micro-sd"

    @property
    def result(self):
        return self.coordinator.sd_check


class LastFirmwareCheck(CheckResult):
    _attr_translation_key = "last_firmware_check"
    _attr_options = ["offered", "not_offered", "failed"]
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:cloud-search-outline"

    @property
    def result(self):
        return self.coordinator.firmware_check


class StreamDiagnostic(SensorEntity):
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry, field, name, unit=None):
        self._relay = entry.runtime_data
        self._field = field
        self._attr_entity_registry_enabled_default = field != "first_frame_seconds"
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.unique_id}:stream_{field}"
        self._attr_name = f"ieGeek {name}"
        self._attr_native_unit_of_measurement = unit

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        watch_value(self, self._relay.listeners, lambda: self.native_value)

    @property
    def native_value(self):
        return getattr(self._relay, self._field)


class CloudReading(SensorEntity):
    _attr_should_poll = False

    def __init__(self, entry, field, name, device_class, unit):
        self.cloud = entry.runtime_data.cloud
        self.field = field
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.unique_id}:vendor_{field}"
        self._attr_name = f"ieGeek {name} (vendor)"
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        watch_value(self, self.cloud.listeners, lambda: (self.native_value, self.extra_state_attributes))

    @property
    def extra_state_attributes(self):
        if self.field == "sd_free" and self.native_value is not None:
            return {"total_capacity": self.cloud.values["115"], "free_capacity": self.cloud.values["116"]}
        return None

    @property
    def native_value(self):
        if self.field in ("observed", "status"):
            return getattr(self.cloud, self.field)
        if self.field == "sd_free":
            return _free_percent(self.cloud.values.get("115"), self.cloud.values.get("116"))
        if self.field == "connected":
            return "connected" if self.cloud.connected else "disconnected"
        value = self.cloud.values.get(self.field)
        if self.field == "156":
            return dict(enumerate(CHARGE_STATES)).get(value)
        if self.field == "114":
            return dict(enumerate(SD_STATES)).get(value)
        if self.field == "151":
            return value if value is not None and 1 <= value <= 10 else None
        if self.field in ("106", "140", "150", "207", "208", "211"):
            return {0: "off", 1: "on"}.get(value)
        if self.field == "105":
            return {5: 10, 3: 20}.get(value)
        return value if value is not None and 0 <= value <= 100 else None
