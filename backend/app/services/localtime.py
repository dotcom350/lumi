"""The house's local time, date and greeting (the server itself may run in UTC).

Time zone: Admin > General > Time zone when set; otherwise the zone of the weather location
(Open-Meteo works it out from the coordinates); otherwise the server's own clock.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

log = logging.getLogger("lumi.time")

_ES_DAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_ES_MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
              "noviembre", "diciembre"]


_last_zone = ""


def cached_zone(settings: Any) -> ZoneInfo | None:
    """For code that can't wait for the network: the configured zone or the last one found."""
    name = (settings.general.timezone or "").strip() or _last_zone
    try:
        return ZoneInfo(name) if name else None
    except (ZoneInfoNotFoundError, ValueError):
        return None


async def zone(settings: Any, weather: Any = None) -> ZoneInfo | None:
    global _last_zone
    g = settings.general
    name = (g.timezone or "").strip()
    if not name and weather is not None and g.weather_latitude is not None and g.weather_longitude is not None:
        try:
            name = (await weather.current(g.weather_latitude, g.weather_longitude, g.temperature_unit, g.language)).get("timezone") or ""
        except Exception as exc:  # noqa: BLE001 - no network: fall back to the server clock
            log.info("time zone from the weather location unavailable: %s", exc)
    try:
        tz = ZoneInfo(name) if name else None
    except (ZoneInfoNotFoundError, ValueError):
        return cached_zone(settings)
    if tz:
        _last_zone = name
    return tz or cached_zone(settings)


async def now(settings: Any, weather: Any = None) -> dt.datetime:
    tz = await zone(settings, weather)
    return dt.datetime.now(tz) if tz else dt.datetime.now().astimezone()


def greeting(t: dt.datetime, language: str = "es") -> str:
    h = t.hour
    if language == "es":
        return "Buenos días" if 5 <= h < 12 else "Buenas tardes" if 12 <= h < 19 else "Buenas noches"
    return "Good morning" if 5 <= h < 12 else "Good afternoon" if 12 <= h < 18 else "Good evening"


def date_text(t: dt.datetime, language: str = "es") -> str:
    if language == "es":
        return f"{_ES_DAYS[t.weekday()]} {t.day} de {_ES_MONTHS[t.month - 1]} de {t.year}"
    return t.strftime("%A, %B ") + f"{t.day}, {t.year}"


def time_text(t: dt.datetime, clock: str = "12h") -> str:
    if clock == "24h":
        return t.strftime("%H:%M")
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'a. m.' if t.hour < 12 else 'p. m.'}"


def variables(t: dt.datetime, language: str = "es", clock: str = "12h") -> dict[str, str]:
    """Built-in variables every skill gets: {Fecha} {Hora} {Saludo} (Spanish) / {Date} {Time} {Greeting}."""
    if language == "es":
        return {"Fecha": date_text(t, "es"), "Hora": time_text(t, clock), "Saludo": greeting(t, "es")}
    return {"Date": date_text(t, "en"), "Time": time_text(t, clock).replace("a. m.", "AM").replace("p. m.", "PM"),
            "Greeting": greeting(t, "en")}
