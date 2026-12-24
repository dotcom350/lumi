"""Open-Meteo weather + geocoding (no API key required)."""

from __future__ import annotations

import time
from typing import Any

import httpx

FORECAST = "https://api.open-meteo.com/v1/forecast"
GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
CACHE_S = 600

# WMO weather interpretation codes -> (condition key, English, Spanish)
WMO: dict[int, tuple[str, str, str]] = {
    0: ("clear", "Clear", "Despejado"),
    1: ("mostly-clear", "Mostly clear", "Mayormente despejado"),
    2: ("partly-cloudy", "Partly cloudy", "Parcialmente nublado"),
    3: ("cloudy", "Cloudy", "Nublado"),
    45: ("fog", "Fog", "Niebla"),
    48: ("fog", "Freezing fog", "Niebla helada"),
    51: ("drizzle", "Light drizzle", "Llovizna ligera"),
    53: ("drizzle", "Drizzle", "Llovizna"),
    55: ("drizzle", "Heavy drizzle", "Llovizna intensa"),
    56: ("drizzle", "Freezing drizzle", "Llovizna helada"),
    57: ("drizzle", "Freezing drizzle", "Llovizna helada"),
    61: ("rain", "Light rain", "Lluvia ligera"),
    63: ("rain", "Rain", "Lluvia"),
    65: ("rain", "Heavy rain", "Lluvia intensa"),
    66: ("rain", "Freezing rain", "Lluvia helada"),
    67: ("rain", "Freezing rain", "Lluvia helada"),
    71: ("snow", "Light snow", "Nevada ligera"),
    73: ("snow", "Snow", "Nieve"),
    75: ("snow", "Heavy snow", "Nevada intensa"),
    77: ("snow", "Snow grains", "Granizo fino"),
    80: ("rain", "Rain showers", "Chubascos"),
    81: ("rain", "Rain showers", "Chubascos"),
    82: ("rain", "Violent showers", "Chubascos fuertes"),
    85: ("snow", "Snow showers", "Chubascos de nieve"),
    86: ("snow", "Snow showers", "Chubascos de nieve"),
    95: ("storm", "Thunderstorm", "Tormenta"),
    96: ("storm", "Thunderstorm with hail", "Tormenta con granizo"),
    99: ("storm", "Thunderstorm with hail", "Tormenta con granizo"),
}


def describe(code: int, lang: str) -> tuple[str, str]:
    key, en, es = WMO.get(code, ("cloudy", "Unknown", "Desconocido"))
    return key, es if lang == "es" else en


def _at(block: dict[str, Any], key: str, i: int) -> Any:
    values = block.get(key) or []
    return values[i] if i < len(values) else None


_POINTS_ES = ["norte", "noreste", "este", "sureste", "sur", "suroeste", "oeste", "noroeste"]
_POINTS_EN = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"]


def compass(degrees: float | None, lang: str) -> str | None:
    """Where the wind comes FROM, as a word: 0° = norte."""
    if degrees is None:
        return None
    return (_POINTS_ES if lang == "es" else _POINTS_EN)[round(float(degrees) / 45) % 8]


class WeatherService:
    def __init__(self) -> None:
        self._cache: dict[tuple, tuple[float, dict[str, Any]]] = {}

    async def current(self, lat: float, lon: float, unit: str, lang: str) -> dict[str, Any]:
        key = (round(lat, 3), round(lon, 3), unit, lang)
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < CACHE_S:
            return hit[1]
        params = {
            "latitude": lat,
            "longitude": lon,
            "current": ("temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,is_day,wind_speed_10m,"
                        "wind_direction_10m,wind_gusts_10m,precipitation,cloud_cover,pressure_msl,visibility,uv_index,dew_point_2m"),
            "daily": ("temperature_2m_max,temperature_2m_min,sunrise,sunset,weather_code,precipitation_probability_max,"
                      "precipitation_sum,wind_speed_10m_max,wind_gusts_10m_max,wind_direction_10m_dominant,uv_index_max"),
            "hourly": "temperature_2m,weather_code,precipitation_probability,wind_speed_10m",
            "forecast_days": 10,
            "forecast_hours": 12,
            "timezone": "auto",
            "temperature_unit": unit,
            "wind_speed_unit": "mph" if unit == "fahrenheit" else "kmh",
        }
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(FORECAST, params=params)
            resp.raise_for_status()
            data = resp.json()
        cur = data["current"]
        condition, text = describe(int(cur["weather_code"]), lang)
        daily = data["daily"]
        result = {
            "timezone": data.get("timezone"),  # of the weather location: the house's local time
            "temperature": round(cur["temperature_2m"]),
            "apparent": round(cur["apparent_temperature"]),
            "humidity": cur["relative_humidity_2m"],
            "wind": cur["wind_speed_10m"],
            "wind_unit": "mph" if unit == "fahrenheit" else "km/h",
            "wind_direction": cur.get("wind_direction_10m"),
            "wind_gusts": cur.get("wind_gusts_10m"),
            "precipitation_mm": cur.get("precipitation"),
            "cloud_cover": cur.get("cloud_cover"),
            "pressure_hpa": cur.get("pressure_msl"),
            "visibility_m": cur.get("visibility"),
            "uv_index": cur.get("uv_index"),
            "dew_point": None if cur.get("dew_point_2m") is None else round(cur["dew_point_2m"]),
            "code": cur["weather_code"],
            "condition": condition,
            "description": text,
            "is_day": bool(cur["is_day"]),
            "unit": "°F" if unit == "fahrenheit" else "°C",
            "timezone": data.get("timezone"),
            "today": {
                "max": round(daily["temperature_2m_max"][0]),
                "min": round(daily["temperature_2m_min"][0]),
                "sunrise": daily["sunrise"][0],
                "sunset": daily["sunset"][0],
                "precipitation": daily["precipitation_probability_max"][0],
            },
            "forecast": [
                {
                    "date": daily["time"][i],
                    "max": round(daily["temperature_2m_max"][i]),
                    "min": round(daily["temperature_2m_min"][i]),
                    "condition": describe(int(daily["weather_code"][i]), lang)[0],
                    "precipitation": daily["precipitation_probability_max"][i],
                    "precipitation_mm": _at(daily, "precipitation_sum", i),
                    "wind_max": _at(daily, "wind_speed_10m_max", i),
                    "gusts_max": _at(daily, "wind_gusts_10m_max", i),
                    "wind_direction": _at(daily, "wind_direction_10m_dominant", i),
                    "uv_max": _at(daily, "uv_index_max", i),
                    "sunrise": daily["sunrise"][i],
                    "sunset": daily["sunset"][i],
                }
                for i in range(len(daily["time"]))
            ],
            "hourly": [
                {
                    "time": data["hourly"]["time"][i],
                    "temperature": round(data["hourly"]["temperature_2m"][i]),
                    "condition": describe(int(data["hourly"]["weather_code"][i]), lang)[0],
                    "precipitation": _at(data["hourly"], "precipitation_probability", i),
                    "wind": _at(data["hourly"], "wind_speed_10m", i),
                }
                for i in range(len(data["hourly"]["time"]))
            ],
            "fetched_at": time.time(),
        }
        self._cache[key] = (time.time(), result)
        return result

    async def geocode(self, name: str, lang: str = "en") -> list[dict[str, Any]]:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(GEOCODE, params={"name": name, "count": 8, "language": lang})
            resp.raise_for_status()
            return [
                {
                    "name": r["name"],
                    "admin": r.get("admin1", ""),
                    "country": r.get("country", ""),
                    "latitude": r["latitude"],
                    "longitude": r["longitude"],
                    "timezone": r.get("timezone"),
                }
                for r in resp.json().get("results", []) or []
            ]
