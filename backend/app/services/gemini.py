"""Google Gemini API (cloud, optional), called directly with an AI Studio API key.

- Language models: OpenAI-compatible ``/v1beta/openai`` (function calling).
- Speech recognition: a fast Flash-Lite model transcribes the clip (``generateContent`` with inline audio).
- Speech: Gemini TTS models with the prebuilt voices; replies come back as 24 kHz WAV.
"""

from __future__ import annotations

import base64
from typing import Any

import httpx

GEMINI_SECRET = "gemini_api_key"
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_OPENAI = f"{GEMINI_API}/openai"
CHAT_MODEL = "gemini-3.5-flash-lite"  # fastest, cheapest current text model
STT_MODEL = "gemini-3.5-flash-lite"
TTS_MODEL = "gemini-3.8-flash-lite-tts"
TTS_MODELS = ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts", "gemini-2.5-flash-preview-tts")
TTS_RATE = 24000
# The 30 prebuilt voices and the docs' one-word character for each.
VOICES = {
    "Charon": "Informative", "Iapetus": "Clear", "Sadaltager": "Knowledgeable", "Orus": "Firm", "Alnilam": "Firm",
    "Algenib": "Gravelly", "Rasalgethi": "Informative", "Schedar": "Even", "Gacrux": "Mature", "Kore": "Firm",
    "Puck": "Upbeat", "Fenrir": "Excitable", "Zephyr": "Bright", "Leda": "Youthful", "Aoede": "Breezy",
    "Callirrhoe": "Easy-going", "Autonoe": "Bright", "Enceladus": "Breathy", "Umbriel": "Easy-going",
    "Algieba": "Smooth", "Despina": "Smooth", "Erinome": "Clear", "Laomedeia": "Upbeat", "Achernar": "Soft",
    "Pulcherrima": "Forward", "Achird": "Friendly", "Zubenelgenubi": "Casual", "Vindemiatrix": "Gentle",
    "Sadachbia": "Lively", "Sulafat": "Warm",
}
DEFAULT_VOICE = "Charon"  # calm, informative male voice: assistant-like in English and Spanish
TRANSCRIBE_PROMPT = ("Transcribe this voice command exactly as spoken, in the language spoken (usually Spanish or English). "
                     "Reply with the transcript only. If there is no speech, reply with nothing.")


class GeminiError(RuntimeError):
    pass


def _headers(key: str) -> dict[str, str]:
    return {"x-goog-api-key": key, "Content-Type": "application/json"}


def _error(resp: httpx.Response) -> GeminiError:
    try:
        err = resp.json().get("error") or {}
        said = err.get("message") if isinstance(err, dict) else str(err)
    except ValueError:
        said = resp.text[:200]
    said = str(said or "").strip()
    if resp.status_code in (401, 403) or (resp.status_code == 400 and "api key" in said.lower()):
        return GeminiError(f"Gemini rejected the API key (HTTP {resp.status_code}: {said})")
    return GeminiError(f"Gemini error HTTP {resp.status_code}: {said or resp.text[:200]}")


def _text(data: dict[str, Any]) -> str:
    parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")).strip()


async def list_models(key: str, timeout: float = 15) -> list[dict[str, Any]]:
    """Models the key can use: id, name and what they do (generateContent ...)."""
    out: list[dict[str, Any]] = []
    token = ""
    async with httpx.AsyncClient(timeout=timeout) as client:
        for _ in range(5):
            params: dict[str, Any] = {"pageSize": 200}
            if token:
                params["pageToken"] = token
            resp = await client.get(f"{GEMINI_API}/models", params=params, headers=_headers(key))
            if resp.status_code != 200:
                raise _error(resp)
            data = resp.json()
            for m in data.get("models") or []:
                out.append({"id": str(m.get("name", "")).removeprefix("models/"), "name": m.get("displayName", ""),
                            "methods": m.get("supportedGenerationMethods") or []})
            token = data.get("nextPageToken") or ""
            if not token:
                break
    return [m for m in out if m["id"]]


def chat_models(models: list[dict[str, Any]]) -> list[str]:
    """Text models for the assistant, fastest families first."""
    skip = ("tts", "embed", "image", "live", "transcribe", "native-audio", "aqa", "imagen", "veo", "robotics", "computer-use")
    ids = [m["id"] for m in models if "generateContent" in m.get("methods", []) and not any(s in m["id"] for s in skip)]

    def score(model_id: str) -> tuple[int, int, str]:
        tier = 0 if "flash-lite" in model_id else 1 if "flash" in model_id else 2
        return (tier, 1 if ("preview" in model_id or "exp" in model_id) else 0, model_id)

    return sorted(dict.fromkeys(ids), key=score)


def tts_models(models: list[dict[str, Any]]) -> list[str]:
    found = [m["id"] for m in models if "tts" in m["id"]]
    return sorted(found, key=lambda i: (i not in TTS_MODELS, TTS_MODELS.index(i) if i in TTS_MODELS else 0, i))


async def transcribe(key: str, wav: bytes, model: str = "", timeout: float = 20) -> str:
    body = {
        "contents": [{"role": "user", "parts": [
            {"text": TRANSCRIBE_PROMPT},
            {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(wav).decode()}},
        ]}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 400},
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(f"{GEMINI_API}/models/{model or STT_MODEL}:generateContent", json=body, headers=_headers(key))
    if resp.status_code != 200:
        raise _error(resp)
    return _text(resp.json())


async def speak(key: str, text: str, voice: str = "", model: str = "", timeout: float = 30) -> bytes:
    """Spoken ``text`` as WAV (24 kHz mono 16-bit)."""
    body = {
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {"responseModalities": ["AUDIO"],
                             "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice or DEFAULT_VOICE}}}},
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(f"{GEMINI_API}/models/{model or TTS_MODEL}:generateContent", json=body, headers=_headers(key))
    if resp.status_code != 200:
        raise _error(resp)
    parts = ((resp.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
    blob = next((p.get("inlineData") or p.get("inline_data") for p in parts if isinstance(p, dict) and (p.get("inlineData") or p.get("inline_data"))), None)
    if not blob or not blob.get("data"):
        raise GeminiError("Gemini returned no audio")
    audio = base64.b64decode(blob["data"])
    if audio[:4] == b"RIFF":
        return audio
    from .speech import pcm_to_wav  # raw 16-bit PCM (audio/L16;rate=24000)

    mime = str(blob.get("mimeType") or blob.get("mime_type") or "")
    rate = TTS_RATE
    if "rate=" in mime:
        try:
            rate = int(mime.split("rate=")[1].split(";")[0])
        except ValueError:
            pass
    return pcm_to_wav(audio, rate)


def voices() -> list[dict[str, Any]]:
    return [{"id": name, "name": name, "description": trait, "languages": ["en", "es"], "labels": {}, "gender": "",
             "accent": "", "category": "prebuilt", "preview_url": None, "cover": None} for name, trait in VOICES.items()]
