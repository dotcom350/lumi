"""What the search screen shows before you type: recently played items and
recommendations per provider.

* History: every successful play (search screen or voice) is remembered, one row per
  item, with a play count. Kept to the most recent HISTORY_MAX items.
* YouTube: videos from the artists you played most recently, then current hits in
  the display language.
* Radio: stations near the weather location, then the most-listened ones in the
  display language (radio-browser.info).
* Spotify: your own playlists (needs the Spotify Web API link).
* Library: the most recently added tracks.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import time
from typing import Any

from ..db import Database
from .catalog import LocalLibrary, RadioSearch, YouTubeSearch
from .spotify_web import SpotifyWeb

log = logging.getLogger("lumi.discover")

HISTORY_MAX = 300
RECOMMEND_LIMIT = 12
CACHE_TTL_S = 1800
MUSIC_PROVIDERS = ("youtube", "spotify", "local")


class PlayHistory:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def record(self, provider: str, uri: str | None, title: str | None = "", subtitle: str | None = "",
                     artwork: str | None = None, kind: str | None = "") -> None:
        if not uri:
            return
        await self.db.execute(
            "INSERT INTO play_history(provider, uri, title, subtitle, artwork, kind, plays, played_at) "
            "VALUES(?,?,?,?,?,?,1,?) ON CONFLICT(provider, uri) DO UPDATE SET "
            "title = COALESCE(NULLIF(excluded.title, ''), title), "
            "subtitle = COALESCE(NULLIF(excluded.subtitle, ''), subtitle), "
            "artwork = COALESCE(excluded.artwork, artwork), "
            "kind = COALESCE(NULLIF(excluded.kind, ''), kind), "
            "plays = plays + 1, played_at = excluded.played_at",
            (provider, uri, title or "", subtitle or "", artwork or None, kind or "", time.time()),
        )
        await self.db.execute(
            "DELETE FROM play_history WHERE rowid NOT IN (SELECT rowid FROM play_history ORDER BY played_at DESC LIMIT ?)",
            (HISTORY_MAX,),
        )

    async def delete(self, provider: str, uri: str) -> None:
        """Forget a single played item (so it stops seeding recommendations)."""
        await self.db.execute("DELETE FROM play_history WHERE provider = ? AND uri = ?", (provider, uri))

    async def clear(self, provider: str | None = None) -> None:
        """Forget the whole play history, or just one provider's."""
        if provider:
            await self.db.execute("DELETE FROM play_history WHERE provider = ?", (provider,))
        else:
            await self.db.execute("DELETE FROM play_history")

    async def recent(self, provider: str | None = None, limit: int = RECOMMEND_LIMIT) -> list[dict[str, Any]]:
        if provider:
            rows = await self.db.fetchall("SELECT * FROM play_history WHERE provider = ? ORDER BY played_at DESC LIMIT ?", (provider, limit))
        else:
            rows = await self.db.fetchall("SELECT * FROM play_history ORDER BY played_at DESC LIMIT ?", (limit,))
        return [_item(r) for r in rows]

    async def recent_artists(self, limit: int = 3) -> list[str]:
        """Distinct artists from the latest music plays, most recent first."""
        rows = await self.db.fetchall(
            f"SELECT provider, subtitle FROM play_history WHERE provider IN ({','.join('?' * len(MUSIC_PROVIDERS))}) "
            "AND subtitle != '' ORDER BY played_at DESC LIMIT 40",
            MUSIC_PROVIDERS,
        )
        out: list[str] = []
        for r in rows:
            name = artist_name(r["provider"], r["subtitle"])
            if name and name.lower() not in (a.lower() for a in out):
                out.append(name)
            if len(out) >= limit:
                break
        return out


def artist_name(provider: str, subtitle: str) -> str:
    """'Bad Bunny · Un Verano Sin Ti' / 'BadBunnyVEVO' / 'Shakira - Topic' / 'A, B' -> artist."""
    name = subtitle.split(" · ")[0]
    if provider == "spotify":
        name = name.split(",")[0]
    name = re.sub(r"\s*-\s*Topic$", "", name)
    name = re.sub(r"\s*(VEVO|Vevo|vevo)$", "", name)
    return name.strip()


def _item(r: dict[str, Any]) -> dict[str, Any]:
    kind = r["kind"] or {"youtube": "video", "radio": "station", "local": "track"}.get(r["provider"], "track")
    return {"provider": r["provider"], "id": r["uri"], "uri": r["uri"], "title": r["title"], "subtitle": r["subtitle"],
            "artwork": r["artwork"], "kind": kind, "plays": r["plays"], "played_at": r["played_at"]}


class Discover:
    def __init__(self, history: PlayHistory, youtube: YouTubeSearch, radio: RadioSearch, local: LocalLibrary, spotify: SpotifyWeb) -> None:
        self.history = history
        self.youtube = youtube
        self.radio = radio
        self.local = local
        self.spotify = spotify
        self._cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    async def recommend(self, provider: str, language: str, near: tuple[float, float] | None = None) -> list[dict[str, Any]]:
        """`near` is the weather location (lat, lon), used for nearby radio stations."""
        if provider == "youtube":
            return await self._youtube(language)
        if provider == "radio":
            return await self._radio(language, near)
        if provider == "local":
            return await self.local.recently_added(RECOMMEND_LIMIT)
        if provider == "spotify":
            return await self.spotify.playlists(limit=RECOMMEND_LIMIT)
        return []

    async def warm(self, language: str) -> None:
        """Pre-fetch the slow YouTube recommendations so the first visit is instant."""
        try:
            await self._youtube(language)
        except Exception as exc:  # noqa: BLE001 - best effort
            log.info("discover warm-up failed: %s", exc)

    async def _cached(self, key: str, make: Any) -> list[dict[str, Any]]:
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL_S:
            return hit[1]
        value = await make()
        self._cache[key] = (time.time(), value)
        return value

    async def _youtube(self, language: str) -> list[dict[str, Any]]:
        artists = await self.history.recent_artists(3)
        played = {r["uri"] for r in await self.history.recent("youtube", 50)}

        async def make() -> list[dict[str, Any]]:
            year = dt.date.today().year
            hits = f"éxitos {year} video oficial" if language == "es" else f"top hits {year} official music video"
            searches = [self.youtube.search(a, limit=8, music=True) for a in artists] + [self.youtube.search(hits, limit=RECOMMEND_LIMIT)]
            results = await asyncio.gather(*searches, return_exceptions=True)
            lists = [r for r in results if not isinstance(r, BaseException)]
            if not lists:
                raise results[0]  # type: ignore[misc]
            return _interleave(lists, RECOMMEND_LIMIT * 2)

        items = await self._cached(f"youtube|{language}|{'|'.join(artists)}", make)
        return [i for i in items if i["uri"] not in played][:RECOMMEND_LIMIT]

    async def _radio(self, language: str, near: tuple[float, float] | None) -> list[dict[str, Any]]:
        played = {r["uri"] for r in await self.history.recent("radio", 50)}
        key = f"radio|{language}|{near and (round(near[0], 1), round(near[1], 1))}"
        items = await self._cached(key, lambda: self.radio.popular(language, RECOMMEND_LIMIT * 2, near))
        return [i for i in items if i["uri"] not in played][:RECOMMEND_LIMIT]


def _interleave(lists: list[list[dict[str, Any]]], limit: int) -> list[dict[str, Any]]:
    """Round-robin across lists, skipping duplicates."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i in range(max((len(x) for x in lists), default=0)):
        for lst in lists:
            if i < len(lst) and lst[i]["uri"] not in seen:
                seen.add(lst[i]["uri"])
                out.append(lst[i])
                if len(out) >= limit:
                    return out
    return out
