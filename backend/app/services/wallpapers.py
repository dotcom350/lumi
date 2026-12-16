"""Wallpapers from Wikimedia Commons Featured Pictures (freely licensed, high quality).

Images are fetched once per collection, downscaled by Wikimedia's thumbnailer to
2560px wide, cached in the data volume and served locally, so displays never hot-link
Wikimedia and keep working offline once cached. Every image keeps its author and
license metadata, which the display shows as an attribution line (required by
CC BY / CC BY-SA).
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import random
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx

log = logging.getLogger("lumi.wallpapers")

API = "https://commons.wikimedia.org/w/api.php"
REFRESH_S = 7 * 24 * 3600
TARGET_WIDTH = 2560
MAX_PER_COLLECTION = 24


def _cat(name: str, terms: str = "") -> str:
    return f"incategory:{name} filetype:bitmap {terms}".strip()


_FP = "Featured_pictures_on_Wikimedia_Commons"

# Each collection merges one or more Commons searches over *featured pictures*. Topical
# featured-picture categories are preferred: a keyword over all featured pictures also
# matches airliners, cars and paintings that merely mention the word in their title.
COLLECTIONS: dict[str, dict] = {
    "nature": {"label": "Nature", "searches": [_cat("Featured_pictures_of_forests")]},
    "mountains": {"label": "Mountains", "searches": [_cat("Featured_pictures_of_mountains")]},
    "ocean": {"label": "Ocean", "searches": [_cat("Featured_pictures_of_coasts")]},
    "night": {"label": "Night", "searches": [_cat(_FP, '"milky way"'), _cat("Featured_night_photography", "sky")]},
    "aurora": {"label": "Aurora", "searches": [_cat("Featured_pictures_of_aurora"), _cat(_FP, '"northern lights"')]},
    "lakes": {"label": "Lakes", "searches": [_cat("Featured_pictures_of_lakes")]},
    "desert": {"label": "Desert", "searches": [_cat("Featured_pictures_of_landscapes", "desert"), _cat("Featured_pictures_of_landscapes", "dunes")]},
    "snow": {"label": "Winter", "searches": [_cat("Featured_pictures_of_snow")]},
    "rain": {
        "label": "Storm & rain",
        "searches": [_cat("Featured_pictures_of_lightning"), _cat("Featured_pictures_of_landscapes", "rain"), _cat("Featured_pictures_of_landscapes", "stormy")],
    },
    "clouds": {"label": "Clouds", "searches": [_cat("Featured_pictures_of_clouds")]},
}

_TAG_RE = re.compile(r"<[^>]+>")
_BAD_TITLE = re.compile(r"\b(NARA|page \d+|map|diagram|poster|stamp|coin|painting|engraving|FEMA|airlines?|airbus|boeing)\b", re.I)


def _clean(value: str | None) -> str:
    return html.unescape(_TAG_RE.sub("", value or "")).strip()


@dataclass
class Wallpaper:
    id: str
    collection: str
    title: str
    author: str
    license: str
    license_url: str
    source_url: str
    width: int
    height: int
    file: str  # local cache filename

    @property
    def public(self) -> dict:
        d = asdict(self)
        d["url"] = f"/api/wallpapers/files/{self.file}"
        return d


class WallpaperService:
    def __init__(self, cache_dir: Path, contact: str) -> None:
        # Wikimedia's User-Agent policy requires a way to contact the operator.
        self.user_agent = f"LumiSmartDisplay/0.1 (+{contact}; self-hosted smart display) httpx/{httpx.__version__}"
        self.dir = cache_dir / "commons"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, asyncio.Lock] = {}

    def _index_path(self, collection: str) -> Path:
        return self.dir / f"{collection}.json"

    def _read_index(self, collection: str) -> tuple[float, list[Wallpaper]]:
        path = self._index_path(collection)
        if not path.exists():
            return 0.0, []
        try:
            data = json.loads(path.read_text())
            items = [Wallpaper(**w) for w in data["items"] if (self.dir / w["file"]).exists()]
            return float(data["fetched_at"]), items
        except Exception:  # noqa: BLE001 - corrupt index: refetch
            return 0.0, []

    async def list(self, collection: str) -> list[dict]:
        if collection not in COLLECTIONS:
            raise KeyError(collection)
        fetched_at, items = self._read_index(collection)
        if items and time.time() - fetched_at < REFRESH_S:
            return [w.public for w in items]
        lock = self._locks.setdefault(collection, asyncio.Lock())
        async with lock:
            fetched_at, items = self._read_index(collection)
            if items and time.time() - fetched_at < REFRESH_S:
                return [w.public for w in items]
            try:
                items = await self._fetch(collection)
            except Exception as exc:  # noqa: BLE001
                log.warning("Commons fetch for %s failed: %s", collection, exc)
                if items:  # stale cache is better than nothing
                    return [w.public for w in items]
                raise
        return [w.public for w in items]

    async def _fetch(self, collection: str) -> list[Wallpaper]:
        spec = COLLECTIONS[collection]
        base = {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrnamespace": "6",
            "gsrlimit": "60",
            "prop": "imageinfo",
            "iiprop": "url|size|extmetadata|mime",
            "iiurlwidth": str(TARGET_WIDTH),
            "iiextmetadatafilter": "Artist|LicenseShortName|LicenseUrl|ObjectName|Credit",
        }
        headers = {"User-Agent": self.user_agent}
        async with httpx.AsyncClient(timeout=30, headers=headers, follow_redirects=True) as client:
            pages: dict[str, dict] = {}
            for search in spec["searches"]:
                resp = await client.get(API, params={**base, "gsrsearch": search})
                resp.raise_for_status()
                pages.update(resp.json().get("query", {}).get("pages", {}))
            candidates = []
            for page in pages.values():
                info = (page.get("imageinfo") or [{}])[0]
                w, h = info.get("width", 0), info.get("height", 0)
                if info.get("mime") not in ("image/jpeg", "image/png", "image/webp"):
                    continue
                if w < 2400 or not h or not (1.3 <= w / h <= 2.4):
                    continue
                if _BAD_TITLE.search(page.get("title", "")):
                    continue
                meta = info.get("extmetadata", {})
                license_name = _clean(meta.get("LicenseShortName", {}).get("value"))
                if not license_name:
                    continue
                candidates.append((page, info, meta, license_name))
            random.shuffle(candidates)

            out: list[Wallpaper] = []
            for page, info, meta, license_name in candidates[:MAX_PER_COLLECTION]:
                url = info.get("thumburl") or info.get("url")
                if not url:
                    continue
                wid = hashlib.sha1(page["title"].encode()).hexdigest()[:16]
                filename = f"{collection}-{wid}.jpg"
                target = self.dir / filename
                if not target.exists():
                    try:
                        img = await client.get(url)
                        img.raise_for_status()
                        target.write_bytes(img.content)
                    except Exception as exc:  # noqa: BLE001
                        log.info("skip %s: %s", page["title"], exc)
                        continue
                title = _clean(meta.get("ObjectName", {}).get("value")) or page["title"].removeprefix("File:").rsplit(".", 1)[0]
                out.append(
                    Wallpaper(
                        id=wid,
                        collection=collection,
                        title=title[:140],
                        author=_clean(meta.get("Artist", {}).get("value"))[:120] or "Unknown author",
                        license=license_name,
                        license_url=_clean(meta.get("LicenseUrl", {}).get("value")),
                        source_url=info.get("descriptionurl", ""),
                        width=info.get("thumbwidth") or info.get("width"),
                        height=info.get("thumbheight") or info.get("height"),
                        file=filename,
                    )
                )
        if not out:
            raise RuntimeError("Wikimedia Commons returned no suitable images")
        self._index_path(collection).write_text(
            json.dumps({"fetched_at": time.time(), "items": [asdict(w) for w in out]})
        )
        return out

    def file_path(self, filename: str) -> Path | None:
        if not re.fullmatch(r"[a-z]+-[0-9a-f]{16}\.jpg", filename):
            return None
        path = self.dir / filename
        return path if path.exists() else None
