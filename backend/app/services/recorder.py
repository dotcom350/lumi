"""Camera recordings, on the server, smart about space.

While recording is on (always, between two hours, in anti-intruder mode or while nobody is home),
ffmpeg copies each camera's stream into 5-minute MP4 pieces (the video as the camera sends it, the
sound as AAC, so a browser plays them). A finished piece is kept only when something happened in
it or in the piece before or after it, so an event comes with the minutes around it; the rest is
deleted. "Something" is a person, a vehicle or an animal seen by the detector, or unusual motion.

Kept pieces: <data>/recordings/<camera>/<YYYY-MM-DD>/<start>.mp4, with <start>.json (when, what
happened) and <start>.jpg (a frame at the first event). Pieces older than the days chosen go, and
the oldest first when the recordings pass the space limit.
"""

from __future__ import annotations

import asyncio
import calendar
import contextlib
import datetime as dt
import json
import logging
import os
import re
import shutil
import signal
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import localtime
from .cameras import CameraError, with_auth

if TYPE_CHECKING:
    from .assistant import Assistant

log = logging.getLogger("lumi.recorder")

SEGMENT_S = 300  # 5-minute pieces
CHECK_S = 10
EVENT_LABELS = {"person", "car", "truck", "bus", "motorcycle", "bicycle", "dog", "cat", "bird", "horse"}
LIVE = ".live"
NAME_RE = re.compile(r"^(\d{8}-\d{6})\.mp4$")
ID_RE = re.compile(r"^([A-Za-z0-9]{1,40})_(\d{9,11})$")
KEEP_EVENTS_S = 3 * 24 * 3600  # events are remembered this long (they only decide pieces still pending)


def _parse(name: str) -> float | None:
    m = NAME_RE.match(name)
    if not m:
        return None
    return float(calendar.timegm(time.strptime(m.group(1), "%Y%m%d-%H%M%S")))


def _minutes(hhmm: str) -> int:
    try:
        h, m = (hhmm or "0:0").split(":")
        return (int(h) % 24) * 60 + int(m) % 60
    except ValueError:
        return 0


def in_window(now: dt.datetime, start: str, end: str, days: list[int] | None) -> bool:
    """Whether a local time is inside «from start to end» (it may cross midnight; days 0 = Monday)."""
    a, b, t = _minutes(start), _minutes(end), now.hour * 60 + now.minute
    if a == b:
        inside, day = True, now.weekday()
    elif a < b:
        inside, day = a <= t < b, now.weekday()
    else:  # crosses midnight: after midnight it belongs to the day it started
        inside = t >= a or t < b
        day = now.weekday() if t >= a else (now.weekday() - 1) % 7
    return inside and (not days or day in days)


def record_args(source: str, out_dir: Path) -> list[str]:
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
    if source.startswith("rtsp"):
        args += ["-rtsp_transport", "tcp", "-timeout", "10000000"]
    args += ["-i", source, "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", "-c:a", "aac", "-b:a", "64k",
             "-f", "segment", "-segment_time", str(SEGMENT_S), "-segment_atclocktime", "1", "-reset_timestamps", "1",
             "-strftime", "1", "-segment_format", "mp4",
             "-segment_format_options", "movflags=+frag_keyframe+empty_moov+default_base_moof",
             str(out_dir / "%Y%m%d-%H%M%S.mp4")]
    return args


async def _run(args: list[str], timeout: float = 120) -> bytes:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise CameraError("ffmpeg took too long") from None
    if proc.returncode != 0:
        lines = err.decode(errors="replace").strip().splitlines()
        raise CameraError(lines[-1] if lines else "ffmpeg failed")
    return out


class Recorder:
    def __init__(self, assistant: Assistant, root: Path) -> None:
        self.a = assistant
        self.root = root
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._procs: dict[str, asyncio.subprocess.Process] = {}
        self._supervisor: asyncio.Task[None] | None = None
        self.events: dict[str, list[dict[str, Any]]] = {}
        self._last_mark: dict[str, float] = {}
        self._cleaned = 0.0
        self.reason = ""  # why it records now ("" = it doesn't)
        self.error = ""
        self._loaded = False

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if not self._supervisor:
            self._supervisor = asyncio.create_task(self._supervise())

    async def close(self) -> None:
        if self._supervisor:
            self._supervisor.cancel()
        for cid in list(self._tasks):
            await self._stop(cid)

    @property
    def recording(self) -> set[str]:
        return {cid for cid, t in self._tasks.items() if not t.done()}

    async def why(self, settings: Any) -> str:
        """Why recording is on now: always / schedule / guard / away, or "" when it isn't."""
        r = settings.recording
        if not r.enabled:
            return ""
        if r.always:
            return "always"
        if r.when_guard and settings.cameras.guard:
            return "guard"
        if r.when_away and r.away:
            return "away"
        if r.when_schedule:
            now = await localtime.now(settings, getattr(self.a, "weather", None))
            if in_window(now, r.schedule_from, r.schedule_to, r.schedule_days):
                return "schedule"
        return ""

    async def _supervise(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("recorder: %s", e)
            await asyncio.sleep(CHECK_S)

    async def tick(self) -> None:
        settings = await self.a.store.get()
        self._load_events()
        self.reason = await self.why(settings)
        cams = [c for c in settings.cameras.items if c.get("enabled", True) and c.get("protocol") != "http"]
        wanted = {c["id"] for c in cams} if self.reason else set()
        for cid in list(self._tasks):
            if cid not in wanted:
                await self._stop(cid)
        for cid in wanted:
            t = self._tasks.get(cid)
            if t is None or t.done():
                self._tasks[cid] = asyncio.create_task(self._record(cid))
        # Pieces that are done: keep them or let them go
        for cdir in self._camera_dirs():
            await self.settle(cdir.name, final=cdir.name not in self.recording)
        if time.time() - self._cleaned > 900:
            self._cleaned = time.time()
            await asyncio.to_thread(self.cleanup, settings.recording.days, settings.recording.max_gb)

    def _camera_dirs(self) -> list[Path]:
        if not self.root.exists():
            return []
        return [p for p in self.root.iterdir() if p.is_dir() and ID_RE.match(p.name + "_0000000000")]

    # ---------------------------------------------------------------- recording
    async def _record(self, camera_id: str) -> None:
        live = self.root / camera_id / LIVE
        live.mkdir(parents=True, exist_ok=True)
        backoff = 5
        while True:
            try:
                settings = await self.a.store.get()
                cam = await self.a.cameras.get(camera_id)
                stream = self.a.cameras._pick(cam, settings.recording.quality)
                user, pw = await self.a.cameras.credentials(camera_id)
                proc = await asyncio.create_subprocess_exec(
                    *record_args(with_auth(stream["uri"], user, pw), live),
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                    env={**os.environ, "TZ": "UTC"},
                )
                self._procs[camera_id] = proc
                log.info("recording %s (%s)", cam["name"], stream.get("label", ""))
                started = time.monotonic()
                _, err = await proc.communicate()
                self._procs.pop(camera_id, None)
                text = err.decode(errors="replace").replace(pw, "***") if pw else err.decode(errors="replace")
                self.error = (text.strip().splitlines() or ["the camera stopped sending"])[-1][:200]
                log.warning("recording of %s stopped: %s", cam["name"], self.error)
                backoff = 5 if time.monotonic() - started > 60 else min(backoff * 2, 120)
            except asyncio.CancelledError:
                raise
            except CameraError as e:
                self.error = str(e)
                return
            except Exception as e:  # noqa: BLE001
                self.error = type(e).__name__
                log.warning("recording %s: %s", camera_id, e)
            await asyncio.sleep(backoff)

    async def _stop(self, camera_id: str) -> None:
        task = self._tasks.pop(camera_id, None)
        proc = self._procs.pop(camera_id, None)
        if proc and proc.returncode is None:
            with contextlib.suppress(Exception):  # an interrupt: ffmpeg closes the piece properly
                proc.send_signal(signal.SIGINT)
            try:
                await asyncio.wait_for(proc.wait(), 8)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    # ---------------------------------------------------------------- events
    def _events_file(self, camera_id: str) -> Path:
        return self.root / camera_id / "events.jsonl"

    def _load_events(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        for cdir in self._camera_dirs():
            f = cdir / "events.jsonl"
            if not f.exists():
                continue
            cutoff = time.time() - KEEP_EVENTS_S
            items = []
            for line in f.read_text().splitlines():
                with contextlib.suppress(ValueError, KeyError):
                    e = json.loads(line)
                    if e["t"] >= cutoff:
                        items.append(e)
            self.events[cdir.name] = items

    def mark(self, camera_id: str, labels: list[str], kind: str = "object", at: float | None = None) -> bool:
        """Something happened on a camera (only noted while it records). Returns whether it was noted."""
        if camera_id not in self.recording:
            return False
        at = at or time.time()
        key = f"{camera_id}:{kind}:{','.join(sorted(labels))}"
        if at - self._last_mark.get(key, 0) < 10:  # once every 10 s for the same thing is enough
            return False
        self._last_mark[key] = at
        e = {"t": round(at, 1), "kind": kind, "labels": sorted(set(labels))}
        items = self.events.setdefault(camera_id, [])
        items.append(e)
        cutoff = at - KEEP_EVENTS_S
        if items and items[0]["t"] < cutoff:
            self.events[camera_id] = items = [x for x in items if x["t"] >= cutoff]
            with contextlib.suppress(OSError):
                self._events_file(camera_id).write_text("".join(json.dumps(x) + "\n" for x in items))
        else:
            with contextlib.suppress(OSError):
                self._events_file(camera_id).parent.mkdir(parents=True, exist_ok=True)
                with self._events_file(camera_id).open("a") as fh:
                    fh.write(json.dumps(e) + "\n")
        return True

    def _events_between(self, camera_id: str, a: float, b: float) -> list[dict[str, Any]]:
        return [e for e in self.events.get(camera_id, []) if a <= e["t"] < b]

    # ---------------------------------------------------------------- pieces
    async def settle(self, camera_id: str, final: bool = False) -> list[str]:
        """Decide the finished pieces of a camera: keep (with the minutes around an event) or delete."""
        live = self.root / camera_id / LIVE
        if not live.exists():
            return []
        files = sorted((p for p in live.iterdir() if _parse(p.name) is not None), key=lambda p: p.name)
        if not files:
            return []
        settings = await self.a.store.get()
        keep_all = settings.recording.keep == "all"
        now = time.time()
        kept: list[str] = []
        for i, p in enumerate(files):
            start = _parse(p.name) or 0
            is_last = i == len(files) - 1
            if is_last and not final:
                break  # still being written
            end = _parse(files[i + 1].name) if not is_last else min(start + SEGMENT_S, max(start + 1, p.stat().st_mtime))
            end = end or start + SEGMENT_S
            # Wait until the next piece is over too: an event in it keeps this one (the minutes before)
            if not final and now < end + SEGMENT_S + 30:
                continue
            if p.stat().st_size < 50_000:  # a broken start (the camera dropped): nothing to see
                p.unlink(missing_ok=True)
                continue
            inside = self._events_between(camera_id, start, end)
            around = self._events_between(camera_id, start - SEGMENT_S, end + SEGMENT_S)
            if keep_all or around:
                rid = await self._keep(camera_id, p, start, end, inside, bool(around) and not inside)
                if rid:
                    kept.append(rid)
            else:
                p.unlink(missing_ok=True)
        return kept

    async def _keep(self, camera_id: str, src: Path, start: float, end: float, events: list[dict[str, Any]], context: bool) -> str | None:
        settings = await self.a.store.get()
        tz = await localtime.zone(settings, getattr(self.a, "weather", None))
        local = dt.datetime.fromtimestamp(start, tz) if tz else dt.datetime.fromtimestamp(start).astimezone()
        day_dir = self.root / camera_id / local.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        stem = str(int(start))
        dest = day_dir / f"{stem}.mp4"
        try:  # a normal MP4 (index at the start): the browser can jump anywhere in it
            await _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(src),
                        "-c", "copy", "-movflags", "+faststart", str(dest)], timeout=180)
            src.unlink(missing_ok=True)
        except CameraError as e:
            log.warning("could not tidy a recording (%s): keeping it as it is", e)
            shutil.move(str(src), str(dest))
        duration = max(1.0, end - start)
        thumb_at = (events[0]["t"] - start) if events else min(5.0, duration / 2)
        with contextlib.suppress(CameraError):
            await _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-ss", f"{max(0.0, thumb_at):.1f}",
                        "-i", str(dest), "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "5", str(day_dir / f"{stem}.jpg")], timeout=60)
        cam = next((c for c in settings.cameras.items if c["id"] == camera_id), {})
        meta = {"id": f"{camera_id}_{stem}", "camera_id": camera_id, "camera": cam.get("name", camera_id), "start": start,
                "end": start + duration, "duration": round(duration, 1), "events": events, "context": context,
                "labels": sorted({lab for e in events for lab in e["labels"]}), "size": dest.stat().st_size}
        (day_dir / f"{stem}.json").write_text(json.dumps(meta))
        why = ", ".join(meta["labels"]) or ("minutes around an event" if context else "everything is kept")
        log.info("kept a recording of %s at %s (%s)", meta["camera"], local.strftime("%Y-%m-%d %H:%M"), why)
        return meta["id"]

    # ---------------------------------------------------------------- library
    def list(self, camera_id: str | None = None, since: float = 0, until: float = 0) -> list[dict[str, Any]]:
        out = []
        for cdir in self._camera_dirs():
            if camera_id and cdir.name != camera_id:
                continue
            for meta in cdir.glob("*/*.json"):
                if meta.parent.name == LIVE:
                    continue
                with contextlib.suppress(ValueError, OSError):
                    m = json.loads(meta.read_text())
                    if since and m["end"] < since:
                        continue
                    if until and m["start"] > until:
                        continue
                    m["thumb"] = meta.with_suffix(".jpg").exists()
                    out.append(m)
        out.sort(key=lambda m: m["start"], reverse=True)
        return out

    def _paths(self, rec_id: str) -> tuple[Path, Path, Path] | None:
        m = ID_RE.match(rec_id or "")
        if not m:
            return None
        cdir = self.root / m.group(1)
        for meta in cdir.glob(f"*/{m.group(2)}.json"):
            return meta.with_suffix(".mp4"), meta.with_suffix(".jpg"), meta
        return None

    def get(self, rec_id: str) -> dict[str, Any] | None:
        p = self._paths(rec_id)
        if not p:
            return None
        with contextlib.suppress(ValueError, OSError):
            return json.loads(p[2].read_text())
        return None

    def video(self, rec_id: str) -> Path | None:
        p = self._paths(rec_id)
        return p[0] if p and p[0].exists() else None

    def thumb(self, rec_id: str) -> Path | None:
        p = self._paths(rec_id)
        return p[1] if p and p[1].exists() else None

    def delete(self, rec_id: str) -> bool:
        p = self._paths(rec_id)
        if not p:
            return False
        for f in p:
            f.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            p[0].parent.rmdir()  # the day, when it was its last piece
        return True

    def usage(self) -> int:
        total = 0
        if self.root.exists():
            for f in self.root.rglob("*"):
                with contextlib.suppress(OSError):
                    if f.is_file():
                        total += f.stat().st_size
        return total

    def cleanup(self, days: int, max_gb: float) -> int:
        """Pieces older than `days` go; then the oldest, while over `max_gb`."""
        removed = 0
        items = sorted(self.list(), key=lambda m: m["start"])
        cutoff = time.time() - days * 86400
        for m in items:
            if m["end"] < cutoff and self.delete(m["id"]):
                removed += 1
        limit = max_gb * 1024**3
        used = self.usage()
        for m in sorted(self.list(), key=lambda m: m["start"]):
            if used <= limit:
                break
            used -= m.get("size", 0)
            if self.delete(m["id"]):
                removed += 1
        if removed:
            log.info("recordings: removed %d old pieces", removed)
        return removed

    async def clip(self, rec_id: str, at: float | None = None, seconds: float = 40) -> bytes:
        """A small MP4 around a moment (Telegram takes 50 MB at most): 640 px wide, re-encoded."""
        src = self.video(rec_id)
        meta = self.get(rec_id)
        if not src or not meta:
            raise CameraError("That recording no longer exists")
        if at is None:
            at = (meta["events"][0]["t"] - meta["start"] - 8) if meta.get("events") else 0
        at = max(0.0, min(float(at), meta["duration"] - 5))
        return await _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", f"{at:.1f}", "-i", str(src),
                           "-t", f"{seconds:.0f}", "-vf", "scale=640:-2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "30",
                           "-c:a", "aac", "-b:a", "48k", "-movflags", "+faststart+frag_keyframe+empty_moov", "-f", "mp4", "pipe:1"],
                          timeout=180)

    async def status(self) -> dict[str, Any]:
        settings = await self.a.store.get()
        reason = await self.why(settings)
        items = self.list()
        return {"recording": sorted(self.recording), "reason": reason, "error": self.error if self.recording else "",
                "count": len(items), "used_bytes": await asyncio.to_thread(self.usage),
                "free_bytes": shutil.disk_usage(self.root if self.root.exists() else self.root.parent).free,
                "oldest": items[-1]["start"] if items else None}
