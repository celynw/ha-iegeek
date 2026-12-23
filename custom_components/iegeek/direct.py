"""Standalone live video and on-demand previews for a paired camera."""

import asyncio
from functools import lru_cache
import io
from contextlib import asynccontextmanager

from homeassistant.components.camera import Camera, CameraEntityFeature

from .backend.live import open_media_process

from homeassistant.exceptions import HomeAssistantError

from .live import LiveSource, close_stream


@lru_cache(maxsize=1)
def _empty_preview():
    """A cold dashboard must not produce errors or open a live session."""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (960, 540), "#142733")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((430, 131, 530, 201), radius=14, outline="#65cbea", width=6)
    draw.ellipse((461, 147, 499, 185), outline="#65cbea", width=5)
    draw.text((480, 268), "No snapshot yet", anchor="mm",
              font=ImageFont.load_default(size=42), fill="white")
    draw.text((480, 332), "Open live view or press Refresh snapshot", anchor="mm",
              font=ImageFont.load_default(size=27), fill="#b9d2df")
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=90)
    return output.getvalue()


def load_runtime():
    from .runtime.direct_udp_transport import DirectUdpTransport
    from .runtime.vendor_media import stream_direct
    from .runtime.vendor_transport import connect

    return connect, DirectUdpTransport, stream_direct


@asynccontextmanager
async def direct_capture(source):
    """Explicit HLS requests only. Copy the shared video into MPEG-TS."""
    command = (
        "ffmpeg", "-nostdin", "-loglevel", "error", "-probesize", "32768",
        "-analyzeduration", "0", "-fflags", "+genpts", "-f", "h264",
        "-i", "pipe:0", "-c:v", "copy", "-muxdelay", "0", "-f", "mpegts", "pipe:1",
    )
    async with open_media_process(
        command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    ) as mux:
        async def produce():
            try:
                async with source.subscribe() as frames:
                    while (item := await frames.get()) is not None:
                        mux.stdin.write(item[0])
                        await mux.stdin.drain()
            finally:
                mux.stdin.close()

        task = asyncio.create_task(produce())
        try:
            yield mux.stdout
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class DirectCamera(Camera):
    _attr_name = "ieGeek live"
    _attr_supported_features = CameraEntityFeature.STREAM
    _attr_should_poll = False

    def __init__(self, entry):
        super().__init__()
        self._attr_unique_id = f"{entry.unique_id}:live"
        self._relay = entry.runtime_data
        self._viewers = {}
        self._reported_frame = None
        self._source = LiveSource(self._relay,
                                  capture=direct_capture, first_timeout=100)

    async def async_check_sd_year(self, year):
        from .backend import BackendProtocolError, BackendUnavailable

        try:
            return await self._relay.sd_card.check_year(year)
        except (BackendProtocolError, BackendUnavailable) as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def stream_source(self):
        return await self._source.source()

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._relay.listeners.add(self.async_write_ha_state)
        self.async_on_remove(lambda: self._relay.listeners.discard(self.async_write_ha_state))

    @property
    def extra_state_attributes(self):
        latest = self._relay.latest
        return {"snapshot_received_at": latest[2].isoformat() if latest else None}

    async def async_camera_image(self, width=None, height=None):
        try:
            image = await self._relay.snapshot()
            if image is None:
                return await self.hass.async_add_executor_job(_empty_preview)
            if self._relay.state == "live" and self._reported_frame != self._relay.jpeg_time:
                self._reported_frame = self._relay.jpeg_time
                self.async_write_ha_state()
            return image
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def async_will_remove_from_hass(self):
        try:
            await asyncio.gather(*(v.close() for v in tuple(self._viewers.values())))
            await self._relay.close()
            await close_stream(self.stream, self._source)
        finally:
            await super().async_will_remove_from_hass()


class WebRTCCamera(DirectCamera):
    async def async_handle_async_webrtc_offer(self, offer_sdp, session_id, send_message):
        from .rtc import Viewer

        viewer = Viewer(self._relay, send_message, lambda: self._viewers.pop(session_id, None))
        self._viewers[session_id] = viewer
        try:
            await viewer.offer(offer_sdp)
        except asyncio.CancelledError:
            viewer.close()
            raise
        except Exception:
            await viewer.close()
            raise HomeAssistantError("Could not negotiate H.264 WebRTC playback") from None

    async def async_on_webrtc_candidate(self, session_id, candidate):
        if viewer := self._viewers.get(session_id):
            await viewer.candidate(candidate)

    def close_webrtc_session(self, session_id):
        if viewer := self._viewers.get(session_id):
            viewer.close()
