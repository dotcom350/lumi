"""Real sound levels for the display's waves, computed from the actual audio.

Browsers can only analyse audio they are allowed to read, and iPad/iPhone (WebKit)
can't analyse HLS video at all (and analysing a stream there risks silencing it). So
the server measures the music itself and the display draws it in sync with the
playback position:

* tracks (YouTube, library): the song is measured once, progressively (ffmpeg decodes
  it much faster than real time), and served as a level track indexed by time;
* live radio: the relay feeds the same bytes it sends to the display into ffmpeg,
  and the display reads the levels for its own position in the stream.

Levels are the energy of 8 octave bands (63 Hz … 6.5 kHz), 20 frames per second,
one byte per band, normalised per band so quiet and loud passages both move.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import math
import struct
import time
from array import array
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

log = logging.getLogger("lumi.levels")

FPS = 20
CENTERS = (63, 125, 250, 500, 1000, 2000, 3800, 6500)
BANDS = len(CENTERS)
RANGE_DB = 20.0  # shown dynamic range below each band's loud level: the beat shows in every band
FRAME = 4 * BANDS  # f32 per band
TRACK_CACHE = 24
LIVE_KEEP_S = 600


def _graph() -> str:
    split = "".join(f"[s{i}]" for i in range(BANDS))
    parts = [f"[0:a]aformat=sample_fmts=fltp:channel_layouts=mono,aresample=16000,asplit={BANDS}{split}"]
    for i, hz in enumerate(CENTERS):
        # band energy: square, smooth (no ringing below zero), decimate to 20 per second
        parts.append(
            f"[s{i}]bandpass=f={hz}:width_type=o:w=1,aeval=val(0)*val(0),lowpass=f=6,aresample=200,"
            f"lowpass=f=6:poles=1,aresample={FPS}:filter_size=4:linear_interp=1,"
            f"aformat=sample_fmts=flt:sample_rates={FPS}:channel_layouts=mono[b{i}]"
        )
    parts.append("".join(f"[b{i}]" for i in range(BANDS)) + f"amerge=inputs={BANDS}[out]")
    return ";".join(parts)


def _ffmpeg_args(source: list[str]) -> list[str]:
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *source, "-vn",
            "-filter_complex", _graph(), "-map", "[out]", "-f", "f32le", "pipe:1"]


def _db(energy: float) -> float:
    return 10 * math.log10(max(energy, 1e-10))


BLOCK = 20 * FPS  # frames normalised together (20 s)
CONTEXT = 60 * FPS  # ... against the loud level of the minute before and after them


def _normalise(dbs: array, a: int, b: int, w0: int, w1: int) -> bytes:
    """Frames a..b (dB per band) -> one byte per band, relative to each band's loud level
    (95th percentile) over frames w0..w1 around them."""
    out = bytearray((b - a) * BANDS)
    for band in range(BANDS):
        window = sorted(dbs[k * BANDS + band] for k in range(w0, w1))
        loud = window[min(len(window) - 1, int(len(window) * 0.95))]
        floor = loud - RANGE_DB
        for k in range(a, b):
            out[(k - a) * BANDS + band] = max(0, min(255, round((dbs[k * BANDS + band] - floor) / RANGE_DB * 255)))
    return bytes(out)


Source = tuple[list[str], tuple[int, ...], Callable[[], Awaitable[None]]]


@dataclass
class TrackJob:
    data: bytearray = field(default_factory=bytearray)
    done: bool = False
    error: str | None = None
    grew: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    used: float = field(default_factory=time.time)

    @property
    def frames(self) -> int:
        return len(self.data) // BANDS


class LevelTracks:
    """Level tracks of songs and videos, measured progressively (ffmpeg runs far faster
    than playback, so even an hour-long mix has levels within seconds) and kept for the
    latest few."""

    def __init__(self) -> None:
        self._jobs: OrderedDict[str, TrackJob] = OrderedDict()

    async def read(self, key: str, start: int, open_source: Callable[[], Awaitable[Source]], wait: float = 15) -> dict[str, Any]:
        """Levels from frame `start` on, as far as measured. Starts measuring on first use."""
        job = self._jobs.get(key)
        if job is None or job.error:
            job = TrackJob()
            self._jobs[key] = job
            job.task = asyncio.create_task(self._measure(key, job, open_source))
            self._trim()
        self._jobs.move_to_end(key)
        job.used = time.time()
        deadline = time.monotonic() + wait
        # Answer once there is something new to give (or it's finished / failed).
        while not job.done and job.frames <= start and time.monotonic() < deadline:
            job.grew.clear()
            try:
                await asyncio.wait_for(job.grew.wait(), deadline - time.monotonic())
            except asyncio.TimeoutError:
                break
        if job.error and not job.frames:
            raise RuntimeError(job.error)
        start = min(max(0, start), job.frames)
        chunk = bytes(job.data[start * BANDS:])
        return {"fps": FPS, "bands": BANDS, "start": start, "frames": job.frames, "done": job.done,
                "data": base64.b64encode(chunk).decode()}

    async def _measure(self, key: str, job: TrackJob, open_source: Callable[[], Awaitable[Source]]) -> None:
        cleanup: Callable[[], Awaitable[None]] | None = None
        proc: asyncio.subprocess.Process | None = None
        try:
            args, fds, cleanup = await open_source()
            proc = await asyncio.create_subprocess_exec(*_ffmpeg_args(args), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, pass_fds=fds)
            assert proc.stdout is not None and proc.stderr is not None
            dbs = array("f")  # measured so far, dB per band, frame after frame
            while True:
                try:
                    raw = await proc.stdout.readexactly(BLOCK * FRAME)
                except asyncio.IncompleteReadError as exc:
                    raw = exc.partial[: len(exc.partial) // FRAME * FRAME]
                dbs.extend(_db(e) for e in struct.unpack(f"{len(raw) // 4}f", raw))
                finished = len(raw) < BLOCK * FRAME
                measured = len(dbs) // BANDS
                # Publish each block once the minute after it is measured (or at the end).
                while job.frames < measured and (finished or job.frames + BLOCK + CONTEXT <= measured):
                    a = job.frames
                    b = min(measured, a + BLOCK)
                    job.data += _normalise(dbs, a, b, max(0, a - CONTEXT), min(measured, b + CONTEXT))
                    job.grew.set()
                if finished:
                    break
            await proc.wait()
            if not job.frames:
                err = (await proc.stderr.read()).decode(errors="ignore")[-200:]
                job.error = f"Could not measure the audio: {err.strip() or 'no audio'}"
        except asyncio.CancelledError:
            job.error = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001 - reported to the display, which retries
            job.error = str(exc) or "Could not measure the audio"
            log.info("levels %s failed: %s", key, job.error)
        finally:
            job.done = True
            job.grew.set()
            if proc and proc.returncode is None:
                proc.kill()
                await proc.wait()
            if cleanup:
                await cleanup()

    def _trim(self) -> None:
        while len(self._jobs) > TRACK_CACHE:
            _, old = self._jobs.popitem(last=False)
            if old.task and not old.task.done():
                old.task.cancel()

    async def close(self) -> None:
        for job in self._jobs.values():
            if job.task and not job.task.done():
                job.task.cancel()


@dataclass
class LiveSession:
    proc: asyncio.subprocess.Process
    frames: bytearray = field(default_factory=bytearray)
    base: int = 0  # index of the first frame kept
    ref: list[float] = field(default_factory=lambda: [-30.0] * BANDS)
    touched: float = field(default_factory=time.time)
    reader: asyncio.Task | None = None
    closed: bool = False

    @property
    def end(self) -> int:
        return self.base + len(self.frames) // BANDS


class LiveLevels:
    """Levels of relayed radio streams, keyed by the id the display put in the stream URL."""

    def __init__(self) -> None:
        self.sessions: dict[str, LiveSession] = {}

    async def open(self, rid: str) -> LiveSession | None:
        self._gc()
        try:
            proc = await asyncio.create_subprocess_exec(
                *_ffmpeg_args(["-probesize", "65536", "-analyzeduration", "500000", "-i", "pipe:0"]),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as exc:
            log.info("live levels unavailable: %s", exc)
            return None
        session = LiveSession(proc=proc)
        session.reader = asyncio.create_task(self._read(session))
        old = self.sessions.pop(rid, None)
        if old:
            await self.close_session(old)
        self.sessions[rid] = session
        return session

    async def _read(self, s: LiveSession) -> None:
        assert s.proc.stdout is not None
        try:
            while True:
                raw = await s.proc.stdout.readexactly(FRAME)
                energies = struct.unpack(f"{BANDS}f", raw)
                for b, e in enumerate(energies):
                    d = _db(e)
                    # Running loud level: jumps up at once, relaxes ~1 dB per second.
                    s.ref[b] = d if d > s.ref[b] else s.ref[b] - 1.0 / FPS
                    floor = s.ref[b] - RANGE_DB
                    s.frames.append(max(0, min(255, round((d - floor) / RANGE_DB * 255))))
                extra = len(s.frames) // BANDS - LIVE_KEEP_S * FPS
                if extra > 0:
                    del s.frames[: extra * BANDS]
                    s.base += extra
        except (asyncio.IncompleteReadError, asyncio.CancelledError):
            pass

    async def feed(self, s: LiveSession, chunk: bytes) -> None:
        """Hand the decoder what was sent to the display. Never holds up the stream."""
        if s.closed or s.proc.stdin is None or s.proc.returncode is not None:
            return
        try:
            s.proc.stdin.write(chunk)
            await asyncio.wait_for(s.proc.stdin.drain(), 0.2)
        except (asyncio.TimeoutError, BrokenPipeError, ConnectionResetError):
            pass

    def read(self, rid: str, start: int) -> dict[str, Any] | None:
        s = self.sessions.get(rid)
        if not s:
            return None
        s.touched = time.time()
        start = max(start, s.base)
        chunk = bytes(s.frames[(start - s.base) * BANDS:])
        return {"fps": FPS, "bands": BANDS, "start": start, "data": base64.b64encode(chunk).decode()}

    async def close(self, rid: str, session: LiveSession) -> None:
        if self.sessions.get(rid) is session:
            # Keep the levels readable a little longer (the display is still playing its buffer).
            session.touched = time.time()
        await self.close_session(session, keep=True)

    async def close_session(self, s: LiveSession, keep: bool = False) -> None:
        if s.closed:
            return
        s.closed = True
        try:
            if s.proc.stdin:
                s.proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            await asyncio.wait_for(s.proc.wait(), 3)
        except asyncio.TimeoutError:
            s.proc.kill()
            await s.proc.wait()
        if not keep and s.reader:
            s.reader.cancel()

    def _gc(self) -> None:
        cutoff = time.time() - 120
        for rid, s in list(self.sessions.items()):
            if s.closed and s.touched < cutoff:
                self.sessions.pop(rid, None)
