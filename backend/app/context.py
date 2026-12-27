"""Application context: wires services together once at startup."""

from __future__ import annotations

import collections
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from .config import Config
from .db import Database
from .security import Vault
from .services.assistant import Assistant
from .services.calendar import CalendarService
from .services.catalog import LocalLibrary, RadioSearch, YouTubeSearch
from .services.discover import Discover, PlayHistory
from .services.hub import Hub
from .services.kiosks import KioskService
from .services.library import Favorites, Playlists, SearchHistory
from .services.media import MediaService
from .services.settings_store import SettingsStore
from .services.speech import SpeechService
from .services.spotify_web import SpotifyWeb
from .services.levels import LevelTracks, LiveLevels
from .services.streams import YouTubeStreams
from .services.timers import TimerService
from .services.wallpapers import WallpaperService
from .services.weather import WeatherService


class RingLogHandler(logging.Handler):
    """Keeps the last N structured log records for the admin log viewer."""

    def __init__(self, capacity: int = 1000) -> None:
        super().__init__()
        self.records: collections.deque[dict[str, Any]] = collections.deque(maxlen=capacity)

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(
            {
                "ts": record.created,
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage() + (("\n" + self.format(record).split("\n", 1)[1]) if record.exc_info else ""),
            }
        )


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": round(record.created, 3),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


@dataclass
class Context:
    cfg: Config
    db: Database
    vault: Vault
    store: SettingsStore
    hub: Hub
    weather: WeatherService
    wallpapers: WallpaperService
    spotify: SpotifyWeb
    youtube: YouTubeSearch
    radio: RadioSearch
    local: LocalLibrary
    media: MediaService
    speech: SpeechService
    timers: TimerService
    calendar: CalendarService
    assistant: Assistant
    logs: RingLogHandler
    history: PlayHistory
    discover: Discover
    yt_streams: YouTubeStreams
    levels: LevelTracks
    live_levels: LiveLevels
    kiosks: KioskService
    search_history: SearchHistory
    favorites: Favorites
    playlists: Playlists
    skills: Any
    videos: Any = None  # VideoWallpapers
    started_at: float = time.time()


_ctx: Context | None = None


def set_ctx(ctx: Context | None) -> None:
    global _ctx
    _ctx = ctx


def ctx() -> Context:
    if _ctx is None:
        raise RuntimeError("Application not started")
    return _ctx
