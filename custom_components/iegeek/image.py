"""Show the last manually requested frame without waking on image reads."""

import asyncio
from datetime import UTC, datetime
import io

from homeassistant.components.image import ImageEntity
from homeassistant.components.media_source import generate_media_source_id
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .backend import BackendProtocolError, BackendUnavailable
from .backend.sd import SdClip

from .const import DOMAIN
from .entity import IeGeekEntity


async def async_setup_entry(hass, entry, async_add_entities):
    if "vendor_live" in entry.data:
        async_add_entities([RecordingImage(hass, entry)])
    elif entry.runtime_data.probe_command:
        async_add_entities([ManualSnapshot(hass, entry)])


def _first_frame(path):
    import av

    with av.open(str(path), format="mp4") as source:
        frame = next(source.decode(video=0))
        output = io.BytesIO()
        frame.to_image().save(output, format="JPEG", quality=88)
        return output.getvalue()


class RecordingImage(ImageEntity):
    """Keep one requested SD frame in memory independently of live previews."""

    _attr_name = "ieGeek SD recording image"
    _attr_content_type = "image/jpeg"

    def __init__(self, hass, entry):
        super().__init__(hass)
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.unique_id}:sd_image"
        self._prefix = generate_media_source_id(DOMAIN, f"{entry.entry_id}/sd/")
        self._card = entry.runtime_data.sd_card
        self._lock = asyncio.Lock()
        self._jpeg = None
        self._clip = None

    async def async_image(self):
        return self._jpeg

    @property
    def extra_state_attributes(self):
        if self._clip is None:
            return {}
        return {"recording_start": self._clip.start.isoformat(),
                "recording_seconds": self._clip.seconds}

    async def async_load_sd_image(self, media_content_id, cache_only):
        try:
            if not media_content_id.startswith(self._prefix):
                raise ValueError
            clip = SdClip.from_identifier(media_content_id[len(self._prefix):])
        except ValueError as exc:
            raise ServiceValidationError("Choose an SD recording from this camera") from exc

        async with self._lock:
            if self._clip == clip:
                return
            try:
                path = self._card.cached_file(clip)
                if path is None and not cache_only:
                    path = self._card.saved(await self._card.prepare(clip))
            except (BackendProtocolError, BackendUnavailable) as exc:
                raise HomeAssistantError(str(exc)) from exc
            if path is None:
                raise HomeAssistantError("The selected SD recording is not cached")
            try:
                jpeg = await self.hass.async_add_executor_job(_first_frame, path)
            except Exception as exc:
                raise HomeAssistantError("Cannot decode the selected SD recording") from exc
            self._jpeg = jpeg
            self._clip = clip
            self._attr_image_last_updated = datetime.now(UTC)
            self.async_write_ha_state()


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
