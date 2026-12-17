"""Bridge between the local spotify-engine (librespot) and the Lumi server."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable

import httpx
import websockets

log = logging.getLogger("agent.spotify")

Emit = Callable[[dict[str, Any]], Awaitable[None]]


class SpotifyBridge:
    def __init__(self, engine_url: str, emit: Emit) -> None:
        self.url = engine_url.rstrip("/")
        self.emit = emit
        self.state: dict[str, Any] | None = None
        self.want_levels = False
        self._task: asyncio.Task | None = None
        self._ducked_from: int | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    def set_levels(self, enabled: bool) -> None:
        if enabled != self.want_levels:
            self.want_levels = enabled
            if self._task:
                self._task.cancel()
            self.start()

    async def _run(self) -> None:
        ws_url = self.url.replace("http://", "ws://").replace("https://", "wss://") + "/events"
        if self.want_levels:
            ws_url += "?levels=1"
        while True:
            try:
                async with websockets.connect(ws_url, ping_interval=20, max_size=2**20) as ws:
                    log.info("connected to spotify engine")
                    async for raw in ws:
                        msg = json.loads(raw)
                        if msg.get("type") == "state":
                            self.state = msg["state"]
                            await self.emit({"type": "spotify_state", "state": self.state})
                        elif msg.get("type") == "levels":
                            await self.emit({"type": "levels", "source": "music", "bands": msg["bands"]})
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                if self.state is not None:
                    self.state = None
                    await self.emit({"type": "spotify_state", "state": {"status": "unavailable", "connected": False,
                                                                        "error": "Spotify engine is not running"}})
                log.debug("spotify engine unavailable: %s", exc)
                await asyncio.sleep(3)

    async def control(self, action: str, **body: Any) -> Any:
        payload = {k: v for k, v in body.items() if v is not None}
        async with httpx.AsyncClient(timeout=8) as c:
            try:
                resp = await c.post(f"{self.url}/control/{action}", json=payload)
            except httpx.ConnectError as exc:
                raise RuntimeError("Spotify engine is not running on this device") from exc
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        if resp.status_code >= 400:
            raise RuntimeError(data.get("error") or f"Spotify engine error {resp.status_code}")
        return data

    async def logout(self) -> Any:
        async with httpx.AsyncClient(timeout=8) as c:
            resp = await c.post(f"{self.url}/logout")
        resp.raise_for_status()
        return resp.json()

    async def token(self, scopes: str | None = None) -> Any:
        params = {"scopes": scopes} if scopes else None
        async with httpx.AsyncClient(timeout=10) as c:
            try:
                resp = await c.get(f"{self.url}/token", params=params)
            except httpx.ConnectError as exc:
                raise RuntimeError("Spotify engine is not running on this device") from exc
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        if resp.status_code >= 400:
            raise RuntimeError(data.get("error") or f"Spotify engine error {resp.status_code}")
        return data

    # -- audio ducking ----------------------------------------------------
    @property
    def playing(self) -> bool:
        return bool(self.state and self.state.get("status") == "playing")

    async def duck(self, level_percent: int) -> None:
        if not self.playing or self._ducked_from is not None:
            return
        current = int(self.state.get("volume", 50))  # type: ignore[union-attr]
        target = max(0, min(current, round(current * level_percent / 100)))
        try:
            await self.control("volume", value=target)
            self._ducked_from = current
        except Exception as exc:  # noqa: BLE001
            log.info("duck failed: %s", exc)

    async def unduck(self) -> None:
        if self._ducked_from is None:
            return
        restore, self._ducked_from = self._ducked_from, None
        try:
            await self.control("volume", value=restore)
        except Exception as exc:  # noqa: BLE001
            log.info("unduck failed: %s", exc)
