"""OpenRouter (openrouter.ai, cloud, optional): the backup for NVIDIA.

When the NVIDIA key is missing or rejected, Lumi asks OpenRouter for the same models where
OpenRouter offers them, with one key:

- Speech recognition: Whisper large-v3, the model NVIDIA hosts, on
  ``POST /api/v1/audio/transcriptions`` (OpenAI multipart). Audio on OpenRouter needs a
  credit balance (at least $0.50); without it the request fails at once with HTTP 402 and
  Lumi transcribes locally.
- Language model: the NVIDIA chat model the assistant uses (Nemotron), on the
  OpenAI-compatible ``/api/v1/chat/completions``.
- Voice: NVIDIA's Magpie isn't offered, so a free voice is used instead (HeyGen "Gareth",
  male, speaks English and Spanish; then Fish Audio's default), on ``/api/v1/audio/speech``.
  Free models are rate-limited per day; past the limit Lumi falls back to the next voice.
"""

from __future__ import annotations

import io
import re
import time
import wave
from typing import Any

import httpx

OPENROUTER_SECRET = "openrouter_api_key"
API = "https://openrouter.ai/api/v1"
STT_MODEL = "openai/whisper-large-v3"  # what NVIDIA hosts
# Free voices, fastest-sounding male first: (model, voice). Measured Dec 2026: ~0.9 s / ~0.6 s.
TTS_VOICES: tuple[tuple[str, str | None], ...] = (("heygen/heygen-voice-1-turbo:free", "gareth"), ("fish-audio/s3-pro:free", None))
DEFAULT_CHAT_MODEL = "nvidia/nemotron-3.5-lightning"
STT_TIMEOUT_S = 15
TTS_TIMEOUT_S = 20
_HEADERS = {"X-Title": "Lumi"}  # app attribution (optional, OpenRouter docs)
_models_cache: tuple[float, list[str]] | None = None


class OpenRouterError(RuntimeError):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status

    @property
    def lasting(self) -> bool:
        """The key or the balance, not the moment: retrying right away won't help."""
        return self.status in (401, 402, 403)


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", **_HEADERS}


def _error(resp: httpx.Response, what: str) -> OpenRouterError:
    detail = resp.text[:200]
    try:
        err = resp.json().get("error")
        detail = (err.get("message") if isinstance(err, dict) else err) or detail
    except (ValueError, AttributeError):
        pass
    if resp.status_code in (401, 403):
        return OpenRouterError(f"OpenRouter rejected the API key ({detail})", resp.status_code)
    if resp.status_code == 402:
        return OpenRouterError(f"OpenRouter {what} needs credits on the account ({detail})", 402)
    return OpenRouterError(f"OpenRouter {what} failed: HTTP {resp.status_code}: {detail}", resp.status_code)


async def transcribe(key: str, wav: bytes, model: str = STT_MODEL) -> str:
    """Text of a WAV clip; Whisper detects the language (English or Spanish)."""
    async with httpx.AsyncClient(timeout=STT_TIMEOUT_S) as client:
        resp = await client.post(f"{API}/audio/transcriptions", headers=_headers(key), data={"model": model},
                                 files={"file": ("speech.wav", wav, "audio/wav")})
    if resp.status_code >= 400:
        raise _error(resp, "speech recognition")
    try:
        return str(resp.json().get("text") or "").strip()
    except ValueError as exc:
        raise OpenRouterError("OpenRouter answered the transcription with something other than JSON") from exc


def _wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm[: len(pcm) // 2 * 2])
    return buf.getvalue()


async def speak(key: str, text: str) -> bytes:
    """A WAV of `text` in the first free voice that answers (each speaks English and Spanish)."""
    last: OpenRouterError | None = None
    async with httpx.AsyncClient(timeout=TTS_TIMEOUT_S) as client:
        for model, voice in TTS_VOICES:
            body: dict[str, Any] = {"model": model, "input": text[:2000], "response_format": "pcm"}
            if voice:
                body["voice"] = voice
            resp = await client.post(f"{API}/audio/speech", headers=_headers(key), json=body)
            if resp.status_code >= 400:
                last = _error(resp, "voice")
                if last.status in (401, 403):
                    raise last
                continue
            ctype = resp.headers.get("content-type", "")
            if not resp.content or "json" in ctype:
                last = OpenRouterError(f"OpenRouter voice {model} returned no audio")
                continue
            rate = re.search(r"rate=(\d+)", ctype)
            return _wav(resp.content, int(rate.group(1)) if rate else 44100)
    raise last or OpenRouterError("OpenRouter voice failed")


async def chat_models(timeout: float = 15) -> list[str]:
    """OpenRouter's model ids (public list, cached for an hour)."""
    global _models_cache
    if _models_cache and time.time() - _models_cache[0] < 3600:
        return _models_cache[1]
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(f"{API}/models")
    if resp.status_code >= 400:
        raise _error(resp, "model list")
    ids = [str(m.get("id")) for m in resp.json().get("data", []) if isinstance(m, dict) and m.get("id")]
    _models_cache = (time.time(), ids)
    return ids


def same_model(nvidia_model: str, available: list[str]) -> str:
    """OpenRouter's id for an NVIDIA build model: the same id, or the same family without the size
    suffix (nvidia/nemotron-3.5-lightning-30b-a3b -> nvidia/nemotron-3.5-lightning)."""
    if nvidia_model in available:
        return nvidia_model
    family = [m for m in available if ":" not in m and nvidia_model.startswith(m + "-")]
    return max(family, key=len) if family else DEFAULT_CHAT_MODEL


async def key_status(key: str) -> dict[str, Any]:
    """Balance information for the admin page."""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(f"{API}/key", headers=_headers(key))
    if resp.status_code >= 400:
        raise _error(resp, "key check")
    data = resp.json().get("data") or {}
    return {"free_tier": bool(data.get("is_free_tier")), "limit_remaining": data.get("limit_remaining"), "usage": data.get("usage")}
