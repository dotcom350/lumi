"""Wallpapers from Wikimedia Commons Featured Pictures (freely licensed, high quality).

Images are fetched once per collection, downscaled by Wikimedia's thumbnailer to
1920px wide, compressed as WebP, cached in the data volume and served locally, so displays never hot-link
Wikimedia and keep working offline once cached. Every image keeps its author and
license metadata, which the display shows as an attribution line (required by
CC BY / CC BY-SA).

Each wallpaper also carries a tiny blurred preview (LQIP) as an inline base64 data
URI, so the display paints something instantly instead of a black screen while the
full image downloads.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import io
import json
import logging
import random
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx
from PIL import Image, ImageOps

log = logging.getLogger("lumi.wallpapers")

API = "https://commons.wikimedia.org/w/api.php"
REFRESH_S = 7 * 24 * 3600
TARGET_WIDTH = 1920
WEBP_QUALITY = 72
MAX_PER_COLLECTION = 24
BLUR_WIDTH = 24  # LQIP preview width in pixels


def _make_blur(path: Path) -> str:
    """A tiny blurred base64 WebP of a cached image, shown instantly as a placeholder."""
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((BLUR_WIDTH, BLUR_WIDTH), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "WEBP", quality=45, method=4)
        return "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:  # noqa: BLE001 - a missing blur just means no placeholder
        return ""


def _encode(data: bytes | Path, target: Path) -> tuple[int, int]:
    if isinstance(data, Path):
        data = data.read_bytes()
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "AVIF")) as image:
            if image.width * image.height > 50_000_000:
                raise ValueError("Image exceeds 50 megapixels")
            original_size = image.size
            image.thumbnail((TARGET_WIDTH, TARGET_WIDTH), Image.Resampling.LANCZOS)
            ImageOps.exif_transpose(image, in_place=True)
            output = io.BytesIO()
            if image.format == "WEBP" and image.size == original_size and len(data) < 250_000:
                output.write(data)
            else:
                image.save(output, "WEBP", quality=WEBP_QUALITY, method=6)
            size = image.size
    except (OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError("Invalid wallpaper") from exc
    temp = target.with_suffix(".tmp")
    try:
        temp.write_bytes(output.getbuffer())
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return size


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
    blur: str = ""  # inline base64 LQIP placeholder (optional)

    @property
    def public(self) -> dict:
        d = asdict(self)
        d["url"] = f"/api/wallpapers/files/{Path(self.file).stem}.webp"
        return d


class WallpaperService:
    def __init__(self, cache_dir: Path, contact: str) -> None:
        # Wikimedia's User-Agent policy requires a way to contact the operator.
        self.user_agent = f"LumiSmartDisplay/0.1 (+{contact}; self-hosted smart display) httpx/{httpx.__version__}"
        self.dir = cache_dir / "commons"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._encoder = asyncio.Lock()
        self._locks: dict[str, asyncio.Lock] = {}

    async def compress(self, data: bytes, target: Path) -> tuple[int, int]:
        async with self._encoder:
            return await asyncio.to_thread(_encode, data, target)

    async def optimized(self, source: Path, target: Path) -> Path:
        """Convert old cache entries on first display, keeping uploaded originals."""
        if target.exists():
            return target
        async with self._encoder:
            if not target.exists():
                try:
                    await asyncio.to_thread(_encode, source, target)
                except (OSError, ValueError, Image.DecompressionBombError):
                    log.warning("Could not optimize wallpaper %s", source.name)
                    return source
        return target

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
            await self._backfill_blur(collection, fetched_at, items)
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

    async def _backfill_blur(self, collection: str, fetched_at: float, items: list[Wallpaper]) -> None:
        """Add LQIP previews to images cached before this feature, once, in place."""
        missing = [w for w in items if not w.blur and (self.dir / w.file).exists()]
        if not missing:
            return
        async with self._encoder:
            for w in missing:
                w.blur = await asyncio.to_thread(_make_blur, self.dir / w.file)
            self._index_path(collection).write_text(
                json.dumps({"fetched_at": fetched_at, "items": [asdict(w) for w in items]})
            )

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
                filename = f"{collection}-{wid}.webp"
                target = self.dir / filename
                if target.exists():
                    with Image.open(target) as cached:
                        width, height = cached.size
                else:
                    try:
                        img = await client.get(url)
                        img.raise_for_status()
                        width, height = await self.compress(img.content, target)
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
                        width=width,
                        height=height,
                        file=filename,
                        blur=_make_blur(target),
                    )
                )
        if not out:
            raise RuntimeError("Wikimedia Commons returned no suitable images")
        self._index_path(collection).write_text(
            json.dumps({"fetched_at": time.time(), "items": [asdict(w) for w in out]})
        )
        return out

    async def file_path(self, filename: str) -> Path | None:
        if not re.fullmatch(r"[a-z]+-[0-9a-f]{16}\.(?:jpg|webp)", filename):
            return None
        path = self.dir / filename
        target = path.with_suffix(".webp")
        if target.exists():
            return target
        legacy = path.with_suffix(".jpg")
        return await self.optimized(legacy, target) if legacy.exists() else None
