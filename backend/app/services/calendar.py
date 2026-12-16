"""Upcoming events from an ICS feed (Nextcloud, Radicale, Google "secret address", ...)."""

from __future__ import annotations

import asyncio
import datetime as dt
import time
from typing import Any

import httpx


class CalendarService:
    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, bytes]] = {}

    async def upcoming(self, url: str, hours: int = 36, limit: int = 5) -> list[dict[str, Any]]:
        if not url:
            return []
        hit = self._cache.get(url)
        if hit and time.time() - hit[0] < 600:
            raw = hit[1]
        else:
            async with httpx.AsyncClient(timeout=15, follow_redirects=True) as c:
                resp = await c.get(url)
            resp.raise_for_status()
            raw = resp.content
            self._cache[url] = (time.time(), raw)
        return await asyncio.to_thread(_parse, raw, hours, limit)


def _parse(raw: bytes, hours: int, limit: int) -> list[dict[str, Any]]:
    import icalendar
    import recurring_ical_events

    cal = icalendar.Calendar.from_ical(raw)
    now = dt.datetime.now(dt.timezone.utc)
    events = recurring_ical_events.of(cal).between(now, now + dt.timedelta(hours=hours))
    out = []
    for ev in events:
        start = ev.get("DTSTART").dt
        all_day = not isinstance(start, dt.datetime)
        if all_day:
            start_iso = start.isoformat()
        else:
            if start.tzinfo is None:
                start = start.replace(tzinfo=dt.timezone.utc)
            start_iso = start.isoformat()
        out.append(
            {
                "title": str(ev.get("SUMMARY", "")),
                "start": start_iso,
                "all_day": all_day,
                "location": str(ev.get("LOCATION", "")) or None,
            }
        )
    out.sort(key=lambda e: e["start"])
    return out[:limit]
