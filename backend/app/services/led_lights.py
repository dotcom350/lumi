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

    # -- scenes, sequences, timer and schedules ---------------------------------
    @staticmethod
    def _name(name: str) -> str:
        return quote(str(name).strip(), safe="")

    async def save_scene(self, name: str, fields: dict[str, Any], lang: str = "en") -> Any:
        """A scene from the given color / brightness / effect, or ({}) the light as it is now."""
        body = change_body(fields)
        body.pop("scene", None)
        return await self.request("PUT", f"/api/scenes/{self._name(name)}", body, lang=lang)

    async def delete_scene(self, name: str, lang: str = "en") -> Any:
        return await self.request("DELETE", f"/api/scenes/{self._name(name)}", lang=lang)

    async def sequence(self, steps: list[dict[str, Any]], repeat: int = 0, lang: str = "en") -> Any:
        """Chained changes: each step a change plus how long to wait after it."""
        clean = []
        for step in steps[:100]:
            if not isinstance(step, dict):
                continue
            body = change_body(step)
            body["seconds"] = max(0.1, min(3600.0, float(step.get("seconds") or 1)))
            clean.append(body)
        if not clean:
            raise LightsError("A sequence needs at least one step")
        return await self.request("PUT", "/api/sequence", {"steps": clean, "repeat": max(0, min(10000, int(repeat or 0)))}, lang=lang)

    async def stop_sequence(self, lang: str = "en") -> Any:
        return await self.request("DELETE", "/api/sequence", lang=lang)

    async def timer(self, minutes: int, do: dict[str, Any] | None = None, lang: str = "en") -> Any:
        """In so many minutes: turn off (by default), or apply a change or a scene."""
        body: dict[str, Any] = {"minutes": max(1, min(1440, int(minutes)))}
        action = change_body(do or {})
        if action:
            body["do"] = action
        return await self.request("PUT", "/api/timer", body, lang=lang)

    async def cancel_timer(self, lang: str = "en") -> Any:
        return await self.request("DELETE", "/api/timer", lang=lang)

    async def save_schedule(self, name: str, time: str, do: dict[str, Any], days: list[int] | None = None,
                            enabled: bool = True, lang: str = "en") -> Any:
        action = change_body(do)
        if not action:
            raise LightsError("A schedule needs something to do (a color, a scene, on or off)")
        body: dict[str, Any] = {"time": time, "enabled": enabled, "do": action}
        if days:
            body["days"] = sorted({int(d) for d in days if 1 <= int(d) <= 7})
        return await self.request("PUT", f"/api/schedules/{self._name(name)}", body, lang=lang)

    async def delete_schedule(self, name: str, lang: str = "en") -> Any:
        return await self.request("DELETE", f"/api/schedules/{self._name(name)}", lang=lang)

    async def overview(self, lang: str = "en") -> dict[str, Any]:
        """Everything Nova may need to answer: state, effects, colors, scenes, timer, schedules."""
        out: dict[str, Any] = {"state": await self.state(lang), **(await self.options(lang))}
        for key, path in (("timer", "/api/timer"), ("schedules", "/api/schedules")):
            try:
                out[key] = await self.request("GET", path, lang=lang)
            except LightsError as exc:
                out[key] = {"error": str(exc)}
        try:
            music = await self.request("GET", "/api/effects", lang=lang)
            out["music_modes"] = music.get("music", []) if isinstance(music, dict) else []
        except LightsError:
            pass
        return out

    async def health(self) -> dict[str, Any]:
        url, _ = await self._conf()
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                r = await client.get(url + "/health")
            return r.json()
        except (httpx.HTTPError, ValueError) as exc:
            return {"status": "down", "error": str(exc)}
