"""Google Gemini API (cloud, optional), called directly with an AI Studio API key.

- Language models: native ``generateContent`` with thinking (reasoning) and function calling.
- Speech recognition: a fast Flash-Lite model transcribes the clip (``generateContent`` with inline audio).
- Speech: Gemini TTS models with the prebuilt voices; replies come back as 24 kHz WAV.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from typing import Any

import httpx

log = logging.getLogger("lumi.gemini")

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


# ---------------------------------------------------------------- several keys
# The secret may hold several API keys (one per line, or separated by commas or spaces). Each call
# starts with the key that last worked; a key that hits its quota (429), is rejected (401/403) or
# meets an overloaded or failing server (5xx) rests a while and the next one is tried at once.
_RETRY = {401, 403, 429, 500, 502, 503, 504}
_resting: dict[str, float] = {}  # key -> until (monotonic)
_last_good = ""


def split_keys(raw: str | None) -> list[str]:
    seen: list[str] = []
    for k in re.split(r"[\s,;]+", raw or ""):
        k = k.strip().strip("\"'")
        if k and k not in seen:
            seen.append(k)
    return seen


def key_order(raw: str | None) -> list[str]:
    """The keys to try, best first: the last good one, then the others, resting ones last."""
    keys = split_keys(raw)
    now = time.monotonic()
    return sorted(keys, key=lambda k: (_resting.get(k, 0) > now, k != _last_good, keys.index(k)))


def mark_bad(key: str, status: int) -> None:
    # A wrong or blocked key rests long; quota and overload, a minute.
    _resting[key] = time.monotonic() + (1800 if status in (401, 403) else 60)


def mark_good(key: str) -> None:
    global _last_good
    _last_good = key
    _resting.pop(key, None)


def mask(key: str) -> str:
    return f"…{key[-4:]}" if len(key) > 4 else "…"


async def _send(client: httpx.AsyncClient, method: str, url: str, raw_key: str, **kw: Any) -> httpx.Response:
    """One request, with the next key whenever a key fails in a way another key may not."""
    keys = key_order(raw_key)
    if not keys:
        raise GeminiError("Gemini API key not configured")
    resp: httpx.Response | None = None
    for i, key in enumerate(keys):
        resp = await client.request(method, url, headers=_headers(key), **kw)
        retry = resp.status_code in _RETRY or (resp.status_code == 400 and "api key" in resp.text.lower())
        if not retry:
            if resp.status_code < 400:
                mark_good(key)
            return resp
        mark_bad(key, resp.status_code)
        if i + 1 < len(keys):
            log.warning("Gemini key %s got HTTP %s; trying the next key", mask(key), resp.status_code)
    assert resp is not None
    return resp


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
            resp = await _send(client, "GET", f"{GEMINI_API}/models", key, params=params)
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


_BUDGETS = {"minimal": 0, "low": 1024, "medium": 4096, "high": -1}  # Gemini 2.x thinking budgets (-1 = dynamic)


def _thinking(model: str, reasoning: str) -> dict[str, Any]:
    """Gemini 3+ takes a thinking level; 2.x a token budget (Pro can't switch thinking off)."""
    level = reasoning if reasoning in _BUDGETS else "low"
    if "gemini-2" in model:
        budget = _BUDGETS[level]
        return {"thinkingBudget": 128 if budget == 0 and "pro" in model else budget}
    return {"thinkingLevel": level}


def _contents(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """OpenAI-shaped history -> (system instruction, Gemini contents).

    Tool calls keep the thought signature Gemini gave them: it must come back with the
    call so the model keeps its reasoning across tool rounds."""
    system: list[str] = []
    contents: list[dict[str, Any]] = []
    names: dict[str, str] = {}
    for m in messages:
        role, content = m.get("role"), m.get("content")
        if role == "system":
            system.append(str(content or ""))
        elif role == "user":
            contents.append({"role": "user", "parts": [{"text": str(content or "")}]})
        elif role == "assistant":
            parts: list[dict[str, Any]] = [{"text": content}] if content else []
            for call in m.get("tool_calls") or []:
                fn = call.get("function") or {}
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                names[call.get("id", "")] = fn.get("name", "")
                part: dict[str, Any] = {"functionCall": {"name": fn.get("name", ""), "args": args}}
                if call.get("thought_signature"):
                    part["thoughtSignature"] = call["thought_signature"]
                parts.append(part)
            if parts:
                contents.append({"role": "model", "parts": parts})
        elif role == "tool":
            try:
                output = json.loads(content) if isinstance(content, str) else content
            except json.JSONDecodeError:
                output = {"result": content}
            if not isinstance(output, dict):
                output = {"result": output}
            name = m.get("tool_name") or names.get(m.get("tool_call_id", ""), "")
            part = {"functionResponse": {"name": name, "response": output}}
            if contents and contents[-1]["role"] == "user" and "functionResponse" in contents[-1]["parts"][0]:
                contents[-1]["parts"].append(part)  # parallel calls answer in one turn
            else:
                contents.append({"role": "user", "parts": [part]})
    return "\n\n".join(s for s in system if s), contents


async def chat(key: str, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
               reasoning: str = "low", timeout: float = 90) -> dict[str, Any]:
    """One round with the native API (thinking + function calling).
    Returns an OpenAI-shaped assistant message: role, content, tool_calls."""
    model = model or CHAT_MODEL
    system, contents = _contents(messages)
    body: dict[str, Any] = {"contents": contents, "generationConfig": {"thinkingConfig": _thinking(model, reasoning)}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if tools:
        body["tools"] = [{"functionDeclarations": [
            {"name": t["function"]["name"], "description": t["function"].get("description", ""),
             "parametersJsonSchema": t["function"].get("parameters") or {"type": "object", "properties": {}}}
            for t in tools if t.get("function")]}]
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await _send(client, "POST", f"{GEMINI_API}/models/{model}:generateContent", key, json=body)
    if resp.status_code != 200:
        raise _error(resp)
    data = resp.json()
    if not data.get("candidates"):
        reason = (data.get("promptFeedback") or {}).get("blockReason") or "no candidates"
        raise GeminiError(f"Gemini returned no answer ({reason})")
    parts = (data["candidates"][0].get("content") or {}).get("parts") or []
    calls = []
    for i, p in enumerate(parts):
        fc = p.get("functionCall") if isinstance(p, dict) else None
        if fc:
            call = {"id": fc.get("id") or f"call_{i}", "type": "function",
                    "function": {"name": fc.get("name", ""), "arguments": fc.get("args") or {}}}
            if p.get("thoughtSignature"):
                call["thought_signature"] = p["thoughtSignature"]
            calls.append(call)
    msg: dict[str, Any] = {"role": "assistant", "content": _text(data)}
    if calls:
        msg["tool_calls"] = calls
    return msg


async def describe_image(key: str, jpg: bytes, prompt: str, model: str = "", timeout: float = 30) -> str:
    """What a picture shows, in answer to ``prompt`` (a camera's photo: "what's there?")."""
    body = {
        "contents": [{"role": "user", "parts": [
            {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(jpg).decode()}},
            {"text": prompt},
        ]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 400},
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await _send(client, "POST", f"{GEMINI_API}/models/{model or CHAT_MODEL}:generateContent", key, json=body)
    if resp.status_code != 200:
        raise _error(resp)
    return _text(resp.json()).strip()


async def transcribe(key: str, wav: bytes, model: str = "", timeout: float = 20) -> str:
    body = {
        "contents": [{"role": "user", "parts": [
            {"text": TRANSCRIBE_PROMPT},
            {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(wav).decode()}},
        ]}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 400},
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await _send(client, "POST", f"{GEMINI_API}/models/{model or STT_MODEL}:generateContent", key, json=body)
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
        resp = await _send(client, "POST", f"{GEMINI_API}/models/{model or TTS_MODEL}:generateContent", key, json=body)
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
