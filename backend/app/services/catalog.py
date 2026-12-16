"""Search providers: YouTube (yt-dlp), internet radio (radio-browser.info),
local music library (filesystem + mutagen)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx

from ..db import Database

log = logging.getLogger("lumi.catalog")

GENERIC_UA = "LumiSmartDisplay/0.1"
NEARBY_RADIUS_M = 120_000  # "near you" radius for radio recommendations


# ---------------------------------------------------------------------- YouTube
class YouTubeSearch:
    """Search through yt-dlp's flat extractor (no API key). Results are cached briefly."""

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    async def search(self, query: str, limit: int = 12, music: bool = False) -> list[dict[str, Any]]:
        q = f"{query} official music video" if music else query
        key = f"{q}|{limit}"
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < 900:
            return hit[1]
        results = await asyncio.to_thread(self._search_sync, q, limit)
        self._cache[key] = (time.time(), results)
        return results

    @staticmethod
    def _search_sync(query: str, limit: int) -> list[dict[str, Any]]:
        from yt_dlp import YoutubeDL

        opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "skip_download": True}
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
        out = []
        for e in info.get("entries") or []:
            if not e or not e.get("id") or e.get("ie_key") not in (None, "Youtube"):
                continue
            if e.get("live_status") == "is_upcoming":
                continue
            thumbs = e.get("thumbnails") or []
            thumb = thumbs[-1]["url"] if thumbs else f"https://i.ytimg.com/vi/{e['id']}/hqdefault.jpg"
            out.append(
                {
                    "provider": "youtube",
                    "id": e["id"],
                    "uri": e["id"],
                    "title": e.get("title") or "",
                    "subtitle": e.get("channel") or e.get("uploader") or "",
                    "channel": e.get("channel") or e.get("uploader") or "",
                    "duration_s": e.get("duration"),
                    "artwork": thumb,
                    "live": e.get("live_status") == "is_live",
                    "kind": "video",
                }
            )
        return out


# ---------------------------------------------------------------------- Radio
class RadioSearch:
    API = "https://all.api.radio-browser.info/json/stations/search"

    async def search(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        params = {
            "name": query,
            "limit": limit,
            "hidebroken": "true",
            "order": "clickcount",
            "reverse": "true",
        }
        async with httpx.AsyncClient(timeout=10, headers={"User-Agent": GENERIC_UA}, follow_redirects=True) as c:
            resp = await c.get(self.API, params=params)
            if resp.status_code == 200 and not resp.json():
                params.pop("name")
                params["tag"] = query.lower()
                resp = await c.get(self.API, params=params)
            resp.raise_for_status()
            stations = resp.json()
        return self._results(stations)

    async def popular(self, language: str, limit: int = 12, near: tuple[float, float] | None = None) -> list[dict[str, Any]]:
        """Most-listened working stations: those near `near` (lat, lon) first, then the
        most popular ones in the display language."""
        base = {"limit": limit * 3, "hidebroken": "true", "order": "clickcount", "reverse": "true"}  # many are http-only
        queries = []
        if near:
            queries.append({**base, "geo_lat": near[0], "geo_long": near[1], "geo_distance": NEARBY_RADIUS_M})
        queries.append({**base, "language": "spanish" if language == "es" else "english"})
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        async with httpx.AsyncClient(timeout=10, headers={"User-Agent": GENERIC_UA}, follow_redirects=True) as c:
            for params in queries:
                try:
                    resp = await c.get(self.API, params=params)
                    resp.raise_for_status()
                except httpx.HTTPError:
                    if params is queries[-1] and not out:
                        raise
                    continue
                for item in self._results(resp.json()):
                    if item["uri"] not in seen:
                        seen.add(item["uri"])
                        out.append(item)
                if len(out) >= limit:
                    break
        return out[:limit]

    @staticmethod
    def _results(stations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "provider": "radio",
                "id": s["stationuuid"],
                "uri": s.get("url_resolved") or s["url"],
                "title": s["name"].strip(),
                "subtitle": ", ".join(filter(None, [s.get("country"), (s.get("tags") or "").split(",")[0]])),
                "artwork": s.get("favicon") or None,
                "codec": s.get("codec"),
                "bitrate": s.get("bitrate"),
                "kind": "station",
            }
            for s in stations
            if (s.get("url_resolved") or s.get("url", "")).startswith("https://")
            # Displays are usually served over HTTPS; plain-http streams would be blocked
            # as mixed content, so they are filtered out instead of failing at play time.
        ]


# ---------------------------------------------------------------------- Local music
AUDIO_EXT = {".mp3", ".flac", ".ogg", ".opus", ".m4a", ".aac", ".wav"}


class LocalLibrary:
    def __init__(self, db: Database, root: Path) -> None:
        self.db = db
        self.root = root
        self.scanning = False
        self.last_scan: float | None = None

    @property
    def available(self) -> bool:
        return self.root.is_dir()

    async def scan(self) -> int:
        if not self.available or self.scanning:
            return 0
        self.scanning = True
        try:
            rows, seen = await asyncio.to_thread(self._scan_sync)
            if rows:
                await self.db.executemany(
                    "INSERT INTO local_tracks(id, path, title, artist, album, duration_s, has_art, mtime) "
                    "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET title=excluded.title, "
                    "artist=excluded.artist, album=excluded.album, duration_s=excluded.duration_s, "
                    "has_art=excluded.has_art, mtime=excluded.mtime",
                    rows,
                )
            existing = await self.db.fetchall("SELECT id, path FROM local_tracks")
            gone = [(r["id"],) for r in existing if r["path"] not in seen]
            if gone:
                await self.db.executemany("DELETE FROM local_tracks WHERE id = ?", gone)
            self.last_scan = time.time()
            return len(seen)
        finally:
            self.scanning = False

    def _scan_sync(self) -> tuple[list[tuple], set[str]]:
        import mutagen

        rows, seen = [], set()
        for dirpath, _dirs, files in os.walk(self.root):
            for name in files:
                path = Path(dirpath) / name
                if path.suffix.lower() not in AUDIO_EXT:
                    continue
                spath = str(path)
                seen.add(spath)
                try:
                    f = mutagen.File(spath, easy=True)
                    tags = (f.tags or {}) if f else {}
                    full = mutagen.File(spath)
                    has_art = bool(full and _embedded_art(full))
                    duration = float(f.info.length) if f and f.info else None
                except Exception:  # noqa: BLE001 - unreadable file: index with filename only
                    tags, has_art, duration = {}, False, None

                def first(key: str) -> str:
                    v = tags.get(key) if hasattr(tags, "get") else None
                    return (v[0] if isinstance(v, list) and v else v or "") or ""

                rows.append(
                    (
                        hashlib.sha1(spath.encode()).hexdigest()[:16],
                        spath,
                        first("title") or path.stem,
                        first("artist"),
                        first("album"),
                        duration,
                        int(has_art),
                        path.stat().st_mtime,
                    )
                )
        return rows, seen

    async def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        like = f"%{query}%"
        rows = await self.db.fetchall(
            "SELECT * FROM local_tracks WHERE title LIKE ? OR artist LIKE ? OR album LIKE ? "
            "ORDER BY artist, album, title LIMIT ?",
            (like, like, like, limit),
        )
        return [self.to_result(r) for r in rows]

    async def recently_added(self, limit: int = 12) -> list[dict[str, Any]]:
        rows = await self.db.fetchall("SELECT * FROM local_tracks ORDER BY mtime DESC LIMIT ?", (limit,))
        return [self.to_result(r) for r in rows]

    @staticmethod
    def to_result(r: dict[str, Any]) -> dict[str, Any]:
        return {
            "provider": "local",
            "id": r["id"],
            "uri": r["id"],
            "title": r["title"],
            "subtitle": " · ".join(filter(None, [r["artist"], r["album"]])),
            "artist": r["artist"],
            "album": r["album"],
            "duration_s": r["duration_s"],
            "artwork": f"/api/local/art/{r['id']}" if r["has_art"] else None,
            "kind": "track",
        }

    async def get(self, track_id: str) -> dict[str, Any] | None:
        return await self.db.fetchone("SELECT * FROM local_tracks WHERE id = ?", (track_id,))

    def artwork(self, path: str) -> tuple[bytes, str] | None:
        import mutagen

        f = mutagen.File(path)
        return _embedded_art(f) if f else None


def _embedded_art(f: Any) -> tuple[bytes, str] | None:
    pics = getattr(f, "pictures", None)
    if pics:
        return pics[0].data, pics[0].mime or "image/jpeg"
    tags = getattr(f, "tags", None)
    if tags is None:
        return None
    try:
        for key in tags.keys():
            if key.startswith("APIC"):
                apic = tags[key]
                return apic.data, apic.mime or "image/jpeg"
        if "covr" in tags:
            data = bytes(tags["covr"][0])
            return data, "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
    except Exception:  # noqa: BLE001
        return None
    return None
