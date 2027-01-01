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


def _recording_picture(path, offset, sequence, duration):
    """Use playback timestamps, including when frames arrive at irregular intervals."""
    import av
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    times = []
    if sequence:
        sheet = Image.new("RGB", (1440, 612), "#101722")
        draw = ImageDraw.Draw(sheet)
        font = ImageFont.load_default(size=21)
    with av.open(str(path), format="mp4") as source:
        stream = source.streams.video[0]
        origin = stream.start_time or 0
        # Seeking in remuxed camera clips can skip to a later keyframe.
        # Decode in order and only convert the selected frames to RGB.
        for frame in source.decode(video=0):
            if frame.pts is None:
                continue
            elapsed = float((frame.pts - origin) * frame.time_base)
            if elapsed < offset + len(times) or elapsed >= duration:
                continue
            picture = frame.to_image()
            if sequence:
                x, y = len(times) % 3 * 480, len(times) // 3 * 306
                tile = ImageOps.contain(picture, (480, 270))
                sheet.paste(tile, (x + (480 - tile.width) // 2, y + (270 - tile.height) // 2))
                draw.text((x + 14, y + 276), f"+{elapsed:.2f} s", fill="white", font=font)
            times.append(round(elapsed, 3))
            if not sequence or len(times) == 6 or offset + len(times) >= duration:
                break
    if not times:
        raise ValueError("No frame at this position")
    output = io.BytesIO()
    if sequence:
        picture = sheet.crop((0, 0, min(3, len(times)) * 480, 306 if len(times) <= 3 else 612))
    picture.save(output, format="JPEG", quality=88)
    return output.getvalue(), times


class RecordingImage(ImageEntity):
    """Keep one requested SD frame in memory independently of live previews."""

    _attr_name = "ieGeek SD recording image"
    _attr_content_type = "image/jpeg"

    def __init__(self, hass, entry):
        super().__init__(hass)
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.unique_id}:sd_image"
        self._prefix = generate_media_source_id(DOMAIN, f"{entry.entry_id}/sd/")
        self._cloud = entry.runtime_data.cloud
        self._card = entry.runtime_data.sd_card
        self._lock = asyncio.Lock()
        self._jpeg = None
        self._clip = None
        self._selection = None
        self._times = []

    async def async_image(self):
        return self._jpeg

    @property
    def extra_state_attributes(self):
        if self._clip is None:
            return {}
        return {"recording_start": self._clip.start.isoformat(),
                "recording_seconds": self._clip.seconds,
                "frame_offsets": self._times}

    async def async_load_motion_image(self, sequence, cache_only):
        """Never substitute a neighbouring clip for a missing recording."""
        from homeassistant.util.dt import as_local
        from .card import report_matches

        missing = {"loaded": False, "sequence": sequence}
        if not self._cloud or not self._cloud.push:
            return missing
        stamp = next((stamp for stamp, _, seq in reversed(self._cloud.motion_history)
                      if seq == sequence), None)
        if stamp is None:
            return missing
        target = as_local(stamp).replace(tzinfo=None)
        day = target.date()

        found = report_matches(self._card.cached_day(day) or [], target)
        if not found and not cache_only:
            try:
                selected = None
                if self._selection:
                    previous, offset, sheet = self._selection
                    if not sheet and offset == (1 if previous.seconds > 1 else 0):
                        selected = previous
                found = report_matches(await self._card.report_day(target, selected), target)
            except (BackendProtocolError, BackendUnavailable) as exc:
                raise HomeAssistantError(str(exc)) from exc
        if len(found) != 1:
            return missing
        clip = found[0]
        offset = 1 if clip.seconds > 1 else 0
        if (cache_only and self._selection != (clip, offset, False)
                and self._card.cached_file(clip) is None):
            return missing
        await self.async_load_sd_image(self._prefix + clip.identifier, cache_only, offset, False)
        return {"loaded": True, "sequence": sequence, "recording_start": clip.start.isoformat(),
                "frame_offset": self._times[0]}

    async def async_load_sd_image(self, media_content_id, cache_only, offset_seconds, contact_sheet):
        try:
            if not media_content_id.startswith(self._prefix):
                raise ValueError
            clip = SdClip.from_identifier(media_content_id[len(self._prefix):])
        except ValueError as exc:
            raise ServiceValidationError("Choose an SD recording from this camera") from exc

        if not 0 <= offset_seconds < clip.seconds:
            raise ServiceValidationError("Choose a time within the recording")
        selection = (clip, offset_seconds, contact_sheet)
        async with self._lock:
            if self._selection == selection:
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
                jpeg, times = await self.hass.async_add_executor_job(
                    _recording_picture, path, offset_seconds, contact_sheet, clip.seconds
                )
            except Exception as exc:
                raise HomeAssistantError("Cannot decode the selected SD recording") from exc
            self._jpeg = jpeg
            self._selection = selection
            self._times = times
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
