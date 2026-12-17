"""A bounded, local index of explicitly requested SD recording days."""

import asyncio
from datetime import UTC, date, timedelta

from homeassistant.helpers.storage import Store

from .backend.sd import SdClip

from .const import DOMAIN

MAX_DAYS = 31


class SDTimeline:
    def __init__(self, hass, entry_id):
        self._store = Store(hass, 1, f"{DOMAIN}.{entry_id}.sd_days", private=True)
        self._lock = asyncio.Lock()
        self._days = {}
        self.listeners = set()

    async def load(self):
        data = await self._store.async_load()
        if not isinstance(data, list):
            return
        for row in data[-MAX_DAYS:]:
            try:
                day = date.fromisoformat(row["day"])
                offset = row["offset"]
                if offset is not None and (type(offset) not in (float, int) or not abs(offset) < 86400):
                    continue
                clips = tuple(SdClip.from_identifier(key) for key in row["clips"])
            except (TypeError, ValueError, KeyError):
                continue
            self._days[day] = (offset, clips)

    async def replace(self, day, clips, clock):
        offset = clock.offset_seconds if clock and clock.within_sd_matching_range else None
        async with self._lock:
            days = self._days.copy()
            days.pop(day, None)
            days[day] = (offset, tuple(clips))
            if len(days) > MAX_DAYS:
                del days[next(iter(days))]
            await self._store.async_save([
                {"day": key.isoformat(), "offset": shift, "clips": [c.identifier for c in items]}
                for key, (shift, items) in days.items()
            ])
            self._days = days
            for listener in tuple(self.listeners):
                listener()

    def entries(self):
        unique = {}
        for offset, clips in self._days.values():
            for clip in clips:
                unique[clip] = offset
        for clip in sorted(unique, key=lambda c: (c.start, c.seconds), reverse=True):
            offset = unique[clip]
            estimate = None
            if offset is not None:
                try:
                    estimate = clip.start.replace(tzinfo=UTC) - timedelta(seconds=offset)
                except OverflowError:
                    pass
            yield clip, estimate

    async def remove(self):
        await self._store.async_remove()
