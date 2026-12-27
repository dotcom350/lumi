"""Display-facing API (device token or admin session)."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import socket
import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ..auth import Principal, device_scope, require_device_or_admin
from ..context import ctx
from ..models import MediaCommand, PlayRequest, TextCommand
from ..services.media import MediaError
from ..services.spotify_web import SpotifyNotLinked
from ..services.levels import BANDS, FPS
from ..services.streams import StreamError, open_feed, open_radio, pcm_from
from ..services.wallpapers import COLLECTIONS

log = logging.getLogger("lumi.api")
router = APIRouter(prefix="/api")

MAX_UTTERANCE_BYTES = 8 * 1024 * 1024
MAX_ART_BYTES = 6 * 1024 * 1024
ART_MISS_TTL_S = 24 * 3600
ART_MAX_REDIRECTS = 3
ART_USER_AGENT = "Lumi/0.1 (artwork proxy)"


@router.get("/me")
async def me(p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    if p.admin:
        return {"admin": True, "device": None}
    dev = await ctx().hub.device_out(p.device_id)  # type: ignore[arg-type]
    return {"admin": False, "device": dev.model_dump() if dev else None}


@router.get("/settings")
async def get_settings(_: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    return (await ctx().store.get()).model_dump()


# ---------------------------------------------------------------------- ambient
@router.get("/weather")
async def weather(_: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    s = (await ctx().store.get()).general
    if s.weather_latitude is None or s.weather_longitude is None:
        raise HTTPException(404, "Weather location not configured")
    try:
        data = await ctx().weather.current(s.weather_latitude, s.weather_longitude, s.temperature_unit, s.language)
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Weather service unavailable: {exc}") from exc
    return {**data, "location": s.weather_location_name}


class NightBody(BaseModel):
    mode: Literal["auto", "on", "off"] | None = None  # follow the schedule, always on, never
    on: bool | None = None  # on / off now, until the next scheduled change
    clear: bool = False  # back to the schedule
    start: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    mic_off: bool | None = None
    lights_off: bool | None = None


class GesturesBody(BaseModel):
    enabled: bool | None = None
    cursor: Literal["hand", "pointer", "both"] | None = None
    anchor: Literal["index", "palm"] | None = None
    hold_ms: int | None = Field(default=None, ge=800, le=5000)


@router.post("/devices/{device_id}/gestures")
async def gestures(device_id: str, body: GesturesBody, p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    """Hand gestures on or off, and how they look, from the display itself."""
    device_scope(p, device_id)
    hub = ctx().hub
    dev = await hub.device_out(device_id)
    if not dev:
        raise HTTPException(404, "Device not found")
    config = dev.config.model_copy(update={k: v for k, v in {
        "gestures": body.enabled, "gesture_cursor": body.cursor, "gesture_anchor": body.anchor,
        "gesture_hold_ms": body.hold_ms}.items() if v is not None})
    await hub.update_device(device_id, None, None, config)
    return config.model_dump()


@router.post("/night")
async def night(body: NightBody, _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    """Night mode from the display itself: the moon button, a gesture, the hours."""
    import datetime as dt

    patch: dict[str, Any] = {}
    if body.start:
        patch["night_start"] = body.start
    if body.end:
        patch["night_end"] = body.end
    if body.mic_off is not None:
        patch["night_mic_off"] = body.mic_off
    if body.lights_off is not None:
        patch["night_lights_off"] = body.lights_off
    if body.mode:
        patch["night_mode"] = body.mode
    if body.clear:
        patch.update(night_override="", night_override_at="")
    elif body.on is not None:
        # When it ends is worked out by each display on its own clock (the user's local time).
        patch.update(night_override="on" if body.on else "off", night_override_at=dt.datetime.now(dt.timezone.utc).isoformat())
    settings = await ctx().store.update({"appearance": patch}) if patch else await ctx().store.get()
    if body.on and not body.clear:
        await ctx().assistant.night_lights()
    return settings.appearance.model_dump()


class LightsBody(BaseModel):
    power: bool | None = None
    toggle: bool = False
    brightness: int | None = Field(default=None, ge=0, le=100)
    brightness_step: int | None = Field(default=None, ge=-100, le=100)
    color: str | None = Field(default=None, max_length=40)
    effect: str | None = Field(default=None, max_length=60)
    scene: str | None = Field(default=None, max_length=60)
    transition: float | None = Field(default=None, ge=0, le=3600)
    speed: int | None = Field(default=None, ge=1, le=100)
    music: Literal["classic", "soft", "dynamic", "disco"] | None = None
    timer_minutes: int | None = Field(default=None, ge=0, le=1440)  # turn off in so many minutes; 0 cancels


@router.get("/lights")
async def lights_get(lang: str = "en", _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    """The lights panel: whether it's set up, the state, and the effects and scenes to choose from."""
    from ..services.led_lights import LightsError

    lights = ctx().assistant.lights
    if not await lights.configured():
        return {"configured": False}
    try:
        out = {"configured": True, "state": await lights.state(lang), **(await lights.options(lang))}
        try:
            out["timer"] = await lights.request("GET", "/api/timer", lang=lang)
        except LightsError:
            out["timer"] = None
        return out
    except LightsError as exc:
        return {"configured": True, "error": str(exc)}


@router.put("/lights")
async def lights_put(body: LightsBody, lang: str = "en", _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    from ..services.led_lights import LightsError

    a = ctx().assistant
    try:
        if body.timer_minutes is not None:
            if body.timer_minutes:
                await a.lights.timer(body.timer_minutes, None, lang)
            else:
                await a.lights.cancel_timer(lang)
            return {"state": await a.lights.state(lang), "timer": await a.lights.request("GET", "/api/timer", lang=lang)}
        if body.toggle:
            state = await a.lights.toggle(lang)
        else:
            state = await a.lights.change(body.model_dump(exclude={"toggle", "timer_minutes"}, exclude_none=True), lang)
    except LightsError as exc:
        raise HTTPException(502, str(exc)) from exc
    if isinstance(state, dict):
        await a.lights_changed(state)
    return {"state": state}


@router.get("/market")
async def market(asset: str, quote: str | None = None, range: str | None = None, compare: str | None = None,  # noqa: A002
                 focus: str | None = None, market: str | None = None, date: str | None = None,
                 lang: str | None = None, _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    """Market View data for a tap on the display (another range, say); the assistant sends the same by voice."""
    from ..services.markets import MarketError

    c = ctx()
    # The panel's own language (it came from what was said), else the settings'.
    lang = lang or (await c.store.get()).general.language
    try:
        return await c.assistant.markets.panel(asset, quote, range, compare, focus, market, lang="es" if lang == "es" else "en", date=date)
    except MarketError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/events")
async def events(_: Principal = Depends(require_device_or_admin)) -> list[dict[str, Any]]:
    url = (await ctx().store.get()).general.calendar_ics_url
    if not url:
        return []
    try:
        return await ctx().calendar.upcoming(url)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Calendar unavailable: {exc}") from exc


@router.get("/timers")
async def timers(p: Principal = Depends(require_device_or_admin)) -> list[dict[str, Any]]:
    return await ctx().timers.list(p.device_id)


@router.delete("/timers/{timer_id}")
async def cancel_timer(timer_id: str, p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    ok = await ctx().timers.cancel(timer_id)
    if p.device_id:
        await ctx().hub.to_displays(p.device_id, {"type": "timers", "timers": await ctx().timers.list(p.device_id)})
    return {"ok": ok}


class SnoozeBody(BaseModel):
    minutes: int = Field(5, ge=1, le=60)
    label: str = Field("", max_length=60)


@router.post("/timers/snooze")
async def snooze(body: SnoozeBody, p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    """The ringing alarm again in a few minutes (the display's "Snooze" button)."""
    if not p.device_id:
        raise HTTPException(400, "Only a display can snooze")
    c = ctx()
    alarm = await c.timers.create(p.device_id, body.minutes * 60, body.label, kind="alarm")
    await c.hub.to_displays(p.device_id, {"type": "alarm_stop"})
    await c.hub.to_displays(p.device_id, {"type": "timers", "timers": await c.timers.list(p.device_id)})
    return alarm


# ---------------------------------------------------------------------- wallpapers
@router.get("/wallpapers")
async def wallpapers(_: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    custom = await ctx().db.fetchall("SELECT id, filename, created_at FROM wallpapers ORDER BY created_at DESC")
    return {
        "commons": [{"id": k, "label": v["label"]} for k, v in COLLECTIONS.items()],
        "custom": [{"id": c["id"], "url": f"/api/wallpapers/custom/{c['id']}"} for c in custom],
        "videos": [v for v in await ctx().videos.list() if v["status"] == "ready"],
    }


@router.get("/wallpapers/videos")
async def video_wallpapers(_: Principal = Depends(require_device_or_admin)) -> list[dict[str, Any]]:
    """Every video wallpaper, with downloads in progress or failed (for the admin page)."""
    return await ctx().videos.list()


@router.get("/wallpapers/videos/{vid}.mp4")
async def video_wallpaper(vid: str, request: Request, _: Principal = Depends(require_device_or_admin)) -> Any:
    from .admin import _ranged

    path = ctx().videos.video_path(vid)
    if not path:
        raise HTTPException(404)
    resp = _ranged(path, request, "video/mp4")
    resp.headers["Cache-Control"] = "private, max-age=604800, immutable"
    return resp


@router.get("/wallpapers/videos/{vid}.jpg")
async def video_wallpaper_thumb(vid: str, _: Principal = Depends(require_device_or_admin)) -> FileResponse:
    path = ctx().videos.thumb_path(vid)
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800, immutable"})


@router.get("/wallpapers/commons/{collection}")
async def commons(collection: str, _: Principal = Depends(require_device_or_admin)) -> list[dict[str, Any]]:
    try:
        return await ctx().wallpapers.list(collection)
    except KeyError as exc:
        raise HTTPException(404, "Unknown collection") from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Wikimedia Commons unavailable: {exc}") from exc


@router.get("/wallpapers/files/{filename}")
async def commons_file(filename: str) -> FileResponse:
    # Public: freely licensed Commons images, no user data.
    path = await ctx().wallpapers.file_path(filename)
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="image/webp" if path.suffix == ".webp" else "image/jpeg", headers={"Cache-Control": "public, max-age=604800, immutable"})


@router.get("/wallpapers/custom/{wid}")
async def custom_wallpaper(wid: str, _: Principal = Depends(require_device_or_admin)) -> FileResponse:
    row = await ctx().db.fetchone("SELECT * FROM wallpapers WHERE id = ?", (wid,))
    if not row:
        raise HTTPException(404)
    path = ctx().cfg.wallpaper_dir / row["filename"]
    if not path.exists():
        raise HTTPException(404)
    if not path.name.endswith(".display.webp"):
        path = await ctx().wallpapers.optimized(path, path.with_suffix(".display.webp"))
    mime = "image/webp" if path.suffix == ".webp" else row["content_type"]
    return FileResponse(path, media_type=mime, headers={"Cache-Control": "private, max-age=86400"})


# ---------------------------------------------------------------------- search
DISCOVER_PROVIDERS = ("spotify", "youtube", "radio", "local")


@router.get("/discover")
async def discover(
    providers: str = "spotify,youtube,radio,local",
    _: Principal = Depends(require_device_or_admin),
) -> dict[str, Any]:
    """The search screen before typing: recently played + recommendations per provider."""
    c = ctx()
    general = (await c.store.get()).general
    language = general.language
    near = (general.weather_latitude, general.weather_longitude) if general.weather_latitude is not None and general.weather_longitude is not None else None
    wanted = [p for p in DISCOVER_PROVIDERS if p in {x.strip() for x in providers.split(",")}]
    tasks: dict[str, Any] = {}
    if "spotify" in wanted and await c.spotify.available():
        tasks["spotify"] = c.discover.recommend("spotify", language)
    if "youtube" in wanted:
        tasks["youtube"] = c.discover.recommend("youtube", language)
    if "radio" in wanted:
        tasks["radio"] = c.discover.recommend("radio", language, near)
    if "local" in wanted and c.local.available:
        tasks["local"] = c.discover.recommend("local", language)
    results = await asyncio.gather(*tasks.values(), return_exceptions=True)
    out: dict[str, Any] = {"recent": {}, "results": {}, "errors": {}, "unavailable": []}
    for p in wanted:
        out["recent"][p] = await c.history.recent(p)
    for name, res in zip(tasks, results):
        if isinstance(res, Exception):
            log.info("discover %s failed: %s", name, res)
            out["errors"][name] = "Recommendations are unavailable right now"
        else:
            out["results"][name] = res
    if "spotify" in wanted and "spotify" not in tasks:
        out["unavailable"].append("spotify")
    return out


@router.get("/history/recent")
async def history_recent(
    limit: int = Query(12, ge=1, le=40),
    _: Principal = Depends(require_device_or_admin),
) -> list[dict[str, Any]]:
    """Latest plays across every provider (home screen "continue listening")."""
    return await ctx().history.recent(None, limit)


@router.delete("/history/recent")
async def clear_recent(
    provider: str | None = Query(None),
    _: Principal = Depends(require_device_or_admin),
) -> dict[str, bool]:
    """Forget the whole play history (resets recommendations), or one provider's."""
    await ctx().history.clear(provider)
    return {"ok": True}


@router.delete("/history/recent/item")
async def delete_recent(
    provider: str = Query(min_length=1),
    uri: str = Query(min_length=1),
    _: Principal = Depends(require_device_or_admin),
) -> dict[str, bool]:
    """Forget a single played item."""
    await ctx().history.delete(provider, uri)
    return {"ok": True}


@router.get("/search")
async def search(
    q: str = Query(min_length=1, max_length=200),
    providers: str = "spotify,youtube,radio,local",
    _: Principal = Depends(require_device_or_admin),
) -> dict[str, Any]:
    c = ctx()
    await c.search_history.record(q)
    wanted = {p.strip() for p in providers.split(",")}
    tasks: dict[str, Any] = {}
    if "spotify" in wanted and await c.spotify.available():
        tasks["spotify"] = c.spotify.search(q)
    if "youtube" in wanted:
        tasks["youtube"] = c.youtube.search(q)
    if "radio" in wanted:
        tasks["radio"] = c.radio.search(q)
    if "local" in wanted and c.local.available:
        tasks["local"] = c.local.search(q)
    results = await asyncio.gather(*tasks.values(), return_exceptions=True)
    out: dict[str, Any] = {"results": {}, "errors": {}, "unavailable": []}
    for name, res in zip(tasks, results):
        if isinstance(res, Exception):
            log.info("search %s failed: %s", name, res)
            out["errors"][name] = str(res) if isinstance(res, SpotifyNotLinked) else "Search failed"
        else:
            out["results"][name] = res
    if "spotify" in wanted and "spotify" not in tasks:
        out["unavailable"].append("spotify")
    if "local" in wanted and "local" not in tasks:
        out["unavailable"].append("local")
    return out


# ---------------------------------------------------------------------- media
@router.post("/media/{device_id}/play")
async def play(device_id: str, body: PlayRequest, p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    device_scope(p, device_id)
    meta = {"title": body.title, "subtitle": body.subtitle, "artwork": body.artwork, "id": body.uri}
    try:
        return await ctx().media.play(device_id, body.provider, uri=body.uri or body.context_uri, query=body.query,
                                      meta={k: v for k, v in meta.items() if v})
    except MediaError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/media/{device_id}/control")
async def control(device_id: str, body: MediaCommand, p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    device_scope(p, device_id)
    try:
        return await ctx().media.control(device_id, body.action, body.value)
    except MediaError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/media/{device_id}/queue")
async def queue(device_id: str, p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    device_scope(p, device_id)
    c = ctx()
    live = c.hub.live.get(device_id)
    active = live.active_provider if live else None
    if active == "spotify":
        if not await c.spotify.available():
            return {"provider": "spotify", "supported": False, "reason": "Link a Spotify account in the admin dashboard to see the queue", "items": []}
        try:
            return {"provider": "spotify", "supported": True, "items": await c.spotify.queue()}
        except Exception as exc:  # noqa: BLE001
            return {"provider": "spotify", "supported": False, "reason": str(exc), "items": []}
    if live and live.browser_player:
        return {"provider": live.browser_player.get("provider"), "supported": True, "items": live.browser_player.get("queue") or []}
    if live and live.mpv:
        return {"provider": "youtube", "supported": True, "items": live.mpv.get("queue") or []}
    return {"provider": None, "supported": False, "items": []}


class FavoriteToggle(BaseModel):
    on: bool = True
    # The item the display sees playing. When absent (e.g. device/mpv playback has no
    # uri in its state), the server falls back to the most recent play-history row.
    provider: str | None = None
    uri: str | None = None
    kind: str = ""
    title: str = ""
    subtitle: str = ""
    artwork: str | None = None


async def _current_played(device_id: str) -> dict[str, Any] | None:
    """The item playing now (or last played) with its uri — the latest play-history row."""
    recent = await ctx().history.recent(None, 1)
    return recent[0] if recent and recent[0].get("uri") else None


@router.get("/media/{device_id}/favorite")
async def favorite_current_state(
    device_id: str,
    provider: str | None = Query(None),
    uri: str | None = Query(None),
    p: Principal = Depends(require_device_or_admin),
) -> dict[str, Any]:
    device_scope(p, device_id)
    if not (provider and uri):
        item = await _current_played(device_id)
        if not item:
            return {"faved": False, "available": False}
        provider, uri = item["provider"], item["uri"]
    keys = set(await ctx().favorites.uris())
    return {"faved": f"{provider}:{uri}" in keys, "available": True}


@router.post("/media/{device_id}/favorite")
async def favorite_current_toggle(device_id: str, body: FavoriteToggle, p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    device_scope(p, device_id)
    if body.provider and body.uri:
        item = {"provider": body.provider, "uri": body.uri, "kind": body.kind,
                "title": body.title, "subtitle": body.subtitle, "artwork": body.artwork}
    else:
        item = await _current_played(device_id)
        if not item:
            raise HTTPException(409, "Nothing is playing to save")
    c = ctx()
    if body.on:
        await c.favorites.add(item)
    else:
        await c.favorites.remove(item["provider"], item["uri"])
    return {"ok": True, "faved": body.on, "title": item.get("title")}


@router.get("/spotify/playlists")
async def spotify_playlists(_: Principal = Depends(require_device_or_admin)) -> list[dict[str, Any]]:
    try:
        return await ctx().spotify.playlists()
    except SpotifyNotLinked as exc:
        raise HTTPException(409, str(exc)) from exc


# ---------------------------------------------------------------------- search history
@router.get("/search/history")
async def search_history(
    limit: int = Query(20, ge=1, le=50),
    _: Principal = Depends(require_device_or_admin),
) -> list[dict[str, Any]]:
    return await ctx().search_history.list(limit)


@router.delete("/search/history")
async def clear_search_history(_: Principal = Depends(require_device_or_admin)) -> dict[str, bool]:
    await ctx().search_history.clear()
    return {"ok": True}


@router.delete("/search/history/{entry_id}")
async def delete_search_history(entry_id: int, _: Principal = Depends(require_device_or_admin)) -> dict[str, bool]:
    await ctx().search_history.delete(entry_id)
    return {"ok": True}


# ---------------------------------------------------------------------- favorites
class FavoriteBody(BaseModel):
    provider: str
    uri: str
    kind: str = ""
    title: str = ""
    subtitle: str = ""
    artwork: str | None = None


@router.get("/favorites")
async def list_favorites(
    limit: int = Query(100, ge=1, le=500),
    _: Principal = Depends(require_device_or_admin),
) -> dict[str, Any]:
    c = ctx()
    return {"items": await c.favorites.list(limit), "keys": await c.favorites.uris()}


@router.post("/favorites")
async def add_favorite(body: FavoriteBody, _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    try:
        return await ctx().favorites.add(body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/favorites")
async def remove_favorite(
    provider: str = Query(min_length=1),
    uri: str = Query(min_length=1),
    _: Principal = Depends(require_device_or_admin),
) -> dict[str, bool]:
    await ctx().favorites.remove(provider, uri)
    return {"ok": True}


# ---------------------------------------------------------------------- playlists
class PlaylistBody(BaseModel):
    name: str


class PlaylistItemBody(BaseModel):
    provider: str
    uri: str
    kind: str = ""
    title: str = ""
    subtitle: str = ""
    artwork: str | None = None


@router.get("/playlists")
async def list_playlists(_: Principal = Depends(require_device_or_admin)) -> list[dict[str, Any]]:
    return await ctx().playlists.list()


@router.post("/playlists")
async def create_playlist(body: PlaylistBody, _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    try:
        return await ctx().playlists.create(body.name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/playlists/{playlist_id}")
async def get_playlist(playlist_id: int, _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    pl = await ctx().playlists.get(playlist_id)
    if not pl:
        raise HTTPException(404, "No such playlist")
    return pl


@router.patch("/playlists/{playlist_id}")
async def rename_playlist(playlist_id: int, body: PlaylistBody, _: Principal = Depends(require_device_or_admin)) -> dict[str, bool]:
    try:
        await ctx().playlists.rename(playlist_id, body.name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@router.delete("/playlists/{playlist_id}")
async def delete_playlist(playlist_id: int, _: Principal = Depends(require_device_or_admin)) -> dict[str, bool]:
    await ctx().playlists.delete(playlist_id)
    return {"ok": True}


@router.post("/playlists/{playlist_id}/items")
async def add_playlist_item(playlist_id: int, body: PlaylistItemBody, _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    try:
        item = await ctx().playlists.add_item(playlist_id, body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if item is None:
        raise HTTPException(404, "No such playlist")
    return item


@router.delete("/playlists/{playlist_id}/items")
async def remove_playlist_item(
    playlist_id: int,
    provider: str = Query(min_length=1),
    uri: str = Query(min_length=1),
    _: Principal = Depends(require_device_or_admin),
) -> dict[str, bool]:
    await ctx().playlists.remove_item(playlist_id, provider, uri)
    return {"ok": True}


@router.post("/playlists/{playlist_id}/play/{device_id}")
async def play_playlist(
    playlist_id: int,
    device_id: str,
    shuffle: bool = False,
    p: Principal = Depends(require_device_or_admin),
) -> dict[str, Any]:
    device_scope(p, device_id)
    c = ctx()
    items = await c.playlists.items(playlist_id)
    if not items:
        raise HTTPException(409, "The playlist is empty")
    try:
        return await c.media.play_items(device_id, items, shuffle)
    except MediaError as exc:
        raise HTTPException(409, str(exc)) from exc


class MicBody(BaseModel):
    muted: bool


@router.post("/devices/{device_id}/mic")
async def mic(device_id: str, body: MicBody, p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    device_scope(p, device_id)
    hub = ctx().hub
    hub._live(device_id).mic_muted = body.muted
    delivered = await hub.notify_agent(device_id, {"type": "mic", "muted": body.muted})
    await hub.to_displays(device_id, {"type": "mic", "muted": body.muted})
    return {"muted": body.muted, "agent": delivered}


@router.post("/devices/{device_id}/listen")
async def listen(device_id: str, p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    """Tap-to-talk using the device microphone (agent), without the wake word."""
    device_scope(p, device_id)
    try:
        await ctx().hub.agent_rpc(device_id, "voice.listen", {}, timeout=4)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


# ---------------------------------------------------------------------- assistant
@router.post("/assistant/{device_id}/utterance")
async def utterance(device_id: str, file: UploadFile = File(...), follow_up: bool = Form(False),
                    p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    """`follow_up`: heard while the display kept listening after a reply, without the wake word."""
    device_scope(p, device_id)
    data = await file.read(MAX_UTTERANCE_BYTES + 1)
    if len(data) > MAX_UTTERANCE_BYTES:
        raise HTTPException(413, "Recording too long")
    if not data:
        raise HTTPException(400, "Empty recording")
    return await ctx().assistant.handle_audio(device_id, data, file.filename or "speech.webm", file.content_type or "", follow_up=follow_up)


@router.post("/assistant/{device_id}/wake-check")
async def wake_check(device_id: str, file: UploadFile = File(...), word: str = Form(""),
                     p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    """Was this short clip the wake name (or `word`, a built-in wake word to confirm)?
    Transcribed by the local voice engine; returns what followed the name, if anything."""
    from ..services import wake_check as wc

    device_scope(p, device_id)
    data = await file.read(MAX_UTTERANCE_BYTES + 1)
    if not data or len(data) > MAX_UTTERANCE_BYTES:
        raise HTTPException(400, "Bad clip")
    c = ctx()
    settings = await c.store.get()
    name = wc.BUILTIN_NAMES.get(word) or settings.voice.wake_name.strip()
    if not name:
        return {"match": False, "text": "", "rest": ""}
    try:
        text = await wc.transcribe(c.cfg.voice_engine_url.rstrip("/"), data, name, settings.general.language)
    except httpx.HTTPError as exc:
        # Voice engine down: trust the display's own detector for built-in words, not for a name.
        log.warning("wake check unavailable: %s", exc)
        return {"match": bool(word), "text": "", "rest": "", "unchecked": True}
    ok, rest = wc.match(name, text)
    log.info("wake check on %s (%s): %r -> %s", device_id, name, text, "yes" if ok else "no")
    return {"match": ok, "text": text, "rest": rest}


@router.post("/assistant/{device_id}/text")
async def text_command(device_id: str, body: TextCommand, p: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    device_scope(p, device_id)
    return await ctx().assistant.handle_text(device_id, body.text, speak=body.speak)


@router.get("/assistant/clips/{clip_id}")
async def clip(clip_id: str, _: Principal = Depends(require_device_or_admin)) -> Response:
    c = ctx().speech.clip(clip_id)
    if not c:
        raise HTTPException(404, "Clip expired")
    return Response(c.wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------- same-origin streams
@router.get("/youtube/info/{video_id}")
async def youtube_info(video_id: str, _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    try:
        info = await ctx().yt_streams.resolve(video_id)
    except StreamError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"duration": info.get("duration"), "height": info.get("height"), "title": info.get("title")}


@router.get("/youtube/stream/{video_id}")
async def youtube_stream(video_id: str, t: float = Query(0, ge=0, le=86400), _: Principal = Depends(require_device_or_admin)) -> StreamingResponse:
    """The video as one fragmented MP4 (see services/streams.py). ?t= starts at an offset."""
    streams = ctx().yt_streams
    try:
        await streams.resolve(video_id)  # fail with a clear status before streaming starts
    except StreamError as exc:
        raise HTTPException(409, str(exc)) from exc
    return StreamingResponse(streams.stream(video_id, t), media_type="video/mp4", headers={"Cache-Control": "no-store"})


PCM_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


@router.get("/youtube/pcm/{video_id}")
async def youtube_pcm(video_id: str, t: float = Query(0, ge=0, le=86400), rate: int = Query(48000, ge=8000, le=96000),
                      _: Principal = Depends(require_device_or_admin)) -> StreamingResponse:
    """The video's sound as raw 16-bit stereo PCM from ?t= (iOS plays it through Web Audio)."""
    streams = ctx().yt_streams
    try:
        await streams.resolve(video_id)
    except StreamError as exc:
        raise HTTPException(409, str(exc)) from exc
    return StreamingResponse(streams.pcm(video_id, t, rate), media_type="application/octet-stream", headers=PCM_HEADERS)


@router.get("/radio/stream")
async def radio_stream(
    url: str = Query(min_length=8, max_length=2000),
    rid: str | None = Query(None, pattern=r"^[A-Za-z0-9]{8,40}$"),
    pcm: int | None = Query(None, ge=8000, le=96000),
    _: Principal = Depends(require_device_or_admin),
) -> StreamingResponse:
    """Relay a station (http-only stations play on HTTPS pages). With ?rid= the same bytes
    are measured for the display's waves (GET /api/levels/live/{rid}). With ?pcm=<rate> the
    station comes decoded to raw 16-bit stereo PCM (iOS plays it through Web Audio)."""
    try:
        client, resp = await open_radio(url)
    except StreamError as exc:
        raise HTTPException(502, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Station unreachable") from exc
    ctype = resp.headers.get("content-type", "audio/mpeg").split(";")[0].strip().lower()
    if ctype.startswith("text/") or ctype in ("application/json", "application/xml"):
        await resp.aclose()
        await client.aclose()
        raise HTTPException(502, "That URL is not an audio stream")
    live = ctx().live_levels
    session = await live.open(rid) if rid else None

    async def body():
        try:
            async for chunk in resp.aiter_raw():
                yield chunk
                if session:
                    await live.feed(session, chunk)
        finally:
            await resp.aclose()
            await client.aclose()
            if session and rid:
                await live.close(rid, session)

    if pcm:
        return StreamingResponse(pcm_from(body(), pcm), media_type="application/octet-stream", headers=PCM_HEADERS)
    return StreamingResponse(body(), media_type=ctype, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------- HLS + levels
@router.get("/youtube/hls/{video_id}/index.m3u8")
async def youtube_hls(video_id: str, t: float = Query(0, ge=0, le=86400), _: Principal = Depends(require_device_or_admin)) -> Response:
    """The video as HLS for iPad/iPhone/Safari (see services/streams.py)."""
    try:
        text = await ctx().yt_streams.hls_playlist(video_id, t)
    except StreamError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(text, media_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})


@router.get("/youtube/hls/{video_id}/lead")
async def youtube_hls_lead(video_id: str, t: float = Query(0, ge=0, le=86400), _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    """Seconds between the start of the sound and of the picture in the HLS remux from ?t= (null: not known yet)."""
    return {"lead": await ctx().yt_streams.hls_lead(video_id, t)}


@router.get("/hls/{session_id}/{name}")
async def hls_segment(session_id: str, name: str) -> FileResponse:
    """A segment of a running HLS remux. The session id is an unguessable capability
    (the player fetches segments without the display's token)."""
    path = ctx().yt_streams.hls_file(session_id, name)
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp2t", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/levels/youtube/{video_id}")
async def levels_youtube(video_id: str, start: int = Query(0, ge=0, alias="from"), _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    """Real sound levels of a YouTube video's audio, for the display's waves (from frame ?from=)."""
    c = ctx()

    async def source() -> tuple[list[str], tuple[int, ...], Any]:
        feed = await open_feed(await c.yt_streams.resolve(video_id), audio_only=True)
        return feed.args, tuple(feed.fds), feed.stop

    try:
        return await c.levels.read(f"yt:{video_id}", start, source)
    except (StreamError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/levels/local/{track_id}")
async def levels_local(track_id: str, start: int = Query(0, ge=0, alias="from"), _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    row = await ctx().local.get(track_id)
    if not row or not Path(row["path"]).is_file():
        raise HTTPException(404)

    async def source() -> tuple[list[str], tuple[int, ...], Any]:
        async def nothing() -> None:
            return None
        return ["-i", row["path"]], (), nothing

    try:
        return await ctx().levels.read(f"local:{track_id}", start, source)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/levels/live/{rid}")
async def levels_live(rid: str, start: int = Query(0, ge=0, alias="from"), _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    data = ctx().live_levels.read(rid, start)
    if data is None:  # the relay hasn't opened yet (or is gone): nothing to show yet
        return {"fps": FPS, "bands": BANDS, "start": start, "data": ""}
    return data


@router.get("/local/stream/{track_id}", response_model=None)
async def local_stream(track_id: str, pcm: int | None = Query(None, ge=8000, le=96000), t: float = Query(0, ge=0, le=86400),
                       _: Principal = Depends(require_device_or_admin)) -> FileResponse | StreamingResponse:
    """The file (byte ranges), or with ?pcm=<rate> its sound from ?t= as raw 16-bit stereo PCM."""
    row = await ctx().local.get(track_id)
    if not row or not Path(row["path"]).is_file():
        raise HTTPException(404)
    if pcm:
        return StreamingResponse(pcm_from(None, pcm, path=row["path"], start_s=t), media_type="application/octet-stream", headers=PCM_HEADERS)
    return FileResponse(row["path"])


@router.get("/local/art/{track_id}")
async def local_art(track_id: str, _: Principal = Depends(require_device_or_admin)) -> Response:
    row = await ctx().local.get(track_id)
    if not row:
        raise HTTPException(404)
    art = await asyncio.to_thread(ctx().local.artwork, row["path"])
    if not art:
        raise HTTPException(404)
    return Response(art[0], media_type=art[1], headers={"Cache-Control": "private, max-age=604800"})


# ---------------------------------------------------------------------- artwork proxy
@router.get("/art")
async def art(url: str, _: Principal = Depends(require_device_or_admin)) -> Response:
    """Fetch + cache remote artwork so displays can read pixels (color extraction)
    without CORS issues and reload instantly. Only public hosts are allowed, checked at
    every redirect hop. Plain-http artwork (common for radio logos) is fetched here, so
    displays still load it from their own (HTTPS) origin. Failures are remembered for a
    day so a dead logo doesn't slow every search down."""
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise HTTPException(400, "Only http(s) artwork URLs are allowed")
    cache_dir = ctx().cfg.cache_dir / "art"
    cache_dir.mkdir(exist_ok=True)
    key = hashlib.sha256(url.encode()).hexdigest()
    path = cache_dir / key
    meta = cache_dir / f"{key}.type"
    miss = cache_dir / f"{key}.miss"
    if path.exists() and meta.exists():
        return Response(path.read_bytes(), media_type=meta.read_text(), headers={"Cache-Control": "public, max-age=2592000, immutable"})
    if miss.exists() and time.time() - miss.stat().st_mtime < ART_MISS_TTL_S:
        raise HTTPException(404, "Artwork unavailable")
    try:
        content, ctype = await _fetch_art(url)
    except HTTPException:
        miss.touch()
        raise
    path.write_bytes(content)
    meta.write_text(ctype)
    miss.unlink(missing_ok=True)
    return Response(content, media_type=ctype, headers={"Cache-Control": "public, max-age=2592000, immutable"})


async def _fetch_art(url: str) -> tuple[bytes, str]:
    async with httpx.AsyncClient(timeout=10, follow_redirects=False, headers={"User-Agent": ART_USER_AGENT}) as client:
        for _ in range(ART_MAX_REDIRECTS + 1):
            parsed = urlparse(url)
            if parsed.scheme not in ("https", "http") or not parsed.hostname:
                raise HTTPException(502, "Artwork unavailable")
            await _reject_private_host(parsed.hostname)
            try:
                resp = await client.get(url)
            except httpx.HTTPError as exc:
                raise HTTPException(502, "Artwork unavailable") from exc
            location = resp.headers.get("location")
            if resp.is_redirect and location:
                url = urljoin(url, location)
                continue
            break
        else:
            raise HTTPException(502, "Artwork unavailable")
    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
    if resp.status_code != 200 or not ctype.startswith("image/") or len(resp.content) > MAX_ART_BYTES:
        raise HTTPException(502, "Artwork unavailable")
    return resp.content, ctype


async def _reject_private_host(host: str) -> None:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise HTTPException(400, "Unknown host") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise HTTPException(400, "Host not allowed")


# ------------------------------------------------------------------ cameras
class CameraMoveBody(BaseModel):
    direction: Literal["left", "right", "up", "down", "zoom_in", "zoom_out", "stop"]
    seconds: float = Field(default=0.5, ge=0.1, le=3.0)


def _camera_error(e: Exception) -> HTTPException:
    return HTTPException(404 if str(e) == "No such camera" else 502, str(e))


@router.get("/cameras")
async def cameras_list(_: Principal = Depends(require_device_or_admin)) -> list[dict[str, Any]]:
    """The cameras to show (no credentials), each with its last problem, if any."""
    cams = ctx().assistant.cameras
    return [
        {k: c.get(k) for k in ("id", "name", "room", "protocol", "model", "ptz", "audio", "enabled")} | {"error": cams.status(c["id"])}
        for c in await cams.items()
    ]


@router.get("/cameras/{camera_id}/stream.mjpg")
async def camera_stream(camera_id: str, quality: Literal["low", "high", "auto"] = "low",
                        _: Principal = Depends(require_device_or_admin)) -> StreamingResponse:
    """Live video as MJPEG (an <img> shows it): the camera's stream turned into pictures by the server."""
    from ..services.cameras import BOUNDARY, CameraError

    cams = ctx().assistant.cameras
    try:
        await cams.feed(camera_id, quality)
    except CameraError as e:
        raise _camera_error(e) from e
    return StreamingResponse(
        cams.mjpeg(camera_id, quality),
        media_type=f"multipart/x-mixed-replace; boundary={BOUNDARY}",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get("/cameras/{camera_id}/snapshot.jpg")
async def camera_snapshot(camera_id: str, _: Principal = Depends(require_device_or_admin)) -> Response:
    from ..services.cameras import CameraError

    try:
        jpg = await ctx().assistant.cameras.snapshot(camera_id)
    except CameraError as e:
        raise _camera_error(e) from e
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/cameras/{camera_id}/move")
async def camera_move(camera_id: str, body: CameraMoveBody, _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    from ..services.cameras import CameraError

    try:
        await ctx().assistant.cameras.move(camera_id, body.direction, body.seconds)
    except CameraError as e:
        raise _camera_error(e) from e
    return {"ok": True}


@router.get("/cameras/{camera_id}/detections")
async def camera_detections(camera_id: str, _: Principal = Depends(require_device_or_admin)) -> dict[str, Any]:
    """What is in the camera's picture now: label, score and box (parts of the picture), for live boxes."""
    from ..services.cameras import CameraError

    a = ctx().assistant
    if not a.detector.available:
        return {"available": False, "objects": []}
    try:
        return {"available": True, "objects": await a.camera_alerts.detections(camera_id)}
    except CameraError as e:
        raise _camera_error(e) from e


@router.get("/camera-alerts")
async def camera_alerts_list(_: Principal = Depends(require_device_or_admin)) -> list[dict[str, Any]]:
    return ctx().assistant.camera_alerts.list()


@router.get("/camera-alerts/{alert_id}.jpg")
async def camera_alert_photo(alert_id: str, _: Principal = Depends(require_device_or_admin)) -> Response:
    jpg = ctx().assistant.camera_alerts.photo(alert_id)
    if not jpg:
        raise HTTPException(404)
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/cameras/{camera_id}/events")
async def camera_events(camera_id: str, _: Principal = Depends(require_device_or_admin)) -> list[dict[str, Any]]:
    """What appeared on the camera lately (each with a small photo), newest first."""
    return ctx().assistant.camera_alerts.history(camera_id)


@router.get("/cameras/{camera_id}/events/{event_id}.jpg")
async def camera_event_photo(camera_id: str, event_id: str, _: Principal = Depends(require_device_or_admin)) -> Response:
    jpg = ctx().assistant.camera_alerts.event_photo(camera_id, event_id)
    if not jpg:
        raise HTTPException(404)
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
