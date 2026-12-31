"""Browse NAS and camera SD recordings through Home Assistant."""

import asyncio
from datetime import date, timedelta
import re

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import BrowseMediaSource, MediaSource, PlayMedia, Unresolvable
from homeassistant.util.dt import as_local, now, utc_from_timestamp

from .backend import BackendProtocolError, BackendUnavailable
from .backend.sd import SdClip, wake_camera_time

from .const import DOMAIN

CLIP_URL = "/api/iegeek/{entry_id}/clip/{recording}"
SD_CLIP_URL = "/api/iegeek/{entry_id}/sd/{recording}"
MIME_TYPE = "video/mp4"


def _recording_id(media):
    report = media.report
    return f"{report.sequence}-{report.observed_at}"


def _directory(identifier, title, children=None):
    return BrowseMediaSource(
        domain=DOMAIN, identifier=identifier, title=title, media_class=MediaClass.DIRECTORY,
        media_content_type="", can_play=False, can_expand=True, children=children,
    )


def _video(identifier, title):
    return BrowseMediaSource(
        domain=DOMAIN, identifier=identifier, title=title, media_class=MediaClass.VIDEO,
        media_content_type=MIME_TYPE, can_play=True, can_expand=False,
    )


def _sd_video(entry_id, clip, *, covers_report=False):
    label = "Includes report time" if covers_report else "SD recording"
    return _video(f"{entry_id}/sd/{clip.identifier}",
                  f"{label} · {clip.seconds}s · {clip.start:%Y-%m-%d %H:%M:%S} camera time")


def _sd_card(hass, entry_id):
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry in hass.config_entries.async_loaded_entries(DOMAIN):
        return entry.runtime_data.sd_card
    return None


def _sd_months(runtime):
    local_time = now()
    current = local_time.date().replace(day=1)
    if not hasattr(runtime, "data"):
        return (current,)
    clock = runtime.data.status.camera_clock
    if clock is not None and clock.within_sd_matching_range:
        camera_date = utc_from_timestamp(local_time.timestamp() + clock.offset_seconds).date()
        camera_month = camera_date.replace(day=1)
        if camera_month > current:
            return camera_month, current
    return (current,)


async def _find_recording(hass, entry_id, recording):
    match = re.fullmatch(r"([1-9][0-9]{0,18})-.+", recording)
    if match is None:
        return None
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry in hass.config_entries.async_loaded_entries(DOMAIN) and "vendor_live" not in entry.data:
        runtime = entry.runtime_data
        try:
            media = await hass.async_add_executor_job(runtime.backend.saved_clip, int(match[1]))
        except (BackendUnavailable, BackendProtocolError):
            media = runtime.data.media
        if (media is not None and media.clip is not None and _recording_id(media) == recording
                and entry in hass.config_entries.async_loaded_entries(DOMAIN)
                and entry.runtime_data is runtime):
            return media
    return None


async def async_get_media_source(hass):
    return IeGeekMediaSource(hass)


class IeGeekMediaSource(MediaSource):
    name = "ieGeek recordings"

    def __init__(self, hass):
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_browse_media(self, item):
        entry_id, _, path = (item.identifier or "").partition("/")
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if (entry and "vendor_live" in entry.data
                and (path == "indexed" or path.partition("/")[0] == "pir")):
            raise BrowseError("Local wake history is unavailable")
        if path == "motion" or path.startswith("motion/"):
            return await self._browse_motion(entry_id, path.partition("/")[2])
        if path == "cached" or path.startswith("cached/"):
            card = _sd_card(self.hass, entry_id)
            if card is None or "vendor_live" not in entry.data:
                raise BrowseError("Cached recordings are unavailable")
            videos = [
                _video(f"{entry_id}/cached/{key}",
                       f"{clip.start:%Y-%m-%d %H:%M:%S} · {clip.seconds}s")
                for key, clip in card.cached_recordings()
            ]
            if path == "cached":
                return _directory(item.identifier, "Cached SD recordings", videos)
            for video in videos:
                if video.identifier == item.identifier:
                    return video
            raise BrowseError("This recording is no longer cached")
        if path == "pir" or path.startswith("pir/"):
            return await self._browse_pir(entry_id, path.partition("/")[2])
        if path == "indexed":
            if _sd_card(self.hass, entry_id) is None:
                raise BrowseError("The SD index is unavailable")
            runtime = self.hass.config_entries.async_get_entry(entry_id).runtime_data
            return _directory(item.identifier, "Indexed SD recordings", [
                _video(f"{entry_id}/sd/{clip.identifier}",
                       f"{clip.start:%Y-%m-%d %H:%M:%S} camera time · {clip.seconds}s")
                for clip, _ in runtime.timeline.entries()
            ])
        if path == "sd" or path.startswith("sd/"):
            return await self._browse_sd(entry_id, path.removeprefix("sd").lstrip("/"))
        if path.startswith("event/"):
            return await self._browse_event(entry_id, path.removeprefix("event/"))
        children = []
        sd_folders = []
        entries = self.hass.config_entries.async_loaded_entries(DOMAIN)
        for entry in entries:
            if "vendor_live" in entry.data:
                label = "SD card" if len(entries) == 1 else f"SD card · {entry.title}"
                sd_folders.append(_directory(f"{entry.entry_id}/sd", label))
                cloud = entry.runtime_data.cloud
                if cloud and cloud.push and cloud.motion_history:
                    suffix = f" · {entry.title}" if len(entries) > 1 else ""
                    sd_folders.append(_directory(f"{entry.entry_id}/motion",
                                                 "Find SD recordings by motion report" + suffix))
                if entry.runtime_data.sd_card.cached_recordings():
                    suffix = f" · {entry.title}" if len(entries) > 1 else ""
                    sd_folders.append(_directory(f"{entry.entry_id}/cached",
                                                 "Cached SD recordings" + suffix))
                continue
            runtime = entry.runtime_data
            try:
                clips = await self.hass.async_add_executor_job(runtime.backend.saved_clips)
            except (BackendUnavailable, BackendProtocolError):
                media = runtime.data.media
                clips = (media,) if media is not None and media.clip is not None else ()
            if (entry not in self.hass.config_entries.async_loaded_entries(DOMAIN)
                    or entry.runtime_data is not runtime):
                continue
            if runtime.sd_card is not None:
                sd_folders.append(_directory(f"{entry.entry_id}/sd", f"{entry.title} · SD card"))
                sd_folders.append(_directory(f"{entry.entry_id}/pir",
                                             f"{entry.title} · Find SD recording by PIR report"))
                if next(runtime.timeline.entries(), None):
                    sd_folders.append(_directory(f"{entry.entry_id}/indexed",
                                                 f"{entry.title} · Indexed SD recordings"))
            for media in clips:
                recording = _recording_id(media)
                title = f"{entry.title} · Event {media.report.sequence}"
                if runtime.sd_card is not None and wake_camera_time(media.report) is not None:
                    children.append(_directory(f"{entry.entry_id}/event/{recording}", title))
                else:
                    children.append(_video(f"{entry.entry_id}/{recording}", title))
        if item.identifier:
            for child in children:
                if child.identifier == item.identifier:
                    return child
            raise BrowseError("The saved ieGeek recording is unavailable")
        return _directory(None, self.name, children + sd_folders)

    async def _browse_pir(self, entry_id, selected):
        card = _sd_card(self.hass, entry_id)
        if card is None:
            raise BrowseError("The SD card is unavailable")
        runtime = self.hass.config_entries.async_get_entry(entry_id).runtime_data
        try:
            reports = await self.hass.async_add_executor_job(runtime.backend.recent_wakes)
        except (BackendProtocolError, BackendUnavailable) as err:
            raise BrowseError("PIR history is unavailable") from err
        if _sd_card(self.hass, entry_id) is not card:
            raise BrowseError("The SD card is unavailable")
        root = f"{entry_id}/pir"
        children = []
        for report in reports:
            if wake_camera_time(report) is None:
                continue
            key = f"{report.sequence}-{report.observed_at}"
            title = f"Event {report.sequence} · {utc_from_timestamp(report.observed_at):%Y-%m-%d %H:%M:%S} UTC"
            if not selected:
                children.append(_directory(f"{root}/{key}", title))
            elif selected == key:
                try:
                    clip = await card.match_wake(report, fresh=True)
                except (BackendUnavailable, BackendProtocolError) as err:
                    raise BrowseError("Could not read the SD timeline") from err
                if _sd_card(self.hass, entry_id) is not card:
                    raise BrowseError("The SD card is unavailable")
                if clip is None:
                    raise BrowseError("No unique SD recording found. For recent events, retry after three minutes.")
                return _directory(f"{root}/{key}", title, [_sd_video(entry_id, clip)])
        if selected:
            raise BrowseError("The PIR report is no longer available")
        return _directory(root, "Find SD recording by PIR report", children)

    async def _browse_event(self, entry_id, recording):
        media = await _find_recording(self.hass, entry_id, recording)
        if media is None:
            raise BrowseError("The saved ieGeek recording is unavailable")
        children = [_video(f"{entry_id}/{recording}", "NAS recording")]
        if (card := _sd_card(self.hass, entry_id)) is not None:
            try:
                clip = await card.match_wake(media.report)
            except (BackendUnavailable, BackendProtocolError):
                clip = None
            if _sd_card(self.hass, entry_id) is not card:
                raise BrowseError("The saved ieGeek recording is unavailable")
            if clip is not None:
                children.append(_sd_video(entry_id, clip))
        return _directory(f"{entry_id}/event/{recording}", f"Event {media.report.sequence}", children)

    async def _browse_motion(self, entry_id, key):
        """Use the receipt date as a search hint, not a recording identifier."""
        entry = self.hass.config_entries.async_get_entry(entry_id)
        card = _sd_card(self.hass, entry_id)
        if card is None or "vendor_live" not in entry.data:
            raise BrowseError("Motion history is unavailable")
        cloud = entry.runtime_data.cloud
        if not cloud or not cloud.push:
            raise BrowseError("Vendor motion reports are disabled")
        root = f"{entry_id}/motion"
        reports = []
        for received, kind, sequence in reversed(cloud.motion_history):
            local = as_local(received)
            identifier = f"{sequence}-{received:%Y%m%d%H%M%S%f}"
            label = "PIR" if kind == "pir" else "Motion"
            title = f"{label} received {local:%Y-%m-%d %H:%M:%S %Z}"
            if not key:
                reports.append(_directory(f"{root}/{identifier}", title))
            elif key == identifier:
                break
        else:
            if key:
                raise BrowseError("This motion report is no longer available")
            return _directory(root, "Select a report to check the SD card", reports)

        # Camera timelines contain wall times only. Keep every result visible.
        target = local.replace(tzinfo=None)
        try:
            clips = await card.day(target.date())
        except (BackendProtocolError, BackendUnavailable) as exc:
            raise BrowseError(str(exc)) from exc
        if _sd_card(self.hass, entry_id) is not card:
            raise BrowseError("The camera's SD card is unavailable")
        covering = []
        other = []
        for clip in sorted(clips, key=lambda clip: abs(clip.start - target)):
            if 0 <= (target - clip.start).total_seconds() < clip.seconds:
                covering.append(_sd_video(entry_id, clip, covers_report=True))
            else:
                other.append(_sd_video(entry_id, clip))
        children = covering + other
        order = "Clips covering report time first" if covering else "No clip covers report time on this date"
        if target.hour == 0 and target.date() > date.min:
            previous = (target.date() - timedelta(days=1)).isoformat()
            children.append(_directory(f"{entry_id}/sd/{previous}", f"Check previous day · {previous}"))
        if not children:
            raise BrowseError("No recordings found for this date. Recent recordings may still be saving.")
        return _directory(f"{root}/{key}", f"{title} · {order}", children)

    async def _browse_sd(self, entry_id, path):
        card = _sd_card(self.hass, entry_id)
        if card is None:
            raise BrowseError("The camera's SD card is unavailable")
        root = f"{entry_id}/sd"
        entry = self.hass.config_entries.async_get_entry(entry_id)
        months = _sd_months(entry.runtime_data)
        standalone = "vendor_live" in entry.data
        if not path:
            if standalone:
                try:
                    months = await card.recorded_months(months[0])
                except (BackendUnavailable, BackendProtocolError) as exc:
                    raise BrowseError(str(exc)) from exc
                if _sd_card(self.hass, entry_id) is not card:
                    raise BrowseError("The camera's SD card is unavailable")
            return _directory(root, "SD card", [
                _directory(f"{root}/{month:%Y-%m}", month.strftime("%B %Y")) for month in months
            ])

        if "T" in path:
            try:
                clip = SdClip.from_identifier(path)
            except ValueError as exc:
                raise BrowseError("Invalid SD recording") from exc
            return _video(f"{root}/{path}", f"{clip.start:%H:%M:%S} · {clip.seconds}s")

        if re.fullmatch(r"[0-9]{4}-[0-9]{2}", path):
            try:
                month = date.fromisoformat(f"{path}-01")
                days = [day.isoformat() for day in await card.month(month)]
            except (ValueError, BackendUnavailable, BackendProtocolError) as exc:
                raise BrowseError(str(exc)) from exc
            if _sd_card(self.hass, entry_id) is not card:
                raise BrowseError("The camera's SD card is unavailable")
            children = [_directory(f"{root}/{day}", day) for day in days]
            if not standalone:
                if month > date.min:
                    previous = (month - timedelta(days=1)).isoformat()[:7]
                    children.append(_directory(f"{root}/{previous}", "Previous month"))
                if month < months[0]:
                    following = (month + timedelta(days=31)).isoformat()[:7]
                    children.append(_directory(f"{root}/{following}", "Next month"))
            return _directory(f"{root}/{path}", month.strftime("SD card · %B %Y"), children)

        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", path):
                raise ValueError("Invalid SD recording day")
            day = date.fromisoformat(path)
            if "vendor_live" in entry.data:
                clips = await card.day(day)
            else:
                clips = await entry.runtime_data.async_sd_day(day)
        except (ValueError, BackendUnavailable, BackendProtocolError) as exc:
            raise BrowseError(str(exc)) from exc
        if _sd_card(self.hass, entry_id) is not card:
            raise BrowseError("The camera's SD card is unavailable")
        return _directory(f"{root}/{path}", path, [
            _video(f"{root}/{clip.identifier}", f"{clip.start:%H:%M:%S} · {clip.seconds}s")
            for clip in clips
        ])

    async def async_resolve_media(self, item):
        entry_id, _, recording = (item.identifier or "").partition("/")
        if recording.startswith("cached/"):
            card = _sd_card(self.hass, entry_id)
            entry = self.hass.config_entries.async_get_entry(entry_id)
            key = recording.removeprefix("cached/")
            if card is None or "vendor_live" not in entry.data or not card.saved(key):
                raise Unresolvable("This recording is no longer cached. Open SD card to load it again.")
            return PlayMedia(SD_CLIP_URL.format(entry_id=entry_id, recording=f"cached-{key}"), MIME_TYPE)
        if recording.startswith("sd/"):
            card = _sd_card(self.hass, entry_id)
            if card is not None:
                try:
                    clip = SdClip.from_identifier(recording.removeprefix("sd/"))
                    entry = self.hass.config_entries.async_get_entry(entry_id)
                    if "vendor_live" in entry.data:
                        prepared = card.playback_ticket(clip)
                    else:
                        prepared = await card.prepare(clip)
                except (ValueError, BackendUnavailable, BackendProtocolError) as exc:
                    raise Unresolvable(str(exc)) from exc
                if _sd_card(self.hass, entry_id) is card:
                    return PlayMedia(SD_CLIP_URL.format(entry_id=entry_id, recording=prepared), MIME_TYPE)
            raise Unresolvable("The camera's SD card is unavailable")
        if await _find_recording(self.hass, entry_id, recording) is not None:
            return PlayMedia(CLIP_URL.format(entry_id=entry_id, recording=recording), MIME_TYPE)
        raise Unresolvable("The saved ieGeek recording is unavailable")


class SavedClipView(HomeAssistantView):
    """Serve validated clips using Home Assistant authentication."""

    url = CLIP_URL
    name = "api:iegeek:recording"
    requires_auth = True

    def __init__(self, hass):
        self.hass = hass

    async def get(self, request, entry_id, recording):
        if media := await _find_recording(self.hass, entry_id, recording):
            return web.FileResponse(media.clip, headers={"Content-Type": MIME_TYPE})
        raise web.HTTPNotFound


class SdClipView(HomeAssistantView):
    """Resolve a fixed selection when the authenticated player requests it."""

    url = SD_CLIP_URL
    name = "api:iegeek:sd_recording"
    requires_auth = True

    def __init__(self, hass):
        self.hass = hass

    async def _playback(self, request, card, recording):
        # Release this viewer's wait if the browser closes the player or
        # switches clips. Other viewers can still be using the same download.
        task = asyncio.create_task(card.playback_file(recording))
        try:
            while not task.done():
                await asyncio.wait((task,), timeout=0.25)
                if request.transport is None or request.transport.is_closing():
                    raise web.HTTPGone()
            return task.result()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def get(self, request, entry_id, recording):
        if (card := _sd_card(self.hass, entry_id)) is not None:
            entry = self.hass.config_entries.async_get_entry(entry_id)
            try:
                path = (await self._playback(request, card, recording) if "vendor_live" in entry.data
                        else card.saved(recording))
            except (BackendProtocolError, BackendUnavailable) as exc:
                raise web.HTTPServiceUnavailable(text=str(exc)) from exc
            if path and _sd_card(self.hass, entry_id) is card:
                return web.FileResponse(path, headers={"Content-Type": MIME_TYPE, "Cache-Control": "private, no-store"})
        raise web.HTTPNotFound
