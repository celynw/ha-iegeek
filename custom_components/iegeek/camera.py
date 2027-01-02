"""Show saved snapshots and optionally open local live view on demand."""

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .backend.human_area import encode_area, request_area
from .backend.live import live_capture_command

from .const import DOMAIN
from .entity import IeGeekEntity
from .live import LiveSource, close_stream


def area_store(hass, entry_id):
    return Store(hass, 1, f"{DOMAIN}.{entry_id}.human_area", private=True)


async def async_setup_entry(hass, entry, async_add_entities):
    if "vendor_live" in entry.data:
        from .direct import AutomaticCamera, DirectCamera, WebRTCCamera

        mode = entry.options.get("playback", "hls" if entry.options.get("use_hls") else "auto")
        if mode != "hls" or entry.options.get("talk"):
            await hass.async_add_executor_job(__import__, f"{__package__}.rtc")
        camera_type = {"auto": AutomaticCamera, "webrtc": WebRTCCamera, "hls": DirectCamera}
        async_add_entities([camera_type[mode](entry)])
        return
    command = await hass.async_add_executor_job(
        live_capture_command, entry.runtime_data.backend.directory,
    )
    snapshot = SavedSnapshot(entry, "snapshot", command)
    if entry.runtime_data.probe_command:
        await snapshot.load_area(hass, entry.entry_id)
    async_add_entities([snapshot])


class SavedSnapshot(IeGeekEntity, Camera):
    _attr_name = "Saved snapshot"
    _attr_brand = "ieGeek"
    _attr_model = "ZS-GX3S"

    def __init__(self, entry, suffix, live_command=None):
        super().__init__(entry, suffix)
        Camera.__init__(self)
        self._live_source = LiveSource(live_command, self.coordinator) if live_command is not None else None
        if self._live_source is not None:
            self._attr_supported_features = CameraEntityFeature.STREAM

    async def load_area(self, hass, entry_id):
        self._area_store = area_store(hass, entry_id)
        self._attr_extra_state_attributes = {"human_area_supported": True}
        last = await self._area_store.async_load()
        if not isinstance(last, dict) or not isinstance(last.get("time"), str):
            return
        try:
            encode_area(last.get("points"))
        except ValueError:
            return
        self._show_area(last)

    def _show_area(self, last):
        self._attr_extra_state_attributes = {
            "human_area_supported": True,
            "last_acknowledged_human_area": last["points"],
            "human_area_acknowledged_at": last["time"],
        }

    async def async_set_human_area(self, points):
        if not points:
            raise ServiceValidationError("Use clear_human_area to remove all areas")
        await self._request_area(points)

    async def async_clear_human_area(self):
        await self._request_area([])

    async def _request_area(self, points):
        command = self.coordinator.probe_command
        if not command:
            raise HomeAssistantError("Human Alarm Area requires the same-host media probe")
        try:
            await request_area(self.coordinator.backend.directory, command, points)
        except ValueError as exc:
            raise ServiceValidationError(str(exc)) from exc
        except (OSError, EOFError) as exc:
            raise HomeAssistantError(
                "Area request unconfirmed. Close live view or playback and check camera availability."
            ) from exc
        last = {"points": points, "time": dt_util.utcnow().isoformat()}
        self._show_area(last)
        self.async_write_ha_state()
        await self._area_store.async_save(last)

    async def stream_source(self):
        if self._live_source is not None:
            return await self._live_source.source()
        return None

    async def async_will_remove_from_hass(self):
        try:
            await close_stream(self.stream, self._live_source)
        finally:
            await super().async_will_remove_from_hass()

    async def async_camera_image(self, width=None, height=None):
        media = self.coordinator.data.media
        if media is None or media.snapshot is None:
            return None
        try:
            return await self.hass.async_add_executor_job(media.snapshot.read_bytes)
        except OSError:
            return None
