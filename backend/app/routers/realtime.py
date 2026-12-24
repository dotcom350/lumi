"""WebSocket endpoints for displays and device agents, plus display pairing."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from ..context import ctx

log = logging.getLogger("lumi.ws")
router = APIRouter()


class PairBody(BaseModel):
    code: str = Field(pattern=r"^\d{6}$")


@router.post("/api/pair")
async def pair(body: PairBody) -> dict[str, Any]:
    result = await ctx().hub.redeem_pairing_code(body.code)
    if not result:
        raise HTTPException(400, "Invalid or expired pairing code")
    device_id, token = result
    return {"device_id": device_id, "token": token}


async def _auth_ws(ws: WebSocket) -> dict[str, Any] | None:
    token = ws.query_params.get("token", "")
    device = await ctx().hub.device_by_token(token)
    if not device:
        await ws.close(code=4401)
        return None
    return device


async def _snapshot(device_id: str) -> dict[str, Any]:
    c = ctx()
    settings = await c.store.get()
    device = await c.hub.device_out(device_id)
    live = c.hub._live(device_id)
    return {
        "type": "snapshot",
        "device": device.model_dump() if device else None,
        "settings": settings.model_dump(),
        "media": c.hub.media_snapshot(device_id),
        "assistant": live.assistant,
        "timers": await c.timers.list(device_id),
        "mic_muted": live.mic_muted,
    }


@router.websocket("/ws/assistant/live")
async def assistant_live_ws(ws: WebSocket) -> None:
    """A live spoken conversation with Gemini Live (see services/gemini_live.py)."""
    from ..services.gemini_live import LiveBridge

    await ws.accept()
    device = await _auth_ws(ws)
    if not device:
        return
    c = ctx()
    try:
        await LiveBridge(ws, device["id"], c.assistant, c.hub, c.store).run()
    finally:
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass


@router.websocket("/ws/display")
async def display_ws(ws: WebSocket) -> None:
    await ws.accept()
    device = await _auth_ws(ws)
    if not device:
        return
    hub = ctx().hub
    device_id = device["id"]
    conn = await hub.attach_display(device_id, ws)
    try:
        owner = hub.is_playback_display(device_id, conn)
        snapshot = {**(await _snapshot(device_id)), "playback_owner": owner}
        if owner:
            # Offered, not forced: a display that is still playing (server restart) ignores it.
            snapshot["resume"] = await hub.resume_for(device_id)
        await ws.send_json(snapshot)
        while True:
            msg = await ws.receive_json()
            await _on_display_message(device_id, conn, msg)
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001
        log.info("display socket closed: %s", exc)
    finally:
        was_owner = hub.is_playback_display(device_id, conn)
        hub.detach_display(device_id, conn)
        if was_owner:
            live = hub.live.get(device_id)
            await hub.set_browser_state(device_id, None, explicit=False)
            if live and live.displays:
                # Tell the next display that it now owns browser playback.
                await hub.to_displays(
                    device_id,
                    {"type": "playback_owner", "owner": True, "resume": await hub.resume_for(device_id)},
                    only_playback=True,
                )


_background: set[asyncio.Task[Any]] = set()


async def _on_display_message(device_id: str, conn: Any, msg: dict[str, Any]) -> None:
    hub = ctx().hub
    kind = msg.get("type")
    if kind == "ping":
        await ws_send(conn, {"type": "pong"})
    elif kind == "player_state" and hub.is_playback_display(device_id, conn):
        await hub.set_browser_state(device_id, msg.get("state"))
    elif kind == "stream_failed" and hub.is_playback_display(device_id, conn):
        # The display gave up on a stream: the assistant says so and plays another result.
        provider, uri = str(msg.get("provider") or ""), str(msg.get("uri") or "")
        if provider in ("youtube", "radio") and uri:
            task = asyncio.create_task(ctx().assistant.stream_failed(device_id, provider, uri, str(msg.get("title") or "") or None))
            _background.add(task)
            task.add_done_callback(_background.discard)
    elif kind == "claim_playback":
        await hub.claim_playback(device_id, conn)
    elif kind == "assistant_state":
        # Browser push-to-talk / wake word / browser-played TTS report listening & speaking states.
        state = msg.get("state")
        if state in ("idle", "listening", "speaking"):
            wake = msg.get("wake_word")
            await hub.set_assistant_state(device_id, state, **({"wake_word": wake} if isinstance(wake, str) and wake else {}))
    elif kind == "levels":
        # Microphone level from browser push-to-talk, mirrored to other displays.
        await hub.to_displays(device_id, {"type": "levels", "source": msg.get("source"), "value": msg.get("value")})
    elif kind == "wake":
        # Browser wake word diagnostics: status, detections, near misses (for tuning sensitivity), speed.
        log_wake_event(device_id, msg)
    elif kind == "gestures":
        # Hand gesture diagnostics: camera, GPU or CPU, frames read, hands found, model errors.
        log_gesture_event(device_id, msg)


_GESTURE_FIELDS = ("delegate", "frames", "withHands", "errors", "recoveries", "camera", "video", "tried", "gpu", "lastError")


def log_gesture_event(device_id: str, msg: dict[str, Any]) -> None:
    event = str(msg.get("event") or "")[:24]
    if not event:
        return
    fields = " ".join(f"{k}={str(msg[k])[:200]}" for k in _GESTURE_FIELDS if k in msg and msg[k] not in ("", None))
    log.info("display gestures %s on %s: %s", event, device_id, fields)


_WAKE_FIELDS = ("status", "detail", "word", "score", "threshold", "words", "load_ms", "rate", "frame_ms", "reason")


def log_wake_event(device_id: str, msg: dict[str, Any]) -> None:
    event = str(msg.get("event") or "")[:24]
    if not event:
        return
    fields = " ".join(f"{k}={str(msg[k])[:240 if k == 'reason' else 80]}" for k in _WAKE_FIELDS if k in msg)
    log.info("display wake word %s on %s: %s", event, device_id, fields)


async def ws_send(conn: Any, message: dict[str, Any]) -> None:
    async with conn.send_lock:
        await conn.ws.send_json(message)


@router.websocket("/ws/agent")
async def agent_ws(ws: WebSocket) -> None:
    await ws.accept()
    device = await _auth_ws(ws)
    if not device:
        return
    c = ctx()
    hub = c.hub
    device_id = device["id"]
    try:
        hello = await asyncio.wait_for(ws.receive_json(), timeout=10)
    except Exception:  # noqa: BLE001
        await ws.close(code=4400)
        return
    if hello.get("type") != "hello":
        await ws.close(code=4400)
        return
    await hub.attach_agent(device_id, ws, hello.get("capabilities") or {})
    log.info("agent connected for device %s (%s)", device_id, hello.get("version"))
    try:
        settings = await c.store.get()
        dev = await hub.device_out(device_id)
        await ws.send_json({"type": "welcome", "device": dev.model_dump() if dev else None, "settings": settings.model_dump()})
        while True:
            msg = await ws.receive_json()
            await _on_agent_message(device_id, msg)
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001
        log.info("agent socket closed: %s", exc)
    finally:
        await hub.detach_agent(device_id, ws)
        await hub.touch(device_id)


async def _on_agent_message(device_id: str, msg: dict[str, Any]) -> None:
    hub = ctx().hub
    kind = msg.get("type")
    if kind == "rpc_result":
        hub.resolve_rpc(device_id, msg)
    elif kind == "spotify_state":
        await hub.set_spotify_state(device_id, msg.get("state") or {})
    elif kind == "mpv_state":
        await hub.set_mpv_state(device_id, msg.get("state"))
    elif kind == "levels":
        # Real-time audio levels: mic input, assistant output or Spotify spectrum.
        await hub.to_displays(device_id, {"type": "levels", "source": msg.get("source"), "value": msg.get("value"), "bands": msg.get("bands")})
    elif kind == "assistant_state":
        state = msg.get("state")
        if state in ("idle", "listening", "processing", "speaking", "error"):
            await hub.set_assistant_state(device_id, state, **{k: v for k, v in msg.items() if k in ("message", "wake_word")})
    elif kind == "mic":
        hub._live(device_id).mic_muted = bool(msg.get("muted"))
        await hub.to_displays(device_id, {"type": "mic", "muted": bool(msg.get("muted"))})
    elif kind == "capabilities":
        hub._live(device_id).agent_capabilities = msg.get("capabilities") or {}
