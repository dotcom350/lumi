"""Device registry and real-time fan-out.

Every physical device has:
  * zero or one *agent* connection (device-agent: mic, speaker, librespot, mpv)
  * zero or more *display* connections (the smart-display web UI)

The hub tracks per-device live state (media, assistant) and routes RPC calls to
agents. All state that matters across restarts lives in SQLite; the live state
here is rebuilt from agent/display reports after reconnects.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from ..db import Database, dumps, loads
from ..models import DeviceConfig, DeviceOut
from ..security import new_token, token_hash

log = logging.getLogger("lumi.hub")

PAIRING_TTL_S = 600
# What a display was playing is offered back to it after a reload/reboot for this long.
RESUME_MAX_AGE_S = 12 * 3600
RESUME_SAVE_EVERY_S = 10
BROWSER_PROVIDERS = ("youtube", "radio", "local")


class AgentUnavailable(RuntimeError):
    pass


class AgentError(RuntimeError):
    pass


@dataclass
class DisplayConn:
    ws: WebSocket
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    connected_at: float = field(default_factory=time.time)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class LiveDevice:
    id: str
    agent: WebSocket | None = None
    agent_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    agent_capabilities: dict[str, Any] = field(default_factory=dict)
    displays: list[DisplayConn] = field(default_factory=list)
    pending: dict[str, asyncio.Future] = field(default_factory=dict)
    # Provider states as last reported by their real source.
    spotify: dict[str, Any] | None = None
    browser_player: dict[str, Any] | None = None  # youtube-embed / radio / local played by display
    mpv: dict[str, Any] | None = None
    active_provider: str | None = None
    assistant: dict[str, Any] = field(default_factory=lambda: {"state": "idle"})
    mic_muted: bool = False
    resume_saved: tuple[str, bool, float] | None = None  # (uri, playing, saved_at) of the last write
    browser_seen: float = 0.0  # server time of the last browser state report


class Hub:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.live: dict[str, LiveDevice] = {}

    # ------------------------------------------------------------------ registry
    def _live(self, device_id: str) -> LiveDevice:
        if device_id not in self.live:
            self.live[device_id] = LiveDevice(id=device_id)
        return self.live[device_id]

    async def ensure_default_device(self) -> tuple[str, str | None]:
        """Create a first device on a fresh install. Returns (id, token-if-created)."""
        row = await self.db.fetchone("SELECT id FROM devices ORDER BY created_at LIMIT 1")
        if row:
            return row["id"], None
        device, token = await self.create_device("Living Room Display", "Living Room")
        return device["id"], token

    async def create_device(self, name: str, room: str) -> tuple[dict[str, Any], str]:
        device_id = uuid.uuid4().hex[:12]
        token = new_token()
        await self.db.execute(
            "INSERT INTO devices(id, name, room, token_hash, config, created_at) VALUES(?,?,?,?,?,?)",
            (device_id, name, room, token_hash(token), dumps(DeviceConfig().model_dump()), time.time()),
        )
        return await self.get_device_row(device_id), token  # type: ignore[return-value]

    async def get_device_row(self, device_id: str) -> dict[str, Any] | None:
        return await self.db.fetchone("SELECT * FROM devices WHERE id = ?", (device_id,))

    async def device_by_token(self, token: str) -> dict[str, Any] | None:
        if not token:
            return None
        h = token_hash(token)
        row = await self.db.fetchone("SELECT * FROM devices WHERE token_hash = ?", (h,))
        if row:
            return row
        return await self.db.fetchone(
            "SELECT d.* FROM devices d JOIN display_tokens t ON t.device_id = d.id WHERE t.token_hash = ?", (h,)
        )

    async def rotate_token(self, device_id: str) -> str:
        token = new_token()
        await self.db.execute("UPDATE devices SET token_hash = ? WHERE id = ?", (token_hash(token), device_id))
        await self.db.execute("DELETE FROM display_tokens WHERE device_id = ?", (device_id,))
        # Kick existing connections so the old token stops working immediately.
        live = self.live.get(device_id)
        if live:
            if live.agent:
                await _close(live.agent)
            for d in list(live.displays):
                await _close(d.ws)
        return token

    async def delete_device(self, device_id: str) -> None:
        live = self.live.pop(device_id, None)
        if live:
            if live.agent:
                await _close(live.agent)
            for d in live.displays:
                await _close(d.ws)
        await self.db.execute("DELETE FROM devices WHERE id = ?", (device_id,))

    async def create_pairing_code(self, device_id: str) -> str:
        code = f"{secrets.randbelow(10**6):06d}"
        await self.db.execute("DELETE FROM pairing_codes WHERE expires_at < ?", (time.time(),))
        await self.db.execute(
            "INSERT OR REPLACE INTO pairing_codes(code, device_id, expires_at) VALUES(?,?,?)",
            (code, device_id, time.time() + PAIRING_TTL_S),
        )
        return code

    async def redeem_pairing_code(self, code: str) -> tuple[str, str] | None:
        row = await self.db.fetchone(
            "SELECT device_id FROM pairing_codes WHERE code = ? AND expires_at > ?", (code, time.time())
        )
        if not row:
            return None
        await self.db.execute("DELETE FROM pairing_codes WHERE code = ?", (code,))
        # Each paired display gets its own token; the agent token is unaffected.
        token = new_token()
        await self.db.execute(
            "INSERT INTO display_tokens(token_hash, device_id, created_at) VALUES(?,?,?)",
            (token_hash(token), row["device_id"], time.time()),
        )
        return row["device_id"], token

    async def list_devices(self) -> list[DeviceOut]:
        rows = await self.db.fetchall("SELECT * FROM devices ORDER BY created_at")
        return [self._device_out(r) for r in rows]

    async def device_out(self, device_id: str) -> DeviceOut | None:
        row = await self.get_device_row(device_id)
        return self._device_out(row) if row else None

    def _device_out(self, row: dict[str, Any]) -> DeviceOut:
        live = self.live.get(row["id"])
        agent_online = bool(live and live.agent)
        displays = len(live.displays) if live else 0
        return DeviceOut(
            id=row["id"],
            name=row["name"],
            room=row["room"],
            config=DeviceConfig.model_validate(loads(row["config"], {})),
            online=agent_online or displays > 0,
            agent_online=agent_online,
            displays=displays,
            last_seen=row["last_seen"],
            capabilities=live.agent_capabilities if live else {},
        )

    async def update_device(self, device_id: str, name: str | None, room: str | None, config: DeviceConfig | None) -> None:
        row = await self.get_device_row(device_id)
        if not row:
            raise KeyError(device_id)
        await self.db.execute(
            "UPDATE devices SET name = ?, room = ?, config = ? WHERE id = ?",
            (
                name if name is not None else row["name"],
                room if room is not None else row["room"],
                dumps(config.model_dump()) if config else row["config"],
                device_id,
            ),
        )
        out = await self.device_out(device_id)
        if out:
            await self.to_displays(device_id, {"type": "device", "device": out.model_dump()})
            await self.notify_agent(device_id, {"type": "config", "device": out.model_dump()})

    async def resolve_target(self, room_or_name: str | None, default_id: str) -> str:
        """Map a spoken room/device name to a device id (fallback: the requesting device)."""
        if not room_or_name:
            return default_id
        needle = room_or_name.strip().lower()
        rows = await self.db.fetchall("SELECT id, name, room FROM devices")
        for r in rows:
            if needle in (r["room"].lower(), r["name"].lower()):
                return r["id"]
        for r in rows:
            if needle in r["room"].lower() or needle in r["name"].lower():
                return r["id"]
        return default_id

    async def touch(self, device_id: str) -> None:
        await self.db.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (time.time(), device_id))

    # ------------------------------------------------------------------ connections
    async def attach_display(self, device_id: str, ws: WebSocket) -> DisplayConn:
        conn = DisplayConn(ws=ws)
        self._live(device_id).displays.append(conn)
        await self.touch(device_id)
        return conn

    def detach_display(self, device_id: str, conn: DisplayConn) -> None:
        live = self.live.get(device_id)
        if live and conn in live.displays:
            live.displays.remove(conn)

    def is_playback_display(self, device_id: str, conn: DisplayConn) -> bool:
        """The earliest-connected display of a device owns browser-based playback."""
        live = self.live.get(device_id)
        return bool(live and live.displays and live.displays[0] is conn)

    async def claim_playback(self, device_id: str, conn: DisplayConn) -> bool:
        """A display that is still playing after a reconnect takes ownership back.

        After a server restart displays reconnect in any order; the one with sound
        must stay the owner. Refused while the current owner is reporting playback.
        """
        live = self.live.get(device_id)
        if not live or conn not in live.displays:
            return False
        if live.displays[0] is conn:
            return True
        if live.browser_player is not None:
            return False
        previous = live.displays[0]
        live.displays.remove(conn)
        live.displays.insert(0, conn)
        for target, owner in ((previous, False), (conn, True)):
            try:
                async with target.send_lock:
                    await target.ws.send_json({"type": "playback_owner", "owner": owner})
            except Exception:  # noqa: BLE001
                pass
        return True

    async def attach_agent(self, device_id: str, ws: WebSocket, capabilities: dict[str, Any]) -> None:
        live = self._live(device_id)
        if live.agent is not None:
            await _close(live.agent)
        live.agent = ws
        live.agent_capabilities = capabilities
        await self.touch(device_id)
        await self.broadcast_media(device_id)

    async def detach_agent(self, device_id: str, ws: WebSocket) -> None:
        live = self.live.get(device_id)
        if not live or live.agent is not ws:
            return
        live.agent = None
        live.spotify = None
        live.mpv = None
        for fut in live.pending.values():
            if not fut.done():
                fut.set_exception(AgentUnavailable("agent disconnected"))
        live.pending.clear()
        if live.active_provider in ("spotify", "mpv"):
            live.active_provider = None
        await self.broadcast_media(device_id)

    # ------------------------------------------------------------------ messaging
    async def to_displays(self, device_id: str, message: dict[str, Any], only_playback: bool = False) -> int:
        live = self.live.get(device_id)
        if not live:
            return 0
        targets = live.displays[:1] if only_playback else list(live.displays)
        sent = 0
        for conn in targets:
            try:
                async with conn.send_lock:
                    await conn.ws.send_json(message)
                sent += 1
            except Exception:  # noqa: BLE001 - socket gone; cleanup happens in the ws handler
                pass
        return sent

    async def to_all_displays(self, message: dict[str, Any]) -> None:
        for device_id in list(self.live):
            await self.to_displays(device_id, message)

    async def notify_agent(self, device_id: str, message: dict[str, Any]) -> bool:
        live = self.live.get(device_id)
        if not live or not live.agent:
            return False
        try:
            async with live.agent_lock:
                await live.agent.send_json(message)
            return True
        except Exception:  # noqa: BLE001
            return False

    async def agent_rpc(self, device_id: str, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0) -> Any:
        live = self.live.get(device_id)
        if not live or not live.agent:
            raise AgentUnavailable("The device agent for this display is offline")
        call_id = uuid.uuid4().hex
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        live.pending[call_id] = fut
        try:
            async with live.agent_lock:
                await live.agent.send_json({"type": "rpc", "id": call_id, "method": method, "params": params or {}})
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError as exc:
            raise AgentError(f"Device agent did not answer {method} in time") from exc
        finally:
            live.pending.pop(call_id, None)

    def spotify_device_id(self) -> str | None:
        """A device whose Spotify Connect session is live, for Web API token minting."""
        for dev_id, live in self.live.items():
            if live.agent is not None and live.spotify and live.spotify.get("connected"):
                return dev_id
        return None

    async def spotify_engine_token(self, scopes: str | None = None) -> dict[str, Any] | None:
        """Mint a Spotify Web API token from a device's live librespot session."""
        device_id = self.spotify_device_id()
        if not device_id:
            return None
        return await self.agent_rpc(device_id, "spotify.token", {"scopes": scopes}, timeout=10)

    def resolve_rpc(self, device_id: str, message: dict[str, Any]) -> None:
        live = self.live.get(device_id)
        if not live:
            return
        fut = live.pending.get(message.get("id", ""))
        if not fut or fut.done():
            return
        if message.get("ok"):
            fut.set_result(message.get("result"))
        else:
            fut.set_exception(AgentError(message.get("error") or "agent error"))

    # ------------------------------------------------------------------ media state
    def media_snapshot(self, device_id: str) -> dict[str, Any]:
        live = self._live(device_id)
        return {
            "active": live.active_provider,
            "spotify": live.spotify,
            "browser": live.browser_player,
            "mpv": live.mpv,
            "agent_online": live.agent is not None,
            "capabilities": live.agent_capabilities,
        }

    async def broadcast_media(self, device_id: str) -> None:
        await self.to_displays(device_id, {"type": "media", "media": self.media_snapshot(device_id)})

    async def set_spotify_state(self, device_id: str, state: dict[str, Any]) -> None:
        live = self._live(device_id)
        prev_status = (live.spotify or {}).get("status")
        live.spotify = state
        status = state.get("status")
        if status in ("playing", "loading") and prev_status not in ("playing", "loading"):
            # Spotify started (possibly from a phone) -> it becomes the active provider,
            # and other providers on this device are paused.
            await self._activate(device_id, "spotify")
        elif live.active_provider is None and status == "paused" and state.get("track"):
            live.active_provider = "spotify"
        await self.broadcast_media(device_id)

    async def set_browser_state(self, device_id: str, state: dict[str, Any] | None, *, explicit: bool = True) -> None:
        """`explicit=False` when the owning display went away: what it played is kept for resume."""
        live = self._live(device_id)
        previous, seen = live.browser_player, live.browser_seen
        live.browser_player = state
        live.browser_seen = time.time()
        if state is None:
            if explicit:
                await self.forget_resume(device_id)
            elif previous:
                # Save where it really was at the moment the display went away.
                position = int(previous.get("position_ms") or 0)
                if previous.get("status") == "playing":
                    position += int((time.time() - seen) * 1000)
                await self._remember(device_id, live, {**previous, "position_ms": position}, force=True)
        else:
            await self._remember(device_id, live, state)
        if state and state.get("status") == "playing" and live.active_provider != state.get("provider"):
            await self._activate(device_id, state.get("provider"))
        if state is None and live.active_provider in ("youtube", "radio", "local"):
            live.active_provider = None
        await self.broadcast_media(device_id)

    # ------------------------------------------------------------------ resume after reload
    async def _remember(self, device_id: str, live: LiveDevice, state: dict[str, Any], force: bool = False) -> None:
        """Keep what the display plays (and where) so a reload or reboot picks it back up."""
        status = state.get("status")
        if status == "ended":
            await self.forget_resume(device_id)
            return
        provider, uri = state.get("provider"), state.get("uri")
        if status == "error" or provider not in BROWSER_PROVIDERS or not uri:
            return  # an error may be a restart in progress: keep the last good record
        playing = status in ("playing", "loading")
        now = time.time()
        last = live.resume_saved
        if not force and last and last[0] == uri and last[1] == playing and now - last[2] < RESUME_SAVE_EVERY_S:
            return
        command = {
            "type": "player",
            "action": "load",
            "provider": provider,
            "uri": uri,
            "mode": state.get("mode"),
            "meta": {
                "title": state.get("title"),
                "subtitle": state.get("subtitle"),
                "artwork": state.get("artwork"),
                "queue": state.get("queue"),
                "id": state.get("item_id"),
            },
        }
        position = 0 if provider == "radio" else int(state.get("position_ms") or 0)
        await self.db.execute(
            "INSERT INTO playback_resume (device_id, command, position_ms, playing, updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(device_id) DO UPDATE SET command = excluded.command, position_ms = excluded.position_ms, "
            "playing = excluded.playing, updated_at = excluded.updated_at",
            (device_id, dumps(command), position, int(playing), now),
        )
        live.resume_saved = (uri, playing, now)

    async def forget_resume(self, device_id: str) -> None:
        live = self.live.get(device_id)
        if live:
            live.resume_saved = None
        await self.db.execute("DELETE FROM playback_resume WHERE device_id = ?", (device_id,))

    async def resume_for(self, device_id: str) -> dict[str, Any] | None:
        """The load command to offer a display that just connected, if it was playing."""
        row = await self.db.fetchone("SELECT * FROM playback_resume WHERE device_id = ?", (device_id,))
        if not row or not row["playing"] or time.time() - row["updated_at"] > RESUME_MAX_AGE_S:
            return None
        command = loads(row["command"], None)
        if not isinstance(command, dict):
            return None
        return {**command, "start_ms": row["position_ms"], "resume": True}

    async def set_mpv_state(self, device_id: str, state: dict[str, Any] | None) -> None:
        live = self._live(device_id)
        live.mpv = state
        if state and state.get("status") == "playing" and live.active_provider != "mpv":
            await self._activate(device_id, "mpv")
        if state is None and live.active_provider == "mpv":
            live.active_provider = None
        await self.broadcast_media(device_id)

    async def _activate(self, device_id: str, provider: str | None) -> None:
        """Make `provider` the active one and pause the others (automatic hand-over)."""
        live = self._live(device_id)
        previous = live.active_provider
        live.active_provider = provider
        if previous == provider or previous is None:
            return
        try:
            if previous == "spotify" and live.spotify and live.spotify.get("status") == "playing":
                await self.agent_rpc(device_id, "spotify.control", {"action": "pause"}, timeout=4)
            elif previous == "mpv" and live.mpv:
                await self.agent_rpc(device_id, "mpv.control", {"action": "stop"}, timeout=4)
            elif previous in ("youtube", "radio", "local"):
                await self.to_displays(device_id, {"type": "player", "action": "stop"}, only_playback=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("handover from %s failed: %s", previous, exc)

    async def set_assistant_state(self, device_id: str, state: str, **extra: Any) -> None:
        live = self._live(device_id)
        live.assistant = {"state": state, **extra, "ts": time.time()}
        await self.to_displays(device_id, {"type": "assistant", "assistant": live.assistant})


async def _close(ws: WebSocket) -> None:
    try:
        await ws.close(code=4001)
    except Exception:  # noqa: BLE001
        pass
