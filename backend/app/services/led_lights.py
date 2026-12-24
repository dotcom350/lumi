"""The house lights through the LED Lights API (a phone next to the strip serves it on the network).

The server's address is in Settings > lights.url and its key is stored encrypted (Admin >
Integrations > Lights). The assistant's `lights` tool and the display's lights panel both come
through here, so every change also reaches the screens (a "lights" message with the new state).
"""

from __future__ import annotations

import logging
from typing import Any

from urllib.parse import quote

import httpx

from .settings_store import SettingsStore

log = logging.getLogger("lumi.lights")

LIGHTS_SECRET = "lights_api_key"
TIMEOUT_S = 8.0

# What a change may carry (the API refuses anything else).
CHANGE_FIELDS = ("power", "brightness", "color", "effect", "speed", "music", "brightness_step", "transition", "scene")


class LightsError(Exception):
    pass


def clean_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        url = "http://" + url
    return url


def change_body(fields: dict[str, Any]) -> dict[str, Any]:
    """The fields of a change, cleaned: no empties, brightness in range, a scene on its own."""
    body = {k: v for k, v in fields.items() if k in CHANGE_FIELDS and v not in (None, "")}
    if "scene" in body:
        return {"scene": body["scene"]}
    for k in ("brightness",):
        if k in body:
            body[k] = max(0, min(100, int(body[k])))
    if "brightness_step" in body:
        body["brightness_step"] = max(-100, min(100, int(body["brightness_step"])))
    # color, effect and music can't be combined: the most specific wins
    if "color" in body:
        body.pop("effect", None)
        body.pop("music", None)
    elif "effect" in body:
        body.pop("music", None)
    return body


class LedLights:
    def __init__(self, store: SettingsStore) -> None:
        self.store = store

    async def _conf(self) -> tuple[str, str | None]:
        settings = await self.store.get()
        url = clean_url(settings.lights.url)
        if not url:
            raise LightsError("The lights are not set up (Admin > Integrations > Lights)")
        return url, await self.store.get_secret(LIGHTS_SECRET)

    async def configured(self) -> bool:
        settings = await self.store.get()
        return bool(clean_url(settings.lights.url))

    async def request(self, method: str, path: str, body: dict[str, Any] | None = None, lang: str = "en") -> Any:
        url, key = await self._conf()
        headers = {"Accept-Language": "es" if lang.startswith("es") else "en"}
        if key:
            headers["X-API-Key"] = key
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
                r = await client.request(method, url + path, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise LightsError(f"The lights API is unreachable ({exc.__class__.__name__})") from exc
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code == 401:
            raise LightsError("The lights API rejected the key")
        if r.status_code >= 400:
            detail = data.get("error") or data.get("detail") or data.get("message") if isinstance(data, dict) else None
            raise LightsError(str(detail or f"The lights API answered {r.status_code}"))
        return data

    async def state(self, lang: str = "en") -> dict[str, Any]:
        return await self.request("GET", "/api/state", lang=lang)

    async def change(self, fields: dict[str, Any], lang: str = "en") -> dict[str, Any]:
        body = change_body(fields)
        if not body:
            return await self.state(lang)
        if set(body) == {"power"}:
            return await self.request("PUT", "/api/on" if body["power"] else "/api/off", lang=lang)
        if "scene" in body:
            return await self.request("PUT", f"/api/scenes/{quote(str(body['scene']), safe='')}/activate", lang=lang)
        return await self.request("PUT", "/api/state", body, lang=lang)

    async def toggle(self, lang: str = "en") -> dict[str, Any]:
        return await self.request("PUT", "/api/toggle", lang=lang)

    async def options(self, lang: str = "en") -> dict[str, Any]:
        """Effects, color names and saved scenes, for the panel and the assistant."""
        effects = await self.request("GET", "/api/effects", lang=lang)
        try:
            scenes = await self.request("GET", "/api/scenes", lang=lang)
        except LightsError:
            scenes = {}
        return {
            "effects": effects.get("effects", []) if isinstance(effects, dict) else [],
            "colors": effects.get("colors", []) if isinstance(effects, dict) else [],
            "scenes": scenes if isinstance(scenes, dict) else {},
        }

    async def health(self) -> dict[str, Any]:
        url, _ = await self._conf()
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                r = await client.get(url + "/health")
            return r.json()
        except (httpx.HTTPError, ValueError) as exc:
            return {"status": "down", "error": str(exc)}
