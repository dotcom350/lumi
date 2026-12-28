"""Lumi backend entry point."""

from __future__ import annotations

import asyncio
import logging
import secrets
import sys
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .auth import ADMIN_HASH_KEY
from .config import VERSION, get_config
from .context import Context, JsonFormatter, RingLogHandler, set_ctx
from .db import Database
from .models import Settings
from .routers import admin, api, kiosk, realtime
from .security import Vault, hash_password, load_or_create_secret
from .services.assistant import Assistant
from .services.calendar import CalendarService
from .services.catalog import LocalLibrary, RadioSearch, YouTubeSearch
from .services.discover import Discover, PlayHistory
from .services.hub import Hub
from .services.kiosks import KioskService
from .services.library import Favorites, Playlists, SearchHistory
from .services.media import MediaService
from .services.settings_store import SettingsStore
from .services.skills import SkillStore
from .services.speech import SpeechService
from .services.spotify_web import SCOPES as SPOTIFY_SCOPES, SpotifyWeb
from .services.levels import LevelTracks, LiveLevels
from .services.streams import YouTubeStreams
from .services.timers import TimerService
from .services.video_wallpapers import VideoWallpapers
from .services.wallpapers import WallpaperService
from .services.weather import WeatherService

log = logging.getLogger("lumi")


def setup_logging(level: str) -> RingLogHandler:
    root = logging.getLogger()
    root.handlers.clear()
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(JsonFormatter())
    ring = RingLogHandler()
    root.addHandler(stream)
    root.addHandler(ring)
    root.setLevel(level.upper())
    for noisy in ("httpx", "httpcore", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return ring


async def build_context() -> Context:
    cfg = get_config()
    ring = setup_logging(cfg.log_level)
    db = Database(str(cfg.db_path))
    await db.connect()
    vault = Vault(load_or_create_secret(cfg.data_dir, cfg.secret_key))
    store = SettingsStore(db, vault)
    hub = Hub(db)
    spotify = SpotifyWeb(store, cfg.spotify_client_id, cfg.public_url)
    spotify.bind_engine(
        ready=lambda: hub.spotify_device_id() is not None,
        mint=lambda: hub.spotify_engine_token(SPOTIFY_SCOPES),
    )
    youtube, radio = YouTubeSearch(), RadioSearch()
    local = LocalLibrary(db, cfg.local_music_dir)
    history = PlayHistory(db)
    discover = Discover(history, youtube, radio, local, spotify)
    media = MediaService(hub, store, spotify, youtube, radio, local, history)
    speech = SpeechService(store, cfg.voice_engine_url)
    weather = WeatherService()
    calendar = CalendarService()

    holder: dict[str, Any] = {}

    async def on_timer(timer: dict[str, Any]) -> None:
        await holder["ctx"].hub.to_displays(timer["device_id"], {"type": "timer_done", "timer": timer})
        await holder["ctx"].hub.notify_agent(timer["device_id"], {"type": "timer_done", "timer": timer})
        await holder["ctx"].hub.to_displays(timer["device_id"], {"type": "timers", "timers": await holder["ctx"].timers.list(timer["device_id"])})

    timers = TimerService(db, on_timer)
    favorites = Favorites(db)
    playlists = Playlists(db)
    skills = SkillStore(db, vault)
    assistant = Assistant(cfg, store, hub, media, speech, weather, timers, calendar,
                          history=history, favorites=favorites, playlists=playlists, skills=skills)
    context = Context(
        cfg=cfg, db=db, vault=vault, store=store, hub=hub, weather=weather,
        wallpapers=WallpaperService(cfg.cache_dir, cfg.wikimedia_contact or cfg.public_url), spotify=spotify, youtube=youtube,
        radio=radio, local=local, media=media, speech=speech, timers=timers,
        calendar=calendar, assistant=assistant, logs=ring, history=history, discover=discover, yt_streams=YouTubeStreams(),
        levels=LevelTracks(), live_levels=LiveLevels(), kiosks=KioskService(db),
        search_history=SearchHistory(db), favorites=favorites, playlists=playlists, skills=skills,
        videos=VideoWallpapers(db, cfg.wallpaper_dir / "videos"),
    )
    holder["ctx"] = context
    return context


async def bootstrap(c: Context) -> None:
    # Admin password: from LUMI_ADMIN_PASSWORD on first boot, else a random one printed once.
    if not await c.store.has_secret(ADMIN_HASH_KEY):
        password = c.cfg.admin_password or secrets.token_urlsafe(12)
        await c.store.set_secret(ADMIN_HASH_KEY, hash_password(password))
        if not c.cfg.admin_password:
            log.warning("FIRST BOOT: generated admin password: %s  (change it in Admin > System)", password)

    device_id, agent_token = await c.hub.ensure_default_device()
    if agent_token:
        code = await c.hub.create_pairing_code(device_id)
        log.warning("FIRST BOOT: created device %s. Agent token: %s  Display pairing code: %s (valid 10 min)",
                    device_id, agent_token, code)

    async def push_settings(settings: Settings) -> None:
        await c.hub.to_all_displays({"type": "settings", "settings": settings.model_dump()})
        for dev_id in list(c.hub.live):
            await c.hub.notify_agent(dev_id, {"type": "settings", "settings": settings.model_dump()})

    c.store.on_change(push_settings)
    await c.timers.restore()
    if c.local.available:
        asyncio.create_task(c.local.scan())
    if c.cfg.discover_warm:
        asyncio.create_task(c.discover.warm((await c.store.get()).general.language))
    # Camera alerts and the Telegram bot run in the background (each idles when not set up).
    c.assistant.camera_alerts.start()
    c.assistant.recorder.start()
    c.assistant.telegram.start()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    context = await build_context()
    set_ctx(context)
    await bootstrap(context)
    log.info("Lumi backend %s ready", VERSION)
    try:
        yield
    finally:
        context.timers.shutdown()
        await context.assistant.camera_alerts.close()
        await context.assistant.recorder.close()
        await context.videos.close()
        await context.assistant.telegram.close()
        await context.assistant.cameras.close()
        await context.yt_streams.close()
        await context.levels.close()
        await context.db.close()
        set_ctx(None)


def create_app() -> FastAPI:
    cfg = get_config()
    app = FastAPI(title="Lumi", version=VERSION, lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")
    if cfg.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=cfg.cors_origins, allow_methods=["*"], allow_headers=["*"])
    app.include_router(realtime.router)
    app.include_router(api.router)
    app.include_router(admin.public)
    app.include_router(admin.router)
    app.include_router(kiosk.router)
    app.include_router(kiosk.admin_router)

    @app.get("/api/health")
    async def health(c: float | None = None) -> dict[str, Any]:
        now = time.time()
        if c and abs(c / 1000 - now) > 120:  # a display whose own clock is wrong (it now follows this one)
            logging.getLogger("lumi").info("a display's clock is off by %+.1f min", (c / 1000 - now) / 60)
        return {"ok": True, "version": VERSION, "time": now}

    return app


app = create_app()
