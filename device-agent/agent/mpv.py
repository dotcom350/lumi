"""Native video playback with mpv + yt-dlp, controlled over mpv's JSON IPC socket.

State reported to the server comes from mpv property observers (pause, time-pos,
duration, volume), never from a local timer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tempfile
import time
from typing import Any, Awaitable, Callable

log = logging.getLogger("agent.mpv")

Emit = Callable[[dict[str, Any]], Awaitable[None]]
OBSERVED = ["pause", "time-pos", "duration", "volume", "media-title", "paused-for-cache"]


class MpvPlayer:
    def __init__(self, binary: str, emit: Emit) -> None:
        self.binary = binary
        self.emit = emit
        self.proc: asyncio.subprocess.Process | None = None
        self.sock_path = os.path.join(tempfile.gettempdir(), f"lumi-mpv-{os.getpid()}.sock")
        self.writer: asyncio.StreamWriter | None = None
        self.meta: dict[str, Any] = {}
        self.props: dict[str, Any] = {}
        self.volume = 70
        self._req = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._last_emit = 0.0
        self._ducked_from: float | None = None

    @property
    def available(self) -> bool:
        return shutil.which(self.binary) is not None and shutil.which("yt-dlp") is not None

    @property
    def active(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def play(self, url: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.available:
            raise RuntimeError("mpv and yt-dlp must be installed on the device for native video")
        await self.stop(report=False)
        self.meta = meta or {}
        self.props = {}
        if os.path.exists(self.sock_path):
            os.unlink(self.sock_path)
        self.proc = await asyncio.create_subprocess_exec(
            self.binary, url,
            f"--input-ipc-server={self.sock_path}",
            "--fs", "--no-terminal", "--force-window=immediate", "--keep-open=no",
            "--ytdl-format=bestvideo[height<=?1080]+bestaudio/best",
            f"--volume={self.volume}", "--osc=no", "--cursor-autohide=always",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        for _ in range(50):
            if os.path.exists(self.sock_path):
                break
            await asyncio.sleep(0.1)
        else:
            await self.stop(report=False)
            raise RuntimeError("mpv did not start")
        reader, self.writer = await asyncio.open_unix_connection(self.sock_path)
        asyncio.create_task(self._read(reader))
        asyncio.create_task(self._wait_exit(self.proc))
        for i, prop in enumerate(OBSERVED, start=1):
            await self._send({"command": ["observe_property", i, prop]})
        return {"ok": True}

    async def _wait_exit(self, proc: asyncio.subprocess.Process) -> None:
        _, err = await proc.communicate()
        if proc is not self.proc:
            return
        code = proc.returncode
        self.proc, self.writer = None, None
        if code not in (0, 4, None):  # 4 = quit by user command
            tail = (err or b"").decode(errors="ignore").strip().splitlines()[-1:] or [""]
            log.warning("mpv exited with %s: %s", code, tail[0])
            await self.emit({"type": "mpv_state", "state": None})
            await self.emit({"type": "assistant_state", "state": "error", "message": "Video unavailable"})
        else:
            await self.emit({"type": "mpv_state", "state": None})

    async def _read(self, reader: asyncio.StreamReader) -> None:
        while True:
            line = await reader.readline()
            if not line:
                return
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("event") == "property-change":
                self.props[msg["name"]] = msg.get("data")
                await self._report()
            elif "request_id" in msg:
                fut = self._pending.pop(msg["request_id"], None)
                if fut and not fut.done():
                    fut.set_result(msg)

    async def _report(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_emit < 0.5:
            return
        self._last_emit = now
        await self.emit({"type": "mpv_state", "state": self.snapshot()})

    def snapshot(self) -> dict[str, Any]:
        p = self.props
        return {
            "provider": "youtube",
            "status": "loading" if p.get("paused-for-cache") or p.get("time-pos") is None else ("paused" if p.get("pause") else "playing"),
            "title": self.meta.get("title") or p.get("media-title"),
            "channel": self.meta.get("channel") or self.meta.get("subtitle"),
            "artwork": self.meta.get("artwork"),
            "position_ms": int((p.get("time-pos") or 0) * 1000),
            "position_ts": int(time.time() * 1000),
            "duration_ms": int((p.get("duration") or 0) * 1000),
            "volume": round(p.get("volume") or self.volume),
        }

    async def _send(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.writer:
            raise RuntimeError("No video is playing")
        self._req += 1
        payload["request_id"] = self._req
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[self._req] = fut
        self.writer.write((json.dumps(payload) + "\n").encode())
        await self.writer.drain()
        res = await asyncio.wait_for(fut, 5)
        if res.get("error") not in (None, "success"):
            raise RuntimeError(f"mpv: {res['error']}")
        return res

    async def control(self, action: str, value: Any = None) -> dict[str, Any]:
        if action == "stop":
            await self.stop()
            return {"ok": True}
        if not self.active:
            raise RuntimeError("No video is playing")
        if action == "play":
            await self._send({"command": ["set_property", "pause", False]})
        elif action == "pause":
            await self._send({"command": ["set_property", "pause", True]})
        elif action == "toggle":
            await self._send({"command": ["cycle", "pause"]})
        elif action == "seek":
            await self._send({"command": ["seek", float(value) / 1000.0, "absolute"]})
        elif action == "volume":
            self.volume = max(0, min(100, int(float(value))))
            await self._send({"command": ["set_property", "volume", self.volume]})
        elif action in ("next", "previous"):
            await self._send({"command": ["playlist-next" if action == "next" else "playlist-prev", "force"]})
        else:
            raise RuntimeError(f"{action} is not supported for video")
        await self._report(force=True)
        return {"ok": True}

    async def stop(self, report: bool = True) -> None:
        proc = self.proc
        self.proc, self.writer = None, None
        if proc and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                proc.kill()
        if report:
            await self.emit({"type": "mpv_state", "state": None})

    async def duck(self, level_percent: int) -> None:
        if self.active and self._ducked_from is None and not self.props.get("pause"):
            self._ducked_from = self.props.get("volume") or self.volume
            try:
                await self._send({"command": ["set_property", "volume", self._ducked_from * level_percent / 100]})
            except Exception:  # noqa: BLE001
                self._ducked_from = None

    async def unduck(self) -> None:
        if self._ducked_from is not None:
            vol, self._ducked_from = self._ducked_from, None
            try:
                await self._send({"command": ["set_property", "volume", vol]})
            except Exception:  # noqa: BLE001
                pass
