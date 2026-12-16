"""Same-origin media streams for the display browser.

YouTube ("direct" playback)
    YouTube refuses most embedded videos when the embedding page is a LAN address
    (error 150), so the official player can't show them on a self-hosted display. Here
    yt-dlp resolves the separate H.264 video and AAC audio streams and downloads them
    (its own downloader asks for bounded chunks like a real player; YouTube now and then
    refuses ffmpeg's open-ended requests with 403), and ffmpeg remuxes what it receives
    through pipes (no re-encoding, ~no CPU) into one fragmented MP4 a plain <video> plays.
    The same approach as the device "native" mode (mpv + yt-dlp), but in the browser.
    Seeking restarts the stream at an offset (?t=).
    iPad/iPhone/Safari only play video they can fetch by byte ranges, which a live remux
    can't offer, so they get the same remux as HLS (their native streaming format):
    ffmpeg writes short segments to a temporary folder while the display plays them.

Radio
    Station streams are relayed so the display can analyse the audio (cross-origin
    streams can't be read by Web Audio) and so plain-http stations play on HTTPS pages.

Raw PCM (iPad/iPhone)
    iOS ignores a media element's volume, and Web Audio can't take the sound of an HLS
    video. So there the display plays the element muted (picture, clock and state) and the
    sound from a raw PCM stream (16-bit stereo at the display's rate) through Web Audio,
    where its volume can be set. ffmpeg decodes the same audio for the same start time.

Both only reach public hosts.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socket
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlparse

import httpx

log = logging.getLogger("lumi.streams")

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
RESOLVE_TTL_S = 3600  # googlevideo URLs live ~6 h
REFUSED_TTL_S = 90  # a video YouTube refused is answered from memory this long
MAX_HEIGHT = 1080
CHUNK = 64 * 1024
RADIO_UA = "LumiSmartDisplay/0.1"
HLS_ROOT = Path(tempfile.gettempdir()) / "lumi-hls"
HLS_IDLE_S = 90  # a session nobody fetched for this long is stopped and deleted
HLS_MAX_SESSIONS = 4
SEGMENT_RE = re.compile(r"^seg_\d{5}\.ts$")
INFO_ROOT = Path(tempfile.gettempdir()) / "lumi-yt"  # yt-dlp info files (format URLs) per resolve


@dataclass
class HlsSession:
    id: str  # unguessable: segment URLs are capabilities (players can't send auth headers)
    key: str
    dir: Path
    proc: asyncio.subprocess.Process
    feed: "Feed"
    touched: float = field(default_factory=time.time)
    lead: float | None = None  # the picture starts this many seconds after the sound (first keyframe)


class StreamError(RuntimeError):
    """User-facing stream problem."""


@dataclass
class Feed:
    """yt-dlp downloads feeding ffmpeg through pipes: ffmpeg reads `pipe:<fd>` inputs."""

    args: list[str]  # ffmpeg input options and stream maps
    fds: list[int]  # read ends, passed to ffmpeg (pass_fds) and closed here once it runs
    procs: list[asyncio.subprocess.Process]

    def release(self) -> None:
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError:
                pass
        self.fds = []

    async def stop(self) -> None:
        self.release()
        for p in self.procs:
            if p.returncode is None:
                p.kill()
            await p.wait()

    async def errors(self) -> str:
        out = []
        for p in self.procs:
            if p.returncode and p.stderr is not None:
                out.append((await p.stderr.read()).decode(errors="ignore").strip())
        return re.sub(r"https?://\S+", "<url>", " | ".join(x for x in out if x))[-300:]


async def open_feed(info: dict[str, Any], *, audio_only: bool = False) -> Feed:
    """Start yt-dlp on the resolved formats; ffmpeg then reads them from pipes."""
    if audio_only:  # for measuring: the caller's filter graph picks the audio
        fids, maps = [info["audio_fid"]], []
    elif info["muxed"]:
        fids, maps = [info["video_fid"]], ["-map", "0:v:0", "-map", "0:a:0"]
    else:
        fids, maps = [info["video_fid"], info["audio_fid"]], ["-map", "0:v:0", "-map", "1:a:0"]
    feed = Feed(args=[], fds=[], procs=[])
    try:
        for fid in fids:
            read, write = os.pipe()
            feed.fds.append(read)
            try:
                feed.procs.append(await asyncio.create_subprocess_exec(
                    "yt-dlp", "--load-info-json", info["info_path"], "-f", fid, "-o", "-", "--quiet", "--no-warnings",
                    "--no-part", "--no-cache-dir", "--no-progress", "--http-chunk-size", "10M", "--retries", "3",
                    stdin=asyncio.subprocess.DEVNULL, stdout=write, stderr=asyncio.subprocess.PIPE,
                ))
            finally:
                os.close(write)
            feed.args += ["-thread_queue_size", "1024", "-i", f"pipe:{read}"]
    except BaseException:
        await feed.stop()
        raise
    feed.args += maps
    return feed


def pcm_output(rate: int) -> list[str]:
    return ["-vn", "-ac", "2", "-ar", str(rate), "-f", "s16le", "pipe:1"]


async def _drain(proc: asyncio.subprocess.Process, source: AsyncIterator[bytes] | None = None) -> AsyncIterator[bytes]:
    """ffmpeg's stdout, feeding it `source` on stdin meanwhile; the process ends with the reader."""
    writer = None
    if source is not None and proc.stdin is not None:
        stdin = proc.stdin

        async def pump() -> None:
            try:
                async for chunk in source:
                    stdin.write(chunk)
                    await stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                try:
                    stdin.close()
                except Exception:  # noqa: BLE001
                    pass

        writer = asyncio.create_task(pump())
    assert proc.stdout is not None
    try:
        while True:
            chunk = await proc.stdout.read(CHUNK)
            if not chunk:
                break
            yield chunk
    finally:
        if writer:
            writer.cancel()
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


async def pcm_from(source: AsyncIterator[bytes] | None, rate: int, path: str | None = None, start_s: float = 0) -> AsyncIterator[bytes]:
    """Raw PCM decoded from a byte stream (radio) or a file (library track, from `start_s`)."""
    if path is not None:
        inputs = [*(["-ss", f"{start_s:.2f}"] if start_s > 0 else []), "-i", path]
    else:
        inputs = ["-probesize", "65536", "-analyzeduration", "500000", "-i", "pipe:0"]
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", *(["-nostdin"] if source is None else []), *inputs, *pcm_output(rate),
        stdin=asyncio.subprocess.PIPE if source is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    async for chunk in _drain(proc, source):
        yield chunk


def _seek(start: float) -> list[str]:
    # Pipes can't seek: ffmpeg drops what comes before `start` (stream copy starts at a keyframe).
    return ["-ss", f"{start:.2f}"] if start > 0 else []


class YouTubeStreams:
    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        # Videos YouTube just refused: the player, the sound and the waves all ask for them, and
        # each extraction costs seconds of CPU; they get the same answer for a while instead.
        self._refused: dict[str, tuple[float, str]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._hls: dict[str, HlsSession] = {}  # by "video@start"
        self._hls_ids: dict[str, HlsSession] = {}
        shutil.rmtree(HLS_ROOT, ignore_errors=True)
        shutil.rmtree(INFO_ROOT, ignore_errors=True)

    async def resolve(self, video_id: str) -> dict[str, Any]:
        if not VIDEO_ID_RE.match(video_id):
            raise StreamError("Invalid YouTube video id")
        hit = self._cache.get(video_id)
        if hit and time.time() - hit[0] < RESOLVE_TTL_S:
            return hit[1]
        lock = self._locks.setdefault(video_id, asyncio.Lock())
        async with lock:
            hit = self._cache.get(video_id)
            if hit and time.time() - hit[0] < RESOLVE_TTL_S:
                return hit[1]
            refused = self._refused.get(video_id)
            if refused and time.monotonic() - refused[0] < REFUSED_TTL_S:
                raise StreamError(refused[1])
            try:
                info = await asyncio.to_thread(_resolve_sync, video_id)
            except StreamError as exc:
                self._refused[video_id] = (time.monotonic(), str(exc))
                raise
            self._refused.pop(video_id, None)
            self.forget(video_id)
            self._cache[video_id] = (time.time(), info)
            return info

    def forget(self, video_id: str) -> None:
        """Drop a resolve (its URLs may have expired); the next play resolves again."""
        old = self._cache.pop(video_id, None)
        if old:
            Path(old[1]["info_path"]).unlink(missing_ok=True)

    async def stream(self, video_id: str, start_s: float = 0) -> AsyncIterator[bytes]:
        info = await self.resolve(video_id)
        feed = await open_feed(info)
        args = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            *feed.args, *_seek(max(0.0, start_s)), "-c", "copy",
            "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "pipe:1",
        ]
        try:
            proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, pass_fds=feed.fds)
        except BaseException:
            await feed.stop()
            raise
        feed.release()
        assert proc.stdout is not None
        sent = 0
        try:
            while True:
                chunk = await proc.stdout.read(CHUNK)
                if not chunk:
                    break
                sent += len(chunk)
                yield chunk
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            await feed.stop()
            if sent == 0 and proc.stderr is not None:
                err = re.sub(r"https?://\S+", "<url>", (await proc.stderr.read()).decode(errors="ignore"))[-300:]
                log.warning("youtube stream %s produced no data: %s %s", video_id, err.strip() or "client left before data", await feed.errors())
                self.forget(video_id)


    async def pcm(self, video_id: str, start_s: float, rate: int) -> AsyncIterator[bytes]:
        """The video's sound from `start_s` as raw PCM (see the module notes)."""
        info = await self.resolve(video_id)
        feed = await open_feed(info, audio_only=True)
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *feed.args, *_seek(max(0.0, start_s)),
                "-map", "0:a:0", *pcm_output(rate)]
        try:
            proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, pass_fds=feed.fds)
        except BaseException:
            await feed.stop()
            raise
        feed.release()
        try:
            async for chunk in _drain(proc):
                yield chunk
        finally:
            await feed.stop()

    # ------------------------------------------------------------------ HLS (Apple devices)
    async def hls_playlist(self, video_id: str, start_s: float = 0) -> str:
        """The (growing) playlist of a remux starting at `start_s`, once it has segments."""
        await self._hls_gc()
        key = f"{video_id}@{int(start_s)}"
        for attempt in range(HLS_ATTEMPTS):
            s = self._hls.get(key)
            if s is None:
                s = await self._hls_start(video_id, int(start_s), key)
            s.touched = time.time()
            playlist = s.dir / "index.m3u8"
            deadline = time.time() + 25 + min(60, start_s / 4)  # a later start downloads the part before it
            while True:
                text = playlist.read_text() if playlist.exists() else ""
                segments = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
                if len(segments) >= 2 or (segments and "#EXT-X-ENDLIST" in text):
                    return _rewrite_playlist(text, s.id)
                if s.proc.returncode not in (None, 0) or (s.proc.returncode == 0 and not segments):
                    break  # failed: the stream URLs may have expired
                if time.time() > deadline:
                    raise StreamError("The video is taking too long to start")
                await asyncio.sleep(0.25)
            err = ""
            if s.proc.stderr is not None:
                err = re.sub(r"https?://\S+", "<url>", (await s.proc.stderr.read()).decode(errors="ignore"))[-200:]
            await s.feed.stop()
            log.warning("youtube hls %s failed (attempt %d): %s %s", video_id, attempt + 1, err.strip(), await s.feed.errors())
            await self._hls_drop(s)
            self.forget(video_id)
        raise StreamError("YouTube stopped sending this video")

    async def hls_lead(self, video_id: str, start_s: float = 0) -> float | None:
        """How much later than the sound the picture of a running HLS remux starts: the copy
        starts the video at the first keyframe after the start, the audio right at it."""
        s = self._hls.get(f"{video_id}@{int(start_s)}")
        if s is None:
            return None
        if s.lead is None:
            first = s.dir / "seg_00000.ts"
            if not first.is_file():
                return None
            proc = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time", "-of", "json", str(first),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await proc.communicate()
            try:
                starts = {x["codec_type"]: float(x["start_time"]) for x in json.loads(out or b"{}").get("streams", []) if "start_time" in x}
                s.lead = round(max(0.0, starts["video"] - starts["audio"]), 3)
            except (KeyError, ValueError):
                return None
        return s.lead

    def hls_file(self, session_id: str, name: str) -> Path | None:
        s = self._hls_ids.get(session_id)
        if not s or not SEGMENT_RE.match(name):
            return None
        s.touched = time.time()
        path = s.dir / name
        return path if path.is_file() else None

    async def _hls_start(self, video_id: str, start: int, key: str) -> HlsSession:
        info = await self.resolve(video_id)
        while len(self._hls) >= HLS_MAX_SESSIONS:
            await self._hls_drop(min(self._hls.values(), key=lambda x: x.touched))
        sid = secrets.token_hex(16)
        folder = HLS_ROOT / sid
        folder.mkdir(parents=True, exist_ok=True)
        feed = await open_feed(info)
        args = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            *feed.args, *_seek(float(start)), "-c", "copy", "-max_muxing_queue_size", "1024",
            "-f", "hls", "-hls_time", "4", "-hls_list_size", "0", "-hls_playlist_type", "event",
            "-hls_flags", "independent_segments+temp_file", "-hls_segment_type", "mpegts",
            "-hls_segment_filename", str(folder / "seg_%05d.ts"), str(folder / "index.m3u8"),
        ]
        try:
            proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, pass_fds=feed.fds)
        except BaseException:
            await feed.stop()
            raise
        feed.release()
        s = HlsSession(id=sid, key=key, dir=folder, proc=proc, feed=feed)
        self._hls[key] = s
        self._hls_ids[sid] = s
        return s

    async def _hls_drop(self, s: HlsSession) -> None:
        self._hls.pop(s.key, None)
        self._hls_ids.pop(s.id, None)
        if s.proc.returncode is None:
            s.proc.kill()
            await s.proc.wait()
        await s.feed.stop()
        shutil.rmtree(s.dir, ignore_errors=True)

    async def _hls_gc(self) -> None:
        cutoff = time.time() - HLS_IDLE_S
        for s in [x for x in self._hls.values() if x.touched < cutoff]:
            await self._hls_drop(s)

    async def close(self) -> None:
        for s in list(self._hls.values()):
            await self._hls_drop(s)


def _rewrite_playlist(text: str, session_id: str) -> str:
    """Absolute segment URLs (capabilities) and start at the beginning, not the live edge."""
    out: list[str] = []
    for line in text.splitlines():
        if line and not line.startswith("#"):
            line = f"/api/hls/{session_id}/{line}"
        out.append(line)
        if line == "#EXTM3U":
            out.append("#EXT-X-START:TIME-OFFSET=0")
    return "\n".join(out) + "\n"


HLS_ATTEMPTS = 3
# Extraction rounds: yt-dlp's default clients (best quality), then the android_vr
# client's 360p MP4 when the first offers nothing playable.
RESOLVE_ROUNDS: tuple[list[str] | None, ...] = (None, ["android_vr"])


def _resolve_sync(video_id: str) -> dict[str, Any]:
    from yt_dlp import YoutubeDL

    last: StreamError | None = None
    for clients in RESOLVE_ROUNDS:
        opts: dict[str, Any] = {"quiet": True, "no_warnings": True, "skip_download": True, "format": "all", "ignore_no_formats_error": True}
        if clients:
            opts["extractor_args"] = {"youtube": {"player_client": clients}}
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
                picked = _pick_streams(info)
                INFO_ROOT.mkdir(parents=True, exist_ok=True)
                path = INFO_ROOT / f"{video_id}-{secrets.token_hex(4)}.json"
                path.write_text(json.dumps(ydl.sanitize_info(info)))
                return {**picked, "info_path": str(path)}
        except StreamError as exc:
            log.info("youtube %s: %s (clients %s)", video_id, exc, clients or "default")
            last = exc
        except Exception as exc:  # noqa: BLE001 - yt-dlp raises many types
            raise StreamError(f"YouTube refused this video: {str(exc)[:160]}") from exc
    raise last or StreamError("No playable stream for this video")


def _pick_streams(info: dict[str, Any]) -> dict[str, Any]:
    fmts = [f for f in info.get("formats") or [] if f.get("url") and f.get("protocol") in ("https", "http")]
    videos = sorted((f for f in fmts if f.get("acodec") == "none" and str(f.get("vcodec", "")).startswith("avc1")
                     and (f.get("height") or 0) <= MAX_HEIGHT), key=lambda f: ((f.get("height") or 0), f.get("tbr") or 0), reverse=True)
    audios = sorted((f for f in fmts if f.get("vcodec") == "none" and f.get("ext") == "m4a"), key=lambda f: f.get("abr") or 0, reverse=True)
    # A single progressive MP4 with both tracks: lower quality, the fallback.
    both = sorted((f for f in fmts if f.get("ext") == "mp4" and str(f.get("vcodec", "")).startswith("avc1")
                   and str(f.get("acodec", "none")) not in ("none", "")), key=lambda f: ((f.get("height") or 0), f.get("tbr") or 0), reverse=True)
    if videos and audios:
        video, audio, muxed = videos[0], audios[0], False
    elif both:
        video = audio = both[0]
        muxed = True
    else:
        raise StreamError("No playable stream for this video")
    return {
        "video_fid": video["format_id"],
        "audio_fid": audio["format_id"],
        "muxed": muxed,
        "duration": info.get("duration"),
        "title": info.get("title"),
        "height": video.get("height"),
    }


# ---------------------------------------------------------------------- radio relay
async def public_host(host: str) -> None:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise StreamError("Unknown host") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise StreamError("Host not allowed")


async def open_radio(url: str) -> tuple[httpx.AsyncClient, httpx.Response]:
    """Open a station stream (following up to 3 redirects, each to a public host)."""
    client = httpx.AsyncClient(timeout=httpx.Timeout(15, read=60), headers={"User-Agent": RADIO_UA}, follow_redirects=False)
    try:
        for _ in range(4):
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise StreamError("Only http(s) streams are allowed")
            await public_host(parsed.hostname)
            resp = await client.send(client.build_request("GET", url), stream=True)
            if resp.is_redirect and resp.headers.get("location"):
                await resp.aclose()
                url = str(resp.next_request.url) if resp.next_request else resp.headers["location"]
                continue
            if resp.status_code != 200:
                await resp.aclose()
                raise StreamError(f"Station answered HTTP {resp.status_code}")
            return client, resp
        raise StreamError("Too many redirects")
    except BaseException:
        await client.aclose()
        raise
