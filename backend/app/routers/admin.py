"""Administration API. Every route except login requires an admin session."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import time
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from ..auth import ADMIN_HASH_KEY, admin_login, admin_logout, require_admin
from ..config import VERSION
from ..context import ctx
from ..models import DeviceCreate, DeviceUpdate
from ..security import hash_password, verify_password
from ..services import chatgpt, codex, gemini, meta_ai, nvidia, openai_compat, openrouter
from ..services.hub import AgentError, AgentUnavailable
from ..services.led_lights import LIGHTS_SECRET
from ..services.speech import ELEVEN_SECRET, FISH_API, FISH_MODELS, FISH_SECRET, missing_permission
from ..services.spotify_web import SpotifyNotLinked

log = logging.getLogger("lumi.admin")
router = APIRouter(prefix="/api/admin")
public = APIRouter(prefix="/api")

MAX_WALLPAPER_BYTES = 25 * 1024 * 1024
WALLPAPER_TYPES = {"image/jpeg", "image/png", "image/webp", "image/avif"}


# ---------------------------------------------------------------------- auth
class LoginBody(BaseModel):
    password: str = Field(min_length=1, max_length=256)


_login_failures: dict[str, list[float]] = {}


@public.post("/auth/login")
async def login(body: LoginBody, request: Request) -> dict[str, Any]:
    ip = request.client.host if request.client else "?"
    window = [t for t in _login_failures.get(ip, []) if t > time.time() - 300]
    if len(window) >= 8:
        raise HTTPException(429, "Too many attempts, try again in a few minutes")
    token = await admin_login(body.password)
    if not token:
        window.append(time.time())
        _login_failures[ip] = window
        await asyncio.sleep(0.5)
        raise HTTPException(401, "Wrong password")
    _login_failures.pop(ip, None)
    return {"token": token}


@router.post("/logout")
async def logout(token: str = Depends(require_admin)) -> dict[str, Any]:
    await admin_logout(token)
    return {"ok": True}


class PasswordBody(BaseModel):
    current: str
    new: str = Field(min_length=8, max_length=256)


@router.post("/password")
async def change_password(body: PasswordBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    stored = await ctx().store.get_secret(ADMIN_HASH_KEY)
    if not stored or not verify_password(body.current, stored):
        raise HTTPException(400, "Current password is wrong")
    await ctx().store.set_secret(ADMIN_HASH_KEY, hash_password(body.new))
    await ctx().db.execute("DELETE FROM admin_sessions")
    return {"ok": True, "relogin": True}


# ---------------------------------------------------------------------- settings
@router.patch("/settings")
async def update_settings(patch: dict[str, dict[str, Any]], _: str = Depends(require_admin)) -> dict[str, Any]:
    try:
        settings = await ctx().store.update(patch)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return settings.model_dump()


@router.get("/geocode")
async def geocode(q: str, _: str = Depends(require_admin)) -> list[dict[str, Any]]:
    lang = (await ctx().store.get()).general.language
    return await ctx().weather.geocode(q, lang)


# ---------------------------------------------------------------------- devices
@router.get("/devices")
async def devices(_: str = Depends(require_admin)) -> list[dict[str, Any]]:
    return [d.model_dump() for d in await ctx().hub.list_devices()]


@router.post("/devices")
async def create_device(body: DeviceCreate, _: str = Depends(require_admin)) -> dict[str, Any]:
    device, token = await ctx().hub.create_device(body.name, body.room)
    return {"device": (await ctx().hub.device_out(device["id"])).model_dump(), "agent_token": token}  # type: ignore[union-attr]


@router.patch("/devices/{device_id}")
async def update_device(device_id: str, body: DeviceUpdate, _: str = Depends(require_admin)) -> dict[str, Any]:
    try:
        await ctx().hub.update_device(device_id, body.name, body.room, body.config)
    except KeyError as exc:
        raise HTTPException(404, "Device not found") from exc
    return (await ctx().hub.device_out(device_id)).model_dump()  # type: ignore[union-attr]


@router.delete("/devices/{device_id}")
async def delete_device(device_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    await ctx().hub.delete_device(device_id)
    return {"ok": True}


@router.post("/devices/{device_id}/pairing-code")
async def pairing_code(device_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    if not await ctx().hub.get_device_row(device_id):
        raise HTTPException(404, "Device not found")
    return {"code": await ctx().hub.create_pairing_code(device_id), "expires_in": 600}


@router.post("/devices/{device_id}/rotate-token")
async def rotate(device_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    if not await ctx().hub.get_device_row(device_id):
        raise HTTPException(404, "Device not found")
    return {"agent_token": await ctx().hub.rotate_token(device_id)}


class AgentCall(BaseModel):
    method: str = Field(pattern=r"^(audio\.(devices|test_speaker|test_mic|set_devices)|bluetooth\.(list|scan|connect|disconnect|pair|remove)|system\.(brightness|volume|restart|info|display_power)|spotify\.(logout|state)|wakeword\.(models|reload))$")
    params: dict[str, Any] = {}


@router.post("/devices/{device_id}/agent")
async def agent_call(device_id: str, body: AgentCall, _: str = Depends(require_admin)) -> Any:
    """Run an allow-listed management action on the device agent."""
    timeout = 30 if body.method in ("bluetooth.scan", "audio.test_mic", "bluetooth.pair") else 10
    try:
        return {"ok": True, "result": await ctx().hub.agent_rpc(device_id, body.method, body.params, timeout=timeout)}
    except AgentUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc
    except AgentError as exc:
        raise HTTPException(502, str(exc)) from exc


# ---------------------------------------------------------------------- integrations
@router.get("/integrations")
async def integrations(_: str = Depends(require_admin)) -> dict[str, Any]:
    c = ctx()
    settings = await c.store.get()
    spotify: dict[str, Any] = {
        "configured": c.spotify.configured,
        "linked": await c.spotify.linked(),
        "engine": c.spotify.engine_available(),
        "redirect_uri": c.spotify.redirect_uri,
    }
    if spotify["linked"] or spotify["engine"]:
        try:
            spotify["account"] = await c.spotify.me()
        except Exception as exc:  # noqa: BLE001
            spotify["error"] = str(exc)
    engines = {
        d.id: (c.hub.live[d.id].spotify if d.id in c.hub.live else None)
        for d in await c.hub.list_devices()
    }
    return {
        "spotify": {**spotify, "engines": engines},
        "elevenlabs": {"has_key": await c.store.has_secret(ELEVEN_SECRET), "provider": settings.voice.tts_provider},
        "fishaudio": {"has_key": await c.store.has_secret(FISH_SECRET), "models": list(FISH_MODELS)},
        "omniroute": {
            "has_key": await c.store.has_secret(openai_compat.OMNI_SECRET),
            "url": settings.voice.omniroute_url,
            "model": settings.voice.omniroute_model,
            "llm": settings.voice.llm_provider,
        },
        "ollama": {
            "url": settings.voice.ollama_url or c.cfg.ollama_url,
            "model": settings.voice.ollama_model or c.cfg.ollama_model,
            "has_key": await c.store.has_secret("ollama_api_key") or bool(c.cfg.ollama_api_key),
        },
        "nvidia": {
            "has_key": await c.store.has_secret(nvidia.NVIDIA_SECRET),
            "model": settings.voice.nvidia_model,
            "recommended": nvidia.DEFAULT_MODEL,
            "asr_model": nvidia.ASR_MODEL,
            "tts_voices": {"en": settings.voice.nvidia_voice_en or nvidia.TTS_DEFAULT["en"], "es": settings.voice.nvidia_voice_es or nvidia.TTS_DEFAULT["es"]},
        },
        "openrouter": {
            "has_key": await c.store.has_secret(openrouter.OPENROUTER_SECRET),
            "stt_model": openrouter.STT_MODEL,
            "chat_model": openrouter.same_model(settings.voice.nvidia_model or nvidia.DEFAULT_MODEL, []),
            "voices": [f"{m.split('/')[-1]}{' · ' + v if v else ''}" for m, v in openrouter.TTS_VOICES],
        },
        "codex": await codex.status(c.store),
        "chatgpt": {
            **chatgpt.status(await chatgpt.load_session(c.store)),
            "model": settings.voice.chatgpt_model,
            "reasoning": settings.voice.chatgpt_reasoning,
            "redirect_uri": chatgpt.REDIRECT_URI,
        },
        "gemini": {
            "has_key": await c.store.has_secret(gemini.GEMINI_SECRET),
            "keys": len(gemini.split_keys(await c.store.get_secret(gemini.GEMINI_SECRET))),
            "model": settings.voice.gemini_model,
            "recommended": gemini.CHAT_MODEL,
            "tts_model": settings.voice.gemini_tts_model,
            "tts_models": list(gemini.TTS_MODELS),
        },
        "stt": settings.voice.stt_provider,
        "meta": {
            "has_key": await c.store.has_secret(meta_ai.META_SECRET),
            "llm": settings.voice.llm_provider,
            "stt": settings.voice.stt_provider,
            "model": settings.voice.meta_model,
            "models": meta_ai.META_MODELS,
        },
        "local_music": {"available": c.local.available, "root": str(c.local.root), "scanning": c.local.scanning, "last_scan": c.local.last_scan,
                        "tracks": (await c.db.fetchone("SELECT COUNT(*) AS n FROM local_tracks"))["n"]},  # type: ignore[index]
        "youtube": {"mode": settings.media.youtube_mode},
        "lights": {
            "url": settings.lights.url,
            "has_key": await c.store.has_secret(LIGHTS_SECRET),
            "health": await c.assistant.lights.health() if settings.lights.url else None,
        },
    }


@router.get("/integrations/spotify/authorize")
async def spotify_authorize(_: str = Depends(require_admin)) -> dict[str, Any]:
    try:
        return {"url": ctx().spotify.authorize_url()}
    except SpotifyNotLinked as exc:
        raise HTTPException(409, str(exc)) from exc


@public.get("/integrations/spotify/callback", response_class=HTMLResponse)
async def spotify_callback(code: str = "", state: str = "", error: str = "") -> HTMLResponse:
    # Public (browser redirect from Spotify); protected by the single-use PKCE state.
    if error:
        msg, ok = f"Spotify authorization was cancelled ({error}).", False
    else:
        try:
            await ctx().spotify.complete(code, state)
            msg, ok = "Spotify account linked. You can close this window.", True
        except SpotifyNotLinked as exc:
            msg, ok = str(exc), False
    color = "#34c759" if ok else "#ff453a"
    return HTMLResponse(
        f"<!doctype html><meta name=viewport content='width=device-width'><body style='font:17px -apple-system,system-ui;"
        f"background:#0b0b0f;color:#fff;display:grid;place-items:center;height:100vh;margin:0'>"
        f"<div style='text-align:center'><div style='font-size:40px;color:{color}'>●</div><p>{msg}</p>"
        f"<a style='color:#0a84ff' href='/admin/integrations'>Back to settings</a></div>"
    )


@router.delete("/integrations/spotify")
async def spotify_unlink(_: str = Depends(require_admin)) -> dict[str, Any]:
    await ctx().spotify.unlink()
    return {"ok": True}


class SecretBody(BaseModel):
    value: str = Field(default="", max_length=512)


@router.put("/integrations/elevenlabs/key")
async def set_eleven_key(body: SecretBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    key = "".join(body.value.split())
    limited = False
    if key:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get("https://api.elevenlabs.io/v1/voices", headers={"xi-api-key": key})
        # A key limited to text-to-speech is fine: it just can't list voices (paste a voice ID instead).
        limited = missing_permission(resp)
        if resp.status_code != 200 and not limited:
            raise HTTPException(400, f"ElevenLabs rejected the key (HTTP {resp.status_code}: {_eleven_message(resp)})")
    await ctx().store.set_secret(ELEVEN_SECRET, key or None)
    ctx().speech.invalidate_voices()
    return {"ok": True, "has_key": bool(key), "limited": limited}


def _eleven_message(resp: httpx.Response) -> str:
    try:
        detail = resp.json().get("detail")
        return str(detail.get("message") if isinstance(detail, dict) else detail)[:200]
    except (ValueError, AttributeError):
        return resp.text[:200]


@router.get("/integrations/elevenlabs/voices")
async def eleven_voices(_: str = Depends(require_admin)) -> list[dict[str, Any]]:
    try:
        return await ctx().speech.eleven_voices()
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"ElevenLabs unavailable: {exc}") from exc


@router.put("/integrations/ollama/key")
async def set_ollama_key(body: SecretBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    await ctx().store.set_secret("ollama_api_key", body.value.strip() or None)
    return {"ok": True}


@router.put("/integrations/meta/key")
async def set_meta_key(body: SecretBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    key = body.value.strip()
    if key:
        try:
            await meta_ai.verify_key(key)
        except meta_ai.MetaError as exc:
            raise HTTPException(400, str(exc)) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Meta API unreachable: {exc}") from exc
    await ctx().store.set_secret(meta_ai.META_SECRET, key or None)
    return {"ok": True, "has_key": bool(key)}


@router.put("/integrations/fishaudio/key")
async def set_fish_key(body: SecretBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    key = body.value.strip()
    if key:
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.get(f"{FISH_API}/apikey/self", headers={"Authorization": f"Bearer {key}"})
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Fish Audio unreachable: {exc}") from exc
        if resp.status_code != 200:
            raise HTTPException(400, f"Fish Audio rejected the key (HTTP {resp.status_code})")
    await ctx().store.set_secret(FISH_SECRET, key or None)
    return {"ok": True, "has_key": bool(key)}


@router.get("/integrations/tts/voices")
async def tts_voices(provider: str, q: str = "", language: str = "", mine: bool = False, _: str = Depends(require_admin)) -> list[dict[str, Any]]:
    """Voices to choose from: the ElevenLabs account, or the Fish Audio library / own voices."""
    speech = ctx().speech
    try:
        if provider == "elevenlabs":
            try:
                voices = await speech.eleven_voices(search=q.strip())
            except httpx.HTTPStatusError as exc:
                if missing_permission(exc.response):
                    raise HTTPException(403, "This ElevenLabs key can speak but isn't allowed to list voices (permission \"Voices: Read\"). "
                                             "Paste a voice ID below, or enable that permission for the key in ElevenLabs.") from exc
                raise
            if language:
                voices = sorted(voices, key=lambda v: language not in v.get("languages", []))
            return voices
        if provider == "fishaudio":
            return await speech.fish_voices(search=q.strip(), language=language, mine=mine)
        if provider in ("gemini", "nvidia"):
            needle = q.strip().lower()
            listed = gemini.voices() if provider == "gemini" else nvidia.voices()
            return [v for v in listed if needle in v["name"].lower() or needle in v["description"].lower()]
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"{provider} answered HTTP {exc.response.status_code}") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"{provider} unreachable: {exc}") from exc
    raise HTTPException(400, "Unknown voice provider")


class OmniKey(BaseModel):
    value: str = Field(default="", max_length=512)
    url: str = Field(default="", max_length=300)


def _gateway_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        raise HTTPException(400, "The server URL must start with http:// or https://")
    return url


@router.put("/integrations/omniroute/key")
async def set_omniroute_key(body: OmniKey, _: str = Depends(require_admin)) -> dict[str, Any]:
    c = ctx()
    key = openai_compat.clean_key(body.value)
    url = _gateway_url(body.url) or (await c.store.get()).voice.omniroute_url
    if key:
        if not url:
            raise HTTPException(400, "Enter the OmniRoute server URL first")
        try:
            models = await openai_compat.list_models(url, key)
        except openai_compat.GatewayError as exc:
            raise HTTPException(400, str(exc)) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"OmniRoute unreachable at {url}: {exc}") from exc
        if not models:
            raise HTTPException(400, "OmniRoute accepted the key but offers no models")
    await c.store.set_secret(openai_compat.OMNI_SECRET, key or None)
    return {"ok": True, "has_key": bool(key)}


@router.get("/integrations/omniroute/models")
async def omniroute_models(url: str = "", _: str = Depends(require_admin)) -> dict[str, Any]:
    """What the gateway offers, Claude models first (best first)."""
    c = ctx()
    url = _gateway_url(url) or (await c.store.get()).voice.omniroute_url.strip().rstrip("/")
    if not url:
        raise HTTPException(400, "Enter the OmniRoute server URL first")
    key = await c.store.get_secret(openai_compat.OMNI_SECRET)
    try:
        models = await c.assistant.gateway_models.models(url, key, fresh=True)
    except openai_compat.GatewayError as exc:
        raise HTTPException(502, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"OmniRoute unreachable at {url}: {exc}") from exc
    return {"url": url, "models": models, "recommended": openai_compat.best_model(models)}


# NVIDIA build.nvidia.com --------------------------------------------------
_NOT_CHAT = ("embed", "rerank", "retriever", "safety", "guard", "clip", "detector", "gliner", "pii", "starcoder",
             "translate", "calibration", "decider", "reward", "parse", "ocr", "whisper", "asr", "tts", "fastpitch")


@router.put("/integrations/lights/key")
async def set_lights_key(body: SecretBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    key = body.value.strip()
    await ctx().store.set_secret(LIGHTS_SECRET, key or None)
    return {"ok": True, "has_key": bool(key)}


@router.put("/integrations/nvidia/key")
async def set_nvidia_key(body: SecretBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    key = openai_compat.clean_key(body.value)
    warning = None
    if key:
        if not key.startswith("nvapi-"):
            raise HTTPException(400, "NVIDIA API keys start with nvapi- (build.nvidia.com > Get API Key)")
        try:
            await nvidia.verify_key(key)
        except nvidia.NvidiaError as exc:
            if "rejected" in str(exc):
                raise HTTPException(400, str(exc)) from exc
            warning = f"Saved, but speech recognition could not be checked: {exc}"
    await ctx().store.set_secret(nvidia.NVIDIA_SECRET, key or None)
    return {"ok": True, "has_key": bool(key), "warning": warning}


@router.get("/integrations/nvidia/models")
async def nvidia_models(_: str = Depends(require_admin)) -> dict[str, Any]:
    key = await ctx().store.get_secret(nvidia.NVIDIA_SECRET)
    try:
        ids = await openai_compat.list_models(nvidia.NVIDIA_URL, key)
    except openai_compat.GatewayError as exc:
        raise HTTPException(502, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"NVIDIA unreachable: {exc}") from exc
    chat = [i for i in ids if not any(w in i.lower() for w in _NOT_CHAT)]
    fast = [m for m in nvidia.CHAT_MODELS if m in chat]
    return {"models": fast + sorted(m for m in chat if m not in fast), "recommended": nvidia.pick_model(chat), "measured": fast}


# OpenRouter (backup for NVIDIA) -------------------------------------------
@router.put("/integrations/openrouter/key")
async def set_openrouter_key(body: SecretBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    key = openai_compat.clean_key(body.value)
    status: dict[str, Any] = {}
    if key:
        if not key.startswith("sk-or-"):
            raise HTTPException(400, "OpenRouter API keys start with sk-or- (openrouter.ai > Keys)")
        try:
            status = await openrouter.key_status(key)
        except openrouter.OpenRouterError as exc:
            raise HTTPException(400, str(exc)) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"OpenRouter unreachable: {exc}") from exc
    await ctx().store.set_secret(openrouter.OPENROUTER_SECRET, key or None)
    return {"ok": True, "has_key": bool(key), **status}


@router.get("/integrations/openrouter/status")
async def openrouter_status(_: str = Depends(require_admin)) -> dict[str, Any]:
    key = await ctx().store.get_secret(openrouter.OPENROUTER_SECRET)
    if not key:
        return {"has_key": False}
    try:
        return {"has_key": True, **await openrouter.key_status(key)}
    except openrouter.OpenRouterError as exc:
        return {"has_key": True, "error": str(exc)}
    except httpx.HTTPError as exc:
        return {"has_key": True, "error": f"OpenRouter unreachable: {exc}"}


# ChatGPT (Sign in with ChatGPT, the user's own plan) --------------------------
@router.post("/integrations/codex/login")
async def codex_login(_: str = Depends(require_admin)):
    try:
        return await codex.start(ctx().store)
    except chatgpt.ChatGPTError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/integrations/codex")
async def codex_status(_: str = Depends(require_admin)):
    return await codex.status(ctx().store)


@router.delete("/integrations/codex")
async def codex_logout(_: str = Depends(require_admin)):
    await codex.logout(ctx().store)
    return {"ok": True}


@router.put("/integrations/openai/key")
async def openai_key(body: SecretBody, _: str = Depends(require_admin)):
    await ctx().store.set_secret(codex.API_KEY, body.value.strip() or None)
    return {"ok": True}


class ChatGPTCallback(BaseModel):
    url: str = Field(min_length=10, max_length=8000)


@router.post("/integrations/chatgpt/login")
async def chatgpt_login(_: str = Depends(require_admin)) -> dict[str, Any]:
    """Authorization URL; after approving, the browser lands on 127.0.0.1 and the admin pastes that address."""
    return await chatgpt.start_login(ctx().store)


@router.post("/integrations/chatgpt/callback")
async def chatgpt_callback(body: ChatGPTCallback, _: str = Depends(require_admin)) -> dict[str, Any]:
    store = ctx().store
    try:
        result = await chatgpt.finish_login(store, body.url)
    except chatgpt.ChatGPTError as exc:
        raise HTTPException(400, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"OpenAI unreachable: {exc}") from exc
    try:
        token = await chatgpt.access_token(store)
        result["models"] = await chatgpt.list_models(token or "", fresh=True)
        result["recommended"] = chatgpt.pick_model(result["models"])
    except (chatgpt.ChatGPTError, httpx.HTTPError) as exc:
        result["models"], result["warning"] = [], f"Signed in, but the model list could not be read: {exc}"
    return result


@router.get("/integrations/chatgpt/models")
async def chatgpt_models(_: str = Depends(require_admin)) -> dict[str, Any]:
    try:
        token = await chatgpt.access_token(ctx().store)
        if not token:
            raise HTTPException(400, "Sign in with ChatGPT first")
        models = await chatgpt.list_models(token, fresh=True)
    except chatgpt.ChatGPTError as exc:
        raise HTTPException(502, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"OpenAI unreachable: {exc}") from exc
    return {"models": models, "recommended": chatgpt.pick_model(models)}


@router.delete("/integrations/chatgpt")
async def chatgpt_logout(_: str = Depends(require_admin)) -> dict[str, Any]:
    store = ctx().store
    await chatgpt.logout(store)
    settings = await store.get()
    if settings.voice.llm_provider == "chatgpt":
        await store.update({"voice": {"llm_provider": "omniroute" if settings.voice.omniroute_url else "ollama"}})
    return {"ok": True, "connected": False}


# Google Gemini --------------------------------------------------------------
@router.put("/integrations/gemini/key")
async def set_gemini_key(body: SecretBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    """One key, or several (one per line or comma separated): when one fails the next is used."""
    keys = [openai_compat.clean_key(k) for k in gemini.split_keys(body.value)]
    keys = [k for k in keys if k]
    for i, key in enumerate(keys):
        label = f"Key {i + 1} (…{key[-4:]})" if len(keys) > 1 else "The key"
        try:
            models = await gemini.list_models(key)
        except gemini.GeminiError as exc:
            raise HTTPException(400, f"{label}: {exc}") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Gemini unreachable: {exc}") from exc
        if not models:
            raise HTTPException(400, f"{label}: Gemini accepted it but offers no models")
    await ctx().store.set_secret(gemini.GEMINI_SECRET, "\n".join(keys) or None)
    return {"ok": True, "has_key": bool(keys), "keys": len(keys)}


@router.get("/integrations/gemini/models")
async def gemini_models(_: str = Depends(require_admin)) -> dict[str, Any]:
    key = await ctx().store.get_secret(gemini.GEMINI_SECRET)
    if not key:
        raise HTTPException(400, "Save a Gemini API key first")
    try:
        models = await gemini.list_models(key)
    except gemini.GeminiError as exc:
        raise HTTPException(502, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Gemini unreachable: {exc}") from exc
    chat = gemini.chat_models(models)
    return {"models": chat, "recommended": gemini.CHAT_MODEL if gemini.CHAT_MODEL in chat else (chat[0] if chat else ""),
            "tts_models": gemini.tts_models(models) or list(gemini.TTS_MODELS)}


class SttTest(BaseModel):
    language: str = "es"
    provider: str | None = None  # try another recogniser before choosing it


STT_SAMPLES = {"es": "Oye, pon música de salsa en la sala y sube un poco el volumen.",
               "en": "Hey, set a timer for ten minutes and tell me the weather."}


@router.post("/integrations/stt/test")
async def stt_test(body: SttTest, _: str = Depends(require_admin)) -> dict[str, Any]:
    """Speak a sample sentence with Piper and time how the recogniser transcribes it."""
    c = ctx()
    settings = await c.store.get()
    language = "es" if body.language == "es" else "en"
    provider = body.provider if body.provider in (*codex.PROVIDERS, "whisper", "meta", "nvidia", "openrouter", "gemini") else None
    try:
        sample = await c.speech.synthesize(STT_SAMPLES[language], language, settings, provider="piper")
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Voice engine unreachable: {exc}") from exc
    started = time.perf_counter()
    try:
        result = await c.speech.transcribe_for(sample.wav, "sample.wav", "audio/wav", settings, provider=provider)
    except chatgpt.ChatGPTError as exc:
        raise HTTPException(502, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Speech recognition unavailable: {exc}") from exc
    return {"expected": STT_SAMPLES[language], "text": result.get("text", ""), "provider": result.get("provider"),
            "latency_ms": round((time.perf_counter() - started) * 1000)}


class AiTest(BaseModel):
    language: str = "en"


@router.post("/integrations/ai/test")
async def ai_test(body: AiTest, _: str = Depends(require_admin)) -> dict[str, Any]:
    try:
        return await ctx().assistant.probe(body.language)
    except (chatgpt.ChatGPTError, meta_ai.MetaError, openai_compat.GatewayError) as exc:
        raise HTTPException(502, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Language model unreachable: {exc}") from exc


@router.get("/integrations/ollama/models")
async def ollama_models(_: str = Depends(require_admin)) -> dict[str, Any]:
    c = ctx()
    s = await c.store.get()
    url = (s.voice.ollama_url or c.cfg.ollama_url).rstrip("/")
    key = await c.store.get_secret("ollama_api_key") or c.cfg.ollama_api_key
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with httpx.AsyncClient(timeout=8, headers=headers) as client:
            resp = await client.get(f"{url}/api/tags")
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Ollama unreachable at {url}: {exc}") from exc
    return {"url": url, "models": [m["name"] for m in resp.json().get("models", [])]}


@router.get("/integrations/piper/voices")
async def piper_voices(_: str = Depends(require_admin)) -> Any:
    try:
        return await ctx().speech.piper_voices()
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Voice engine unreachable: {exc}") from exc


class TtsTest(BaseModel):
    text: str = Field(min_length=1, max_length=300)
    language: str = "en"
    provider: str | None = None  # preview another engine/voice before choosing it
    voice: str | None = Field(default=None, max_length=100)


@router.post("/integrations/tts/test")
async def tts_test(body: TtsTest, _: str = Depends(require_admin)) -> dict[str, Any]:
    provider = body.provider if body.provider in ("elevenlabs", "fishaudio", "gemini", "nvidia", "openrouter", "piper") else None
    clip = await ctx().speech.synthesize(body.text, body.language, await ctx().store.get(), provider=provider, voice_id=body.voice or None)
    return {"audio_url": f"/api/assistant/clips/{clip.id}", "provider": clip.provider}


@router.post("/local/rescan")
async def rescan(_: str = Depends(require_admin)) -> dict[str, Any]:
    if not ctx().local.available:
        raise HTTPException(409, f"Music folder {ctx().local.root} is not mounted")
    asyncio.create_task(ctx().local.scan())
    return {"ok": True}


# ---------------------------------------------------------------------- wallpapers
@router.post("/wallpapers")
async def upload_wallpaper(file: UploadFile = File(...), _: str = Depends(require_admin)) -> dict[str, Any]:
    if file.content_type not in WALLPAPER_TYPES:
        raise HTTPException(415, "Use JPEG, PNG, WebP or AVIF")
    data = await file.read(MAX_WALLPAPER_BYTES + 1)
    if len(data) > MAX_WALLPAPER_BYTES:
        raise HTTPException(413, "Image too large (max 25 MB)")
    wid = uuid.uuid4().hex[:12]
    filename = f"{wid}.display.webp"
    try:
        await ctx().wallpapers.compress(data, ctx().cfg.wallpaper_dir / filename)
    except ValueError as exc:
        raise HTTPException(422, "Invalid image or larger than 50 megapixels") from exc
    await ctx().db.execute(
        "INSERT INTO wallpapers(id, filename, content_type, created_at) VALUES(?,?,?,?)",
        (wid, filename, "image/webp", time.time()),
    )
    return {"id": wid, "url": f"/api/wallpapers/custom/{wid}"}


@router.delete("/wallpapers/{wid}")
async def delete_wallpaper(wid: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    row = await ctx().db.fetchone("SELECT * FROM wallpapers WHERE id = ?", (wid,))
    if not row:
        raise HTTPException(404)
    path = ctx().cfg.wallpaper_dir / row["filename"]
    path.unlink(missing_ok=True)
    if not path.name.endswith(".display.webp"):
        path.with_suffix(".display.webp").unlink(missing_ok=True)
    await ctx().db.execute("DELETE FROM wallpapers WHERE id = ?", (wid,))
    return {"ok": True}


class VideoLink(BaseModel):
    url: str = Field(min_length=5, max_length=400)


MAX_VIDEO_BYTES = 1024 * 1024 * 1024


@router.post("/wallpapers/videos")
async def add_video_wallpaper(body: VideoLink, _: str = Depends(require_admin)) -> dict[str, Any]:
    """Download a YouTube video to the server as a silent wallpaper loop (in the background)."""
    from ..services.video_wallpapers import VideoError

    try:
        return ctx().videos.add_youtube(body.url)
    except VideoError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/wallpapers/videos/upload")
async def upload_video_wallpaper(file: UploadFile = File(...), _: str = Depends(require_admin)) -> dict[str, Any]:
    import tempfile
    from pathlib import Path

    from ..services.video_wallpapers import VideoError

    if not (file.content_type or "").startswith("video/"):
        raise HTTPException(415, "Use a video file (MP4, MOV or WebM)")
    with tempfile.TemporaryDirectory(dir=ctx().cfg.data_dir) as tmp:
        src = Path(tmp) / "upload"
        size = 0
        with src.open("wb") as fh:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_VIDEO_BYTES:
                    raise HTTPException(413, "Video too large (max 1 GB)")
                fh.write(chunk)
        title = Path(file.filename or "Video").stem
        try:
            return await ctx().videos.add_file(src, title)
        except VideoError as exc:
            raise HTTPException(422, str(exc)) from exc


@router.delete("/wallpapers/videos/{vid}")
async def delete_video_wallpaper(vid: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    if not await ctx().videos.delete(vid):
        raise HTTPException(404)
    return {"ok": True}


# ---------------------------------------------------------------------- system
async def _probe(name: str, coro: Any) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        detail = await asyncio.wait_for(coro, timeout=6)
        return {"name": name, "ok": True, "latency_ms": round((time.perf_counter() - started) * 1000), "detail": detail}
    except Exception as exc:  # noqa: BLE001
        return {"name": name, "ok": False, "error": str(exc) or exc.__class__.__name__}


@router.get("/health")
async def health(_: str = Depends(require_admin)) -> dict[str, Any]:
    c = ctx()
    s = await c.store.get()
    ollama_url = (s.voice.ollama_url or c.cfg.ollama_url).rstrip("/")
    key = await c.store.get_secret("ollama_api_key") or c.cfg.ollama_api_key

    async def ollama() -> Any:
        async with httpx.AsyncClient(timeout=5, headers={"Authorization": f"Bearer {key}"} if key else {}) as client:
            r = await client.get(f"{ollama_url}/api/version")
            r.raise_for_status()
            return r.json()

    async def db() -> Any:
        return await c.db.fetchone("SELECT COUNT(*) AS devices FROM devices")

    probes = [_probe("database", db()), _probe("voice-engine", c.speech.health()), _probe("ollama", ollama())]
    meta_key = await c.store.get_secret(meta_ai.META_SECRET)
    if meta_key:
        async def meta() -> Any:
            await meta_ai.verify_key(meta_key)
            return {"llm": s.voice.llm_provider, "stt": s.voice.stt_provider, "model": s.voice.meta_model}

        probes.append(_probe("meta-muse", meta()))
    if s.voice.omniroute_url:
        omni_key = await c.store.get_secret(openai_compat.OMNI_SECRET)

        async def omniroute() -> Any:
            models = await openai_compat.list_models(s.voice.omniroute_url, omni_key)
            return {"models": len(models), "llm": s.voice.llm_provider, "model": s.voice.omniroute_model or openai_compat.best_model(models)}

        probes.append(_probe("omniroute", omniroute()))
    services = await asyncio.gather(*probes)
    devices = [d.model_dump() for d in await c.hub.list_devices()]
    return {"version": VERSION, "uptime_s": round(time.time() - c.started_at), "services": services, "devices": devices}


@router.get("/logs")
async def logs(level: str = "INFO", limit: int = 300, _: str = Depends(require_admin)) -> list[dict[str, Any]]:
    order = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    min_idx = order.index(level.upper()) if level.upper() in order else 1
    records = [r for r in ctx().logs.records if order.index(r["level"]) >= min_idx]
    return records[-min(limit, 1000):]


@router.post("/restart")
async def restart(_: str = Depends(require_admin)) -> dict[str, Any]:
    """Exit gracefully; the container restart policy brings the backend back."""
    log.warning("restart requested from admin dashboard")
    asyncio.get_running_loop().call_later(0.5, os.kill, os.getpid(), signal.SIGTERM)
    return {"ok": True}


@router.get("/backup")
async def backup(_: str = Depends(require_admin)) -> JSONResponse:
    c = ctx()
    data = {
        "format": "lumi-backup",
        "version": VERSION,
        "created_at": time.time(),
        "settings": (await c.store.get()).model_dump(),
        "devices": await c.db.fetchall("SELECT id, name, room, token_hash, config, created_at FROM devices"),
        "display_tokens": await c.db.fetchall("SELECT token_hash, device_id, created_at FROM display_tokens"),
        # Secrets stay encrypted with this installation's key; they only restore on an
        # install with the same LUMI_SECRET_KEY / secret.key.
        "secrets": [{"key": r["key"], "value": r["value"].decode() if isinstance(r["value"], bytes) else r["value"]}
                    for r in await c.db.fetchall("SELECT key, value FROM secrets")],
    }
    return JSONResponse(data, headers={"Content-Disposition": f"attachment; filename=lumi-backup-{int(time.time())}.json"})


@router.post("/restore")
async def restore(file: UploadFile = File(...), _: str = Depends(require_admin)) -> dict[str, Any]:
    import json

    try:
        data = json.loads(await file.read(5 * 1024 * 1024))
    except ValueError as exc:
        raise HTTPException(400, "Not a valid backup file") from exc
    if data.get("format") != "lumi-backup":
        raise HTTPException(400, "Not an Lumi backup")
    c = ctx()
    try:
        await c.store.replace(data["settings"])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(422, f"Invalid settings in backup: {exc}") from exc
    for d in data.get("devices", []):
        await c.db.execute(
            "INSERT INTO devices(id, name, room, token_hash, config, created_at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, room=excluded.room, token_hash=excluded.token_hash, config=excluded.config",
            (d["id"], d["name"], d["room"], d["token_hash"], d["config"], d["created_at"]),
        )
    for t in data.get("display_tokens", []):
        await c.db.execute("INSERT OR IGNORE INTO display_tokens(token_hash, device_id, created_at) VALUES(?,?,?)",
                           (t["token_hash"], t["device_id"], t["created_at"]))
    restored_secrets = 0
    for s in data.get("secrets", []):
        raw = s["value"].encode()
        if c.vault.decrypt(raw) is not None:
            await c.db.execute("INSERT OR REPLACE INTO secrets(key, value) VALUES(?,?)", (s["key"], raw))
            restored_secrets += 1
    return {"ok": True, "devices": len(data.get("devices", [])), "secrets": restored_secrets,
            "secrets_skipped": len(data.get("secrets", [])) - restored_secrets}


# ---------------------------------------------------------------------- skills (webhooks)
class SkillTest(BaseModel):
    skill: dict[str, Any]
    id: str | None = None  # an existing skill: its saved header values are used
    input: str = ""


@router.get("/skills")
async def list_skills(_: str = Depends(require_admin)) -> list[dict[str, Any]]:
    return await ctx().skills.list()


@router.post("/skills")
async def create_skill(body: dict[str, Any], _: str = Depends(require_admin)) -> dict[str, Any]:
    from ..services.skills import SkillIn

    return await ctx().skills.save(_skill_in(body, SkillIn))


@router.put("/skills/{skill_id}")
async def update_skill(skill_id: str, body: dict[str, Any], _: str = Depends(require_admin)) -> dict[str, Any]:
    from ..services.skills import SkillError, SkillIn

    try:
        return await ctx().skills.save(_skill_in(body, SkillIn), skill_id)
    except SkillError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/skills/{skill_id}")
async def delete_skill(skill_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    await ctx().skills.delete(skill_id)
    return {"ok": True}


@router.post("/skills/test")
async def test_skill(body: SkillTest, _: str = Depends(require_admin)) -> dict[str, Any]:
    """Call the webhook as the assistant would: the answer, its fields (to map) and the mapped result."""
    from ..services import skills as sk

    data = _skill_in(body.skill, sk.SkillIn)
    if body.id:
        saved = await ctx().skills.get(body.id, secrets=True)
        if saved:
            data.headers = {k: v or saved["headers"].get(k, "") for k, v in data.headers.items()}
    from ..services import localtime

    c = ctx()
    settings = await c.store.get()
    now = await localtime.now(settings, c.weather)
    started = time.perf_counter()
    try:
        answer, status = await sk.call(data, body.input, now)
    except sk.SkillError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "status": status, "ms": round((time.perf_counter() - started) * 1000),
            "data": answer if not isinstance(answer, str) else answer[:5000],
            "paths": sk.paths(answer) if not isinstance(answer, str) else [],
            "mapped": sk.map_fields(answer, data.fields) if data.fields and not isinstance(answer, str) else None,
            "variables": localtime.variables(now, "es", settings.general.clock_format)}


def _skill_in(body: dict[str, Any], model: Any) -> Any:
    from pydantic import ValidationError

    try:
        return model(**{k: v for k, v in body.items() if k != "id"})
    except ValidationError as exc:
        first = exc.errors()[0]
        raise HTTPException(422, f"{'.'.join(str(x) for x in first['loc'])}: {first['msg']}") from exc


# ------------------------------------------------------------------ cameras
class CameraProbeBody(BaseModel):
    address: str = Field(min_length=1, max_length=500)
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=256)


class CameraBody(BaseModel):
    address: str | None = Field(default=None, max_length=500)  # empty when only the name/room change
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=256)  # empty keeps the stored one
    name: str | None = Field(default=None, max_length=48)
    room: str | None = Field(default=None, max_length=48)
    enabled: bool | None = None
    quality: str | None = Field(default=None, pattern=r"^(auto|low|high)$")
    alerts: bool | None = None  # watch this camera and alert when one of alert_labels appears
    alert_labels: list[str] | None = Field(default=None, max_length=20)


@router.get("/cameras")
async def cameras_admin_list(_: str = Depends(require_admin)) -> list[dict[str, Any]]:
    cams = ctx().assistant.cameras
    out = []
    for c in await cams.items():
        user, pw = await cams.credentials(c["id"])
        out.append({**cams.public(c, user), "has_password": bool(pw), "error": cams.status(c["id"])})
    return out


@router.post("/cameras/probe")
async def cameras_probe(body: CameraProbeBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    """Look at a camera before adding it: what it is, its streams, whether it moves."""
    from ..services.cameras import CameraError, hide

    try:
        return {"ok": True, **await ctx().assistant.cameras.probe(body.address, body.username, body.password)}
    except CameraError as e:
        return {"ok": False, "error": hide(str(e), body.password or "")}


@router.post("/cameras")
async def cameras_add(body: CameraBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    from ..services.cameras import CameraError

    if not body.address:
        raise HTTPException(400, "Write the camera's address")
    try:
        return await ctx().assistant.cameras.save(body.model_dump())
    except CameraError as e:
        raise HTTPException(400, str(e)) from e


@router.put("/cameras/{camera_id}")
async def cameras_update(camera_id: str, body: CameraBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    from ..services.cameras import CameraError

    try:
        return await ctx().assistant.cameras.save(body.model_dump(), camera_id)
    except CameraError as e:
        raise HTTPException(404 if str(e) == "No such camera" else 400, str(e)) from e


@router.delete("/cameras/{camera_id}")
async def cameras_delete(camera_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    await ctx().assistant.cameras.delete(camera_id)
    return {"ok": True}


@router.post("/cameras/{camera_id}/test-alert")
async def cameras_test_alert(camera_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    """An alert now, with the camera's picture (to see how it looks on the displays and in Telegram)."""
    from ..services.cameras import CameraError

    a = ctx().assistant
    try:
        cam = await a.cameras.get(camera_id)
        jpg = await a.cameras.snapshot(camera_id)
    except CameraError as e:
        raise HTTPException(400, str(e)) from e
    found = await a.detector.detect(jpg, (await ctx().store.get()).cameras.min_score) if a.detector.available else []
    hits = found or [{"label": "person", "label_es": "persona", "score": 1.0, "box": [0.0, 0.0, 0.0, 0.0]}]
    return await a.camera_alerts.alert(cam, jpg, hits)


# ------------------------------------------------------------------ telegram
@router.get("/telegram")
async def telegram_status(_: str = Depends(require_admin)) -> dict[str, Any]:
    return await ctx().assistant.telegram.status()


@router.put("/telegram/token")
async def telegram_token(body: SecretBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    from ..services.telegram import TOKEN_SECRET, TelegramError

    bot = ctx().assistant.telegram
    token = (body.value or "").strip()
    if token:
        try:
            me = await bot.check(token)
        except TelegramError as e:
            raise HTTPException(400, f"Telegram refused the token: {e}") from e
        await ctx().store.set_secret(TOKEN_SECRET, token)
        await ctx().store.update({"telegram": {"enabled": True}})
        bot.reset()
        bot.me = me
    else:
        await ctx().store.set_secret(TOKEN_SECRET, None)
        await ctx().store.update({"telegram": {"enabled": False}})
        bot.reset()
    bot.start()
    return await bot.status()


@router.post("/telegram/link")
async def telegram_link(_: str = Depends(require_admin)) -> dict[str, Any]:
    from ..services.telegram import LINK_TTL_S

    bot = ctx().assistant.telegram
    status = await bot.status()
    if not status["bot"]:
        raise HTTPException(400, "Save the bot's token first")
    return {"code": bot.new_link_code(), "expires_in": LINK_TTL_S, "bot": status["bot"]}


@router.delete("/telegram/chats/{chat_id}")
async def telegram_unlink(chat_id: int, _: str = Depends(require_admin)) -> dict[str, Any]:
    s = await ctx().store.get()
    await ctx().store.update({"telegram": {"chats": [c for c in s.telegram.chats if int(c["id"]) != chat_id]}})
    return await ctx().assistant.telegram.status()


@router.post("/telegram/test")
async def telegram_test(_: str = Depends(require_admin)) -> dict[str, Any]:
    from ..services.telegram import TelegramError

    try:
        sent = await ctx().assistant.telegram.test()
    except TelegramError as e:
        raise HTTPException(400, str(e)) from e
    return {"sent": sent}


# --------------------------------------------------------------------------- recordings
def _ranged(path: Any, request: Request, media_type: str, download: str | None = None) -> Any:
    """A file with Range support: the player jumps anywhere without loading it all."""
    import re as _re

    from fastapi.responses import Response, StreamingResponse

    size = path.stat().st_size
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{download}"'
    m = _re.match(r"bytes=(\d*)-(\d*)", request.headers.get("range", ""))
    if not m or (not m.group(1) and not m.group(2)):
        start, end, status_code = 0, size - 1, 200
    else:
        if m.group(1):
            start = int(m.group(1))
            end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
        else:  # the last N bytes
            start, end = max(0, size - int(m.group(2))), size - 1
        if start >= size or start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        status_code = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(end - start + 1)

    def chunks() -> Any:
        with path.open("rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                data = fh.read(min(1024 * 1024, left))
                if not data:
                    break
                left -= len(data)
                yield data

    return StreamingResponse(chunks(), status_code=status_code, media_type=media_type, headers=headers)


@router.get("/recordings")
async def recordings_list(camera: str = "", since: float = 0, until: float = 0, _: str = Depends(require_admin)) -> dict[str, Any]:
    rec = ctx().assistant.recorder
    return {"items": rec.list(camera or None, since, until), "status": await rec.status()}


@router.get("/recordings/{rec_id}.mp4")
async def recording_video(rec_id: str, request: Request, download: bool = False, _: str = Depends(require_admin)) -> Any:
    rec = ctx().assistant.recorder
    path = rec.video(rec_id)
    if not path:
        raise HTTPException(404, "That recording no longer exists")
    name = None
    if download:
        m = rec.get(rec_id) or {}
        import datetime as _dt

        from ..services import localtime

        tz = await localtime.zone(await ctx().store.get(), ctx().assistant.weather)
        stamp = _dt.datetime.fromtimestamp(m.get("start", 0), tz).strftime("%Y-%m-%d_%H-%M")
        safe = "".join(ch for ch in (m.get("camera") or "camera") if ch.isalnum() or ch in " -_").strip() or "camera"
        name = f"{safe}_{stamp}.mp4"
    return _ranged(path, request, "video/mp4", name)


@router.get("/recordings/{rec_id}.jpg")
async def recording_thumb(rec_id: str, _: str = Depends(require_admin)) -> Any:
    from fastapi.responses import FileResponse

    path = ctx().assistant.recorder.thumb(rec_id)
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.delete("/recordings/{rec_id}")
async def recording_delete(rec_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    if not ctx().assistant.recorder.delete(rec_id):
        raise HTTPException(404, "That recording no longer exists")
    return {"ok": True}


class RecordingsDelete(BaseModel):
    ids: list[str] = []


@router.post("/recordings/delete")
async def recordings_delete(body: RecordingsDelete, _: str = Depends(require_admin)) -> dict[str, Any]:
    rec = ctx().assistant.recorder
    return {"deleted": sum(1 for i in body.ids[:500] if rec.delete(i))}
