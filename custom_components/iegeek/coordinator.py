"""Poll the local backend and deliver new wake reports in order."""

import asyncio
from collections.abc import Callable
from dataclasses import asdict, dataclass
import logging

from homeassistant.core import callback
from homeassistant.util import dt as dt_util
from homeassistant.helpers import device_registry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .backend import (
    BackendProtocolError, BackendUnavailable, CameraStatus, CompletedMedia, LocalBackend,
    WakeCursor, WakeReport,
)
from .backend.sd import SdCard
from .backend.recording import RecordingPreferences, read_preferences

from .const import DOMAIN
from .timeline import SDTimeline

LOGGER = logging.getLogger(__name__)
BACKEND_ERRORS = (BackendUnavailable, BackendProtocolError)


@dataclass(frozen=True)
class CameraData:
    status: CameraStatus
    media: CompletedMedia | None
    latest_clip: CompletedMedia | None
    recording: RecordingPreferences | None


LIVE_HISTORY_LIMIT = 500


def live_history_store(hass, entry_id):
    return Store(hass, 1, f"{DOMAIN}.{entry_id}.live_motion")


class IeGeekCoordinator(DataUpdateCoordinator[CameraData]):
    """Keep state in memory and wake-report progress in Home Assistant storage."""

    def __init__(self, hass, entry, backend: LocalBackend):
        super().__init__(hass, LOGGER, config_entry=entry, name=entry.title, always_update=False)
        self.backend = backend
        self.probe_command: tuple[str, ...] | None = None
        self.timeline = SDTimeline(hass, entry.entry_id)
        self.sd_check = None
        self.manual_image = None
        self.image_time = None
        self.snapshot_task = None
        self.firmware_check = None
        self.checking_firmware = False
        self.sd_card: SdCard | None = None
        self._device_identifier = (DOMAIN, entry.unique_id or entry.entry_id)
        self.device_info = DeviceInfo(
            identifiers={self._device_identifier},
            manufacturer="ieGeek", model="ZS-GX3S", name=entry.title,
        )
        self._cursor: WakeCursor
        self._store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.wake_cursor")
        self._wake_listeners: set[Callable[[WakeReport], None]] = set()
        self._poll_lock = asyncio.Lock()
        self._closing = False
        self.live_session = None
        self._live_store = live_history_store(hass, entry.entry_id)
        self.live_history = []
        self._live_baseline = None
        self._live_reported = None
        self._live_listeners = set()

    async def _async_setup(self):
        await self.timeline.load()
        history = await self._live_store.async_load()
        if isinstance(history, list):
            self.live_history = [
                timestamp for timestamp in history[-LIVE_HISTORY_LIMIT:]
                if type(timestamp) in (int, float) and 0 < timestamp < 253402300799
            ]
        saved = await self._store.async_load()
        if isinstance(saved, dict):
            sequence = saved.get("sequence")
            store_id = saved.get("store_id")
            if (type(sequence) is int and 0 <= sequence < 2**63
                    and (store_id is None or isinstance(store_id, str))):
                self._cursor = WakeCursor(sequence, store_id)
                return
        try:
            page = await self.hass.async_add_executor_job(self.backend.poll_events)
        except BACKEND_ERRORS as exc:
            raise UpdateFailed(str(exc)) from exc
        self._cursor = page.cursor
        await self._store.async_save(asdict(self._cursor))

    async def async_sd_day(self, day):
        clips = await self.sd_card.day(day)
        if self._closing:
            raise BackendUnavailable("SD timeline closed")
        # A software wake can replace the boot clock during the day query.
        try:
            clock = (await self.hass.async_add_executor_job(self.backend.status)).camera_clock
        except BACKEND_ERRORS:
            clock = None
        if self._closing:
            raise BackendUnavailable("SD timeline closed")
        try:
            await self.timeline.replace(day, clips, clock)
        except OSError as exc:
            LOGGER.warning("Could not cache the SD recording day: %s", exc)
        return clips

    async def _async_update_data(self):
        try:
            status = await self.hass.async_add_executor_job(self.backend.status)
        except BACKEND_ERRORS as exc:
            raise UpdateFailed(str(exc)) from exc
        firmware = status.firmware_version
        if firmware and firmware != self.device_info.get("sw_version"):
            self.device_info["sw_version"] = firmware
            registry = device_registry.async_get(self.hass)
            device = registry.async_get_device_by_identifier(self._device_identifier, self.config_entry.entry_id)
            if device is not None and device.sw_version != firmware:
                registry.async_update_device(device.id, sw_version=firmware)
        try:
            media = await self.hass.async_add_executor_job(self.backend.latest_media)
        except BACKEND_ERRORS as exc:
            LOGGER.debug("Could not look up saved ieGeek media: %s", exc)
            media = None
        latest_clip = media
        if media is not None and media.clip is None:
            try:
                latest_clip = await self.hass.async_add_executor_job(self.backend.latest_clip)
            except BACKEND_ERRORS as exc:
                LOGGER.debug("Could not look up the latest saved ieGeek clip: %s", exc)
                latest_clip = None
        recording = None
        if self.probe_command:
            try:
                recording = await self.hass.async_add_executor_job(read_preferences, self.backend.directory)
            except (OSError, ValueError):
                LOGGER.debug("Could not read NAS event preferences")
        return CameraData(status, media, latest_clip, recording)

    @callback
    def async_add_wake_listener(self, listener):
        self._wake_listeners.add(listener)
        return lambda: self._wake_listeners.discard(listener)

    @callback
    def async_add_live_listener(self, listener):
        self._live_listeners.add(listener)
        return lambda: self._live_listeners.discard(listener)

    async def _poll_live_motion(self):
        session = self.live_session
        if session is None or session is self._live_reported or not self._live_listeners:
            return
        try:
            sample = await self.hass.async_add_executor_job(self.backend.live_wake_sample)
        except BACKEND_ERRORS as exc:
            LOGGER.debug("Live PIR sample unavailable: %s", exc)
            return
        if not sample or self.live_session is not session or self._closing:
            return
        registration, reason = sample
        key = (session, registration)
        if reason == "by APP":
            self._live_baseline = key
        elif reason == "Pir alarm" and self._live_baseline == key:
            # The alarm can persist after close. Report at most once per stream.
            self._live_reported = session
            self.live_history.append(dt_util.utcnow().timestamp())
            del self.live_history[:-LIVE_HISTORY_LIMIT]
            for listener in tuple(self._live_listeners):
                listener(registration)
            await self._live_store.async_save(self.live_history)
        else:
            self._live_baseline = None

    async def async_poll(self, now):
        if self._closing or self._poll_lock.locked():
            return
        async with self._poll_lock:
            await self.async_refresh()
            if not self._closing and self.last_update_success:
                await self._poll_live_motion()
            if self._closing or not self.last_update_success or not self._wake_listeners:
                return
            try:
                page = await self.hass.async_add_executor_job(self.backend.poll_events, self._cursor)
            except BACKEND_ERRORS as exc:
                LOGGER.debug("Could not read ieGeek wake reports: %s", exc)
                return
            if self._closing or not self._wake_listeners:
                return
            if page.cursor_reset:
                LOGGER.info("The ieGeek wake store changed; resuming at its current head")
            elif page.history_gap:
                LOGGER.warning("Some older ieGeek wake reports are no longer retained")
            for report in page.reports:
                for listener in tuple(self._wake_listeners):
                    listener(report)
            if page.cursor != self._cursor:
                self._cursor = page.cursor
                await self._store.async_save(asdict(self._cursor))

    async def async_stop_polling(self):
        self._closing = True
        if task := self.snapshot_task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.manual_image = None
        # Allow an in-flight poll to finish saving any reports it already delivered.
        async with self._poll_lock:
            pass
