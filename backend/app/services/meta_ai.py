"""Meta Model API (Muse models), cloud and optional.

* Chat: OpenAI-compatible ``/chat/completions`` with function calling, used as the
  assistant's language model (``muse-spark-*``, ``muse-ember-*``, ``muse-wonder-*``).
* Speech-to-text: ``/asr/transcribe`` with ``muse-voice-transcribe-1.0``. It only
  accepts mono 16-bit PCM WAV at 16 or 24 kHz, so callers convert first.

Meta has no text-to-speech model; replies are still spoken by ElevenLabs or Piper.
Docs: https://dev.meta.ai/docs
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

log = logging.getLogger("lumi.meta")

META_API = "https://api.meta.ai/v1"
META_SECRET = "meta_model_api_key"
META_MODELS = ["muse-spark-1.3", "muse-ember-1.1", "muse-wonder-1.0"]
META_STT_MODEL = "muse-voice-transcribe-1.0"


class MetaError(Exception):
    """The Meta Model API refused or failed a request."""


def _raise_for(resp: httpx.Response) -> None:
    if resp.status_code == 200:
        return
    detail = resp.text[:300]
    try:
        err = resp.json().get("error")
        if isinstance(err, dict):
            detail = err.get("message") or detail
        elif isinstance(err, str):
            detail = err
    except Exception:  # noqa: BLE001 - body is not JSON
        pass
    raise MetaError(f"Meta API HTTP {resp.status_code}: {detail}")


async def chat(key: str, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
               reasoning_effort: str | None = "low", timeout: float = 90) -> dict[str, Any]:
    """One chat-completions round. Returns ``choices[0].message`` (OpenAI shape)."""
    body: dict[str, Any] = {"model": model, "messages": messages}
    if tools:
        body["tools"] = tools  # tool_choice must stay "auto" (the default) on Meta
    if reasoning_effort:
        body["reasoning_effort"] = reasoning_effort
    headers = {"Authorization": f"Bearer {key}"}
    async with httpx.AsyncClient(timeout=timeout, headers=headers) as client:
        resp = await client.post(f"{META_API}/chat/completions", json=body)
        if resp.status_code == 400 and reasoning_effort and "reasoning" in resp.text.lower():
            # Non-reasoning model: retry without the parameter.
            body.pop("reasoning_effort", None)
            resp = await client.post(f"{META_API}/chat/completions", json=body)
    _raise_for(resp)
    choices = resp.json().get("choices") or []
    if not choices:
        raise MetaError("Meta API returned no choices")
    return choices[0].get("message") or {}


async def transcribe(key: str, wav: bytes, timeout: float = 60) -> str:
    """Transcribe a mono PCM16 WAV clip (16/24 kHz, at most 10 minutes)."""
    request = {"model": META_STT_MODEL, "mode": "PUSH_TO_TALK", "audioEncoding": "WAV"}
    files = {
        "request": (None, json.dumps(request), "application/json"),
        "audio": ("speech.wav", wav, "audio/wav"),
    }
    async with httpx.AsyncClient(timeout=timeout, headers={"Authorization": f"Bearer {key}"}) as client:
        resp = await client.post(f"{META_API}/asr/transcribe", files=files)
    _raise_for(resp)
    data = resp.json()
    transcript = data.get("transcript")
    if isinstance(transcript, str):
        return transcript.strip()
    turns = data.get("turns") or []
    return " ".join(str(t.get("text") or t.get("transcript") or "").strip() for t in turns if isinstance(t, dict)).strip()


async def verify_key(key: str) -> None:
    """Raise MetaError when Meta rejects the key."""
    async with httpx.AsyncClient(timeout=15, headers={"Authorization": f"Bearer {key}"}) as client:
        resp = await client.get(f"{META_API}/models")
    if resp.status_code in (401, 403):
        raise MetaError(f"Meta rejected the key (HTTP {resp.status_code})")
    if resp.status_code >= 500:
        raise MetaError(f"Meta API unavailable (HTTP {resp.status_code})")
