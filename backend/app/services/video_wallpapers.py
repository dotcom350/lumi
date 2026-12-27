"""Video wallpapers: silent loops kept on the server.

A YouTube link is downloaded once (video only, H.264 up to 1080p, the first 10 minutes
at most) and remuxed with ffmpeg into a silent MP4 with the index at the start, so every
display plays it from the server as a muted loop. A video file can be uploaded too.
Each video gets a JPEG frame for previews and the display's contrast.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger("lumi.video_wallpapers")

MAX_SECONDS = 600  # longer videos keep only their first 10 minutes
MAX_HEIGHT = 1080
DOWNLOAD_TIMEOUT_S = 900
ID_RE = re.compile(r"^[a-f0-9]{12}$")
YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YT_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.|m\.|music\.)?(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/|v/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)
RESOLVE_ROUNDS: tuple[tuple[str, ...], ...] = ((), (), ("--extractor-args", "youtube:player_client=android_vr"))
RETRY_PAUSE_S = 5.0
FORMAT = f"bv*[vcodec^=avc1][height<={MAX_HEIGHT}]/bv*[height<={MAX_HEIGHT}]/b[height<={MAX_HEIGHT}]/b"


class VideoError(Exception):
    pass


def youtube_id(text: str) -> str | None:
    """The 11-character id of a YouTube link (or of a bare id)."""
    text = text.strip()
    if YT_ID_RE.match(text):
        return text
    m = YT_URL_RE.match(text)
    return m.group(1) if m else None


async def _run(*args: str, timeout: float) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise VideoError("Took too long") from None
    return proc.returncode or 0, out, err


async def probe(path: Path) -> dict[str, Any]:
    code, out, _ = await _run(
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name,width,height:format=duration",
        "-of", "json", str(path), timeout=30,
    )
    if code != 0:
        raise VideoError("Not a video")
    data = json.loads(out or b"{}")
    streams = data.get("streams") or []
    if not streams:
        raise VideoError("Not a video")
    s = streams[0]
    try:
        duration = float((data.get("format") or {}).get("duration") or 0)
    except ValueError:
        duration = 0.0
    return {"codec": s.get("codec_name"), "width": s.get("width"), "height": s.get("height"), "duration": duration}


async def finish(source: Path, out: Path, thumb: Path) -> dict[str, Any]:
    """A silent, web-ready MP4 (H.264 copied when it already is, else encoded) and its frame."""
    info = await probe(source)
    copy = info["codec"] == "h264" and (info["height"] or 0) <= MAX_HEIGHT
    video = ["-c:v", "copy"] if copy else [
        "-vf", f"scale=-2:'min({MAX_HEIGHT},ih)'", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
    ]
    tmp = out.with_suffix(".tmp.mp4")
    code, _, err = await _run(
        "ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-i", str(source), "-t", str(MAX_SECONDS), "-map", "0:v:0", "-an", *video,
        "-movflags", "+faststart", str(tmp), timeout=DOWNLOAD_TIMEOUT_S,
    )
    if code != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise VideoError(f"Could not convert the video: {err.decode(errors='replace')[-160:]}")
    tmp.replace(out)
    at = min(1.0, max(0.0, (info["duration"] or 0) / 2))
    await _run("ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", str(out), "-frames:v", "1",
               "-vf", "scale=960:-2", "-q:v", "4", str(thumb), timeout=60)
    final = await probe(out)
    return {"duration": round(min(final["duration"] or info["duration"] or 0, MAX_SECONDS), 2), "width": final["width"], "height": final["height"]}


class VideoWallpapers:
    def __init__(self, db: Any, root: Path) -> None:
        self.db = db
        self.root = root
        self.jobs: dict[str, dict[str, Any]] = {}  # downloads in progress or failed
        self._tasks: set[asyncio.Task] = set()

    def video_path(self, vid: str) -> Path | None:
        if not ID_RE.match(vid):
            return None
        p = self.root / f"{vid}.mp4"
        return p if p.exists() else None

    def thumb_path(self, vid: str) -> Path | None:
        if not ID_RE.match(vid):
            return None
        p = self.root / f"{vid}.jpg"
        return p if p.exists() else None

    async def list(self) -> list[dict[str, Any]]:
        rows = await self.db.fetchall("SELECT * FROM video_wallpapers ORDER BY created_at DESC")
        done = [
            {
                "id": r["id"], "title": r["title"], "source": r["source"], "duration": r["duration_s"], "status": "ready",
                "url": f"/api/wallpapers/videos/{r['id']}.mp4", "thumb": f"/api/wallpapers/videos/{r['id']}.jpg",
            }
            for r in rows
        ]
        pending = [dict(j) for j in self.jobs.values()]
        return pending + done

    def add_youtube(self, link: str) -> dict[str, Any]:
        yt = youtube_id(link)
        if not yt:
            raise VideoError("That is not a YouTube link")
        for j in self.jobs.values():
            if j["source"] == f"youtube:{yt}" and j["status"] == "downloading":
                return j
        vid = uuid.uuid4().hex[:12]
        job = {"id": vid, "title": "YouTube video", "source": f"youtube:{yt}", "status": "downloading", "error": None, "started": time.time()}
        self.jobs[vid] = job
        self._spawn(self._youtube(vid, yt))
        return job

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _youtube(self, vid: str, yt: str) -> None:
        job = self.jobs[vid]
        work = self.root / f".{vid}"
        try:
            work.mkdir(parents=True, exist_ok=True)
            url = f"https://www.youtube.com/watch?v={yt}"
            meta = await self._resolve(url)
            job["title"] = (meta.get("title") or job["title"])[:200]
            (work / "info.json").write_text(json.dumps(meta))
            args = ["yt-dlp", "--load-info-json", str(work / "info.json"), "-f", FORMAT, "-o", str(work / "source.%(ext)s"),
                    "--quiet", "--no-warnings", "--no-progress", "--no-cache-dir", "--retries", "3", "--http-chunk-size", "10M"]
            if (meta.get("duration") or 0) > MAX_SECONDS:
                args += ["--download-sections", f"*0-{MAX_SECONDS}"]
            code, _, err = await _run(*args, timeout=DOWNLOAD_TIMEOUT_S)
            sources = [p for p in work.glob("source.*") if p.suffix not in (".part", ".ytdl", ".json")]
            if code != 0 or not sources:
                raise VideoError(f"The download failed: {err.decode(errors='replace').strip()[-160:]}")
            job["status"] = "processing"
            done = await finish(sources[0], self.root / f"{vid}.mp4", self.root / f"{vid}.jpg")
            await self._save(vid, job["title"], job["source"], done["duration"])
            self.jobs.pop(vid, None)
            log.info("video wallpaper %s ready (%s, %.0f s)", vid, job["title"], done["duration"])
        except Exception as exc:  # noqa: BLE001 - report every failure to the admin page
            log.warning("video wallpaper %s failed: %s", vid, exc)
            job.update(status="error", error=str(exc)[:240] if isinstance(exc, VideoError) else "The download failed")
            (self.root / f"{vid}.mp4").unlink(missing_ok=True)
            (self.root / f"{vid}.jpg").unlink(missing_ok=True)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    async def _resolve(self, url: str) -> dict[str, Any]:
        """The video's details. YouTube now and then answers "confirm you're not a bot":
        ask again after a pause, then with the android_vr client (lower quality)."""
        err = b""
        for i, extra in enumerate(RESOLVE_ROUNDS):
            if i:
                await asyncio.sleep(RETRY_PAUSE_S)
            code, out, err = await _run("yt-dlp", "-J", "--no-playlist", "--no-warnings", "--no-cache-dir", *extra, url, timeout=120)
            if code == 0:
                return json.loads(out)
            log.info("youtube %s refused (round %d): %s", url, i + 1, err.decode(errors="replace").strip()[-160:])
        raise VideoError(f"YouTube refused this video: {err.decode(errors='replace').strip()[-160:]}")

    async def add_file(self, source: Path, title: str) -> dict[str, Any]:
        vid = uuid.uuid4().hex[:12]
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            done = await finish(source, self.root / f"{vid}.mp4", self.root / f"{vid}.jpg")
        except Exception:
            (self.root / f"{vid}.mp4").unlink(missing_ok=True)
            (self.root / f"{vid}.jpg").unlink(missing_ok=True)
            raise
        await self._save(vid, title[:200] or "Video", "upload", done["duration"])
        return {"id": vid, "title": title, "status": "ready"}

    async def _save(self, vid: str, title: str, source: str, duration: float) -> None:
        await self.db.execute(
            "INSERT INTO video_wallpapers(id, title, source, duration_s, created_at) VALUES(?,?,?,?,?)",
            (vid, title, source, duration, time.time()),
        )

    async def delete(self, vid: str) -> bool:
        if vid in self.jobs and self.jobs[vid]["status"] == "error":
            self.jobs.pop(vid)
            return True
        if not ID_RE.match(vid):
            return False
        row = await self.db.fetchone("SELECT id FROM video_wallpapers WHERE id = ?", (vid,))
        if not row:
            return False
        await self.db.execute("DELETE FROM video_wallpapers WHERE id = ?", (vid,))
        (self.root / f"{vid}.mp4").unlink(missing_ok=True)
        (self.root / f"{vid}.jpg").unlink(missing_ok=True)
        return True

    async def close(self) -> None:
        for t in list(self._tasks):
            t.cancel()
