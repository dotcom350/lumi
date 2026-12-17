"""Speech I/O.

STT: the selected cloud recogniser (NVIDIA Whisper large-v3, Gemini or Meta Muse) when its
     API key is saved; when it fails, the other cloud recognisers that have a key (OpenRouter's
     Whisper large-v3 right after NVIDIA); finally Faster Whisper in the voice-engine (local,
     slower on small CPUs).
TTS: NVIDIA, ElevenLabs, Fish Audio or Gemini when selected and an API key is saved; when it
     fails (no network, quota, invalid key), the other cloud voices with a key (OpenRouter's
     free voice right after NVIDIA), then Piper in the voice-engine. Each language has its own
     voice, so a reply is spoken in the voice of the language it is in.
A provider that rejects its key (or has no credit) is skipped for a few minutes, so every
request doesn't wait for the same refusal first.
All TTS output is normalised to 16-bit PCM WAV so browsers and device agents can
play it and compute real output levels.
"""

from __future__ import annotations

import io
import logging
import time
import uuid
import wave
from dataclasses import dataclass
from typing import Any

import httpx

from ..models import Settings
from . import gemini, meta_ai, nvidia, openrouter
from .settings_store import SettingsStore

log = logging.getLogger("lumi.speech")

ELEVEN_API = "https://api.elevenlabs.io/v1"
ELEVEN_V2 = "https://api.elevenlabs.io/v2"
ELEVEN_SECRET = "elevenlabs_api_key"
ELEVEN_RATE = 22050
# Models that accept a language_code hint (multilingual_v2 does not).
ELEVEN_LANGUAGE_CODE = ("eleven_flash_v2_5", "eleven_turbo_v2_5", "eleven_v3")
FISH_API = "https://api.fish.audio"
FISH_SECRET = "fishaudio_api_key"
FISH_RATE = 24000
# "Daniel" (premade, British, composed newsreader voice): used when no voice is chosen and
# the key isn't allowed to list the account's voices. Multilingual models speak Spanish too.
ELEVEN_DEFAULT_VOICE = "onwK4e9ZLuTAKqWW03F9"
FISH_MODELS = ("s3-pro", "s3-pro-free", "s2.1-pro", "drama-3")
FISH_CDN = "https://public-platform.r2.fish.audio/"
CLIP_TTL_S = 300
# Cloud speech recognition, fastest first: also the order tried when the chosen one fails.
CLOUD_STT = ("nvidia", "openrouter", "gemini", "meta")
STT_SECRETS = {"nvidia": nvidia.NVIDIA_SECRET, "openrouter": openrouter.OPENROUTER_SECRET, "gemini": gemini.GEMINI_SECRET,
               "meta": meta_ai.META_SECRET}
CLOUD_TTS = ("nvidia", "openrouter", "elevenlabs", "fishaudio", "gemini")
TTS_SECRETS = {"nvidia": nvidia.NVIDIA_SECRET, "openrouter": openrouter.OPENROUTER_SECRET, "elevenlabs": ELEVEN_SECRET,
               "fishaudio": FISH_SECRET, "gemini": gemini.GEMINI_SECRET}
SKIP_REJECTED_S = 300  # how long a provider that refused its key (or has no credit) is passed over


def lasting_failure(exc: BaseException) -> bool:
    """A refusal that the next request would get too: rejected key, no credit, blocked account."""
    if isinstance(exc, openrouter.OpenRouterError):
        return exc.lasting
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (401, 402, 403)
    said = str(exc).lower()
    return "rejected the api key" in said or "http 401" in said or "http 403" in said


@dataclass
class Clip:
    id: str
    wav: bytes
    created: float
    provider: str


class SpeechService:
    def __init__(self, store: SettingsStore, voice_engine_url: str) -> None:
        self.store = store
        self.voice_url = voice_engine_url.rstrip("/")
        self._clips: dict[str, Clip] = {}
        self._eleven_voices: tuple[float, list[dict[str, Any]]] | None = None
        self._skip: dict[str, float] = {}  # "stt:nvidia:<key hash>" -> monotonic time to try again

    def _skipped(self, kind: str, name: str, key: str) -> bool:
        return self._skip.get(f"{kind}:{name}:{hash(key)}", 0) > time.monotonic()

    def _failed(self, kind: str, name: str, key: str, exc: BaseException) -> None:
        if lasting_failure(exc):
            self._skip[f"{kind}:{name}:{hash(key)}"] = time.monotonic() + SKIP_REJECTED_S

    # ------------------------------------------------------------------ STT
    async def transcribe_for(self, audio: bytes, filename: str, content_type: str, settings: Settings,
                             provider: str | None = None) -> dict[str, Any]:
        """Transcribe with the configured cloud provider; when it fails, with another cloud
        provider that has a key, and finally with Whisper in the voice engine.
        Cloud providers do not report the language: the assistant infers it from the text."""
        chosen = provider or settings.voice.stt_provider
        from . import codex
        if chosen in codex.PROVIDERS:
            started = time.perf_counter()
            wav = await self.to_wav(audio, filename, content_type, strict=True)
            text = await codex.transcribe(self.store, chosen, wav)
            return {"text": text, "language": None, "provider": chosen,
                    "latency_ms": round((time.perf_counter() - started) * 1000)}
        if chosen != "whisper":
            order = [chosen, *(p for p in CLOUD_STT if p != chosen)]
            wav: bytes | None = None
            for name in order:
                key = await self.store.get_secret(STT_SECRETS[name])
                if not key:
                    if name == chosen:
                        log.info("%s speech recognition selected but no API key is saved", name)
                    continue
                if self._skipped("stt", name, key) and not (provider and name == chosen):
                    continue
                try:
                    wav = wav or await self.to_wav(audio, filename, content_type)
                    started = time.perf_counter()
                    if name == "nvidia":
                        text = await nvidia.transcribe(key, wav)
                    elif name == "openrouter":
                        text = await openrouter.transcribe(key, wav)
                    elif name == "gemini":
                        text = await gemini.transcribe(key, wav)
                    else:
                        text = await meta_ai.transcribe(key, wav)
                    return {"text": text, "language": None, "provider": name,
                            "latency_ms": round((time.perf_counter() - started) * 1000)}
                except Exception as exc:  # noqa: BLE001
                    log.warning("%s speech recognition failed, trying the next one: %s", name, exc)
                    self._failed("stt", name, key, exc)
        result = await self.transcribe(audio, filename, content_type, None, settings.voice.stt_model)
        elapsed = result.get("elapsed")
        return {**result, "provider": "whisper", "latency_ms": round(elapsed * 1000) if isinstance(elapsed, (int, float)) else None}

    async def to_wav(self, audio: bytes, filename: str, content_type: str, strict: bool = False) -> bytes:
        """Return mono 16-bit PCM WAV at 16/24 kHz, converting in the voice engine when needed."""
        if _is_plain_wav(audio) and (not strict or int.from_bytes(audio[24:28], "little") == 16000):
            return audio
        async with httpx.AsyncClient(timeout=60) as c:
            resp = await c.post(
                f"{self.voice_url}/wav",
                files={"file": (filename, audio, content_type or "application/octet-stream")},
            )
        resp.raise_for_status()
        return resp.content

    async def transcribe(self, audio: bytes, filename: str, content_type: str, language: str | None, model: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=60) as c:
            resp = await c.post(
                f"{self.voice_url}/stt",
                files={"file": (filename, audio, content_type or "application/octet-stream")},
                data={"language": language or "", "model": model},
            )
        resp.raise_for_status()
        return resp.json()

    # ------------------------------------------------------------------ TTS
    async def synthesize(self, text: str, language: str, settings: Settings, *, provider: str | None = None, voice_id: str | None = None) -> Clip:
        """Speak `text` with the voice for `language`. `provider`/`voice_id` override the settings (previews)."""
        voice = settings.voice
        choice = provider or voice.tts_provider
        wav: bytes | None = None
        used = "piper"
        if choice in CLOUD_TTS:
            # A preview tries only the engine asked for; replies also try the other cloud voices.
            order = [choice] if provider else [choice, *(p for p in CLOUD_TTS if p != choice)]
            for name in order:
                key = await self.store.get_secret(TTS_SECRETS[name])
                if not key:
                    if name == choice:
                        log.info("%s selected but no API key is saved", choice)
                    continue
                if not provider and self._skipped("tts", name, key):
                    continue
                override = voice_id if name == choice else None
                try:
                    if name == "nvidia":
                        wav = await nvidia.speak(key, text, override or (voice.nvidia_voice_es if language == "es" else voice.nvidia_voice_en), language)
                    elif name == "openrouter":
                        wav = await openrouter.speak(key, text)
                    elif name == "elevenlabs":
                        wav = await self._elevenlabs(text, key, settings, language, override)
                    elif name == "fishaudio":
                        wav = await self._fish(text, key, settings, language, override)
                    else:
                        wav = await gemini.speak(key, text, override or (voice.gemini_voice_es if language == "es" else voice.gemini_voice_en),
                                                 voice.gemini_tts_model)
                    used = name
                    break
                except Exception as exc:  # noqa: BLE001
                    log.warning("%s TTS failed, trying the next voice: %s", name, exc)
                    self._failed("tts", name, key, exc)
        if wav is None:
            piper_voice = voice.tts_voice_es if language == "es" else voice.tts_voice_en
            async with httpx.AsyncClient(timeout=60) as c:
                resp = await c.post(
                    f"{self.voice_url}/tts",
                    json={"text": text, "voice": piper_voice, "length_scale": 1.0 / voice.tts_speed},
                )
            resp.raise_for_status()
            wav = resp.content
        clip = Clip(id=uuid.uuid4().hex, wav=wav, created=time.time(), provider=used)
        self._gc()
        self._clips[clip.id] = clip
        return clip

    # ElevenLabs ---------------------------------------------------------
    async def _elevenlabs(self, text: str, key: str, settings: Settings, language: str, override: str | None = None) -> bytes:
        v = settings.voice
        voice_id = override or (v.elevenlabs_voice_es if language == "es" else v.elevenlabs_voice_en) or v.elevenlabs_voice_id
        if not voice_id:
            try:
                voices = await self.eleven_voices(key)
            except httpx.HTTPStatusError as exc:
                # A key limited to text-to-speech can't list voices: speak with the default.
                if not missing_permission(exc.response):
                    raise
                voices = []
            voice_id = auto_voice(voices, language) or ELEVEN_DEFAULT_VOICE
        body: dict[str, Any] = {
            "text": text,
            "model_id": v.elevenlabs_model,
            "voice_settings": {
                "stability": v.elevenlabs_stability,
                "similarity_boost": v.elevenlabs_similarity,
                "speed": max(0.7, min(1.2, v.tts_speed)),
            },
        }
        if v.elevenlabs_model in ELEVEN_LANGUAGE_CODE and language in ("en", "es"):
            body["language_code"] = language
        async with httpx.AsyncClient(timeout=30) as c:
            resp = await c.post(
                f"{ELEVEN_API}/text-to-speech/{voice_id}",
                params={"output_format": f"pcm_{ELEVEN_RATE}"},
                headers={"xi-api-key": key, "Content-Type": "application/json"},
                json=body,
            )
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        return pcm_to_wav(resp.content, ELEVEN_RATE)

    async def eleven_voices(self, key: str | None = None, search: str = "") -> list[dict[str, Any]]:
        """Voices on the ElevenLabs account (premade, cloned, saved from the library)."""
        if not search and self._eleven_voices and time.time() - self._eleven_voices[0] < 3600:
            return self._eleven_voices[1]
        key = key or await self.store.get_secret(ELEVEN_SECRET)
        if not key:
            return []
        params: dict[str, Any] = {"page_size": 100}
        if search:
            params["search"] = search
        async with httpx.AsyncClient(timeout=15) as c:
            resp = await c.get(f"{ELEVEN_V2}/voices", params=params, headers={"xi-api-key": key})
        resp.raise_for_status()
        voices = [_eleven_voice(v) for v in resp.json().get("voices", [])]
        if not search:
            self._eleven_voices = (time.time(), voices)
        return voices

    def invalidate_voices(self) -> None:
        self._eleven_voices = None

    # Fish Audio -----------------------------------------------------------
    async def _fish(self, text: str, key: str, settings: Settings, language: str, override: str | None = None) -> bytes:
        v = settings.voice
        reference = override or (v.fish_voice_es if language == "es" else v.fish_voice_en) or v.fish_voice_en or v.fish_voice_es
        body: dict[str, Any] = {
            "text": text,
            "format": "pcm",  # raw 16-bit mono
            "sample_rate": FISH_RATE,
            "latency": "balanced",
            "normalize": True,
            "prosody": {"speed": max(0.5, min(2.0, v.tts_speed)), "volume": 0},
        }
        if language in ("en", "es"):
            body["language"] = language
        if reference:
            body["reference_id"] = reference
        model = v.fish_model if v.fish_model in FISH_MODELS else "s3-pro"
        async with httpx.AsyncClient(timeout=45) as c:
            resp = await c.post(f"{FISH_API}/v1/tts", json=body, headers={"Authorization": f"Bearer {key}", "model": model})
            if resp.status_code == 402 and model != "s3-pro-free":
                # No API credit left: the free tier of the same model still speaks.
                log.info("Fish Audio has no credit for %s; using s3-pro-free", model)
                resp = await c.post(f"{FISH_API}/v1/tts", json=body, headers={"Authorization": f"Bearer {key}", "model": "s3-pro-free"})
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        return pcm_to_wav(resp.content, FISH_RATE)

    async def fish_voices(self, search: str = "", language: str = "", mine: bool = False, key: str | None = None) -> list[dict[str, Any]]:
        """Voice models from the Fish Audio library (most used first), or the account's own."""
        key = key or await self.store.get_secret(FISH_SECRET)
        if not key:
            return []
        params: dict[str, Any] = {"page_size": 48, "page_number": 1, "sort_by": "task_count", "self": "true" if mine else "false"}
        if search:
            params["title"] = search
        if language and not mine:
            params["language"] = language
        async with httpx.AsyncClient(timeout=15) as c:
            resp = await c.get(f"{FISH_API}/model", params=params, headers={"Authorization": f"Bearer {key}"})
        resp.raise_for_status()
        return [_fish_voice(m) for m in resp.json().get("items", []) if isinstance(m, dict) and m.get("_id")]

    async def piper_voices(self) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10) as c:
            resp = await c.get(f"{self.voice_url}/voices")
        resp.raise_for_status()
        return resp.json()

    async def health(self) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=5) as c:
            resp = await c.get(f"{self.voice_url}/health")
        resp.raise_for_status()
        return resp.json()

    def clip(self, clip_id: str) -> Clip | None:
        self._gc()
        return self._clips.get(clip_id)

    def _gc(self) -> None:
        cutoff = time.time() - CLIP_TTL_S
        for k in [k for k, c in self._clips.items() if c.created < cutoff]:
            del self._clips[k]


def _is_plain_wav(audio: bytes) -> bool:
    """True for a mono 16-bit PCM WAV at 16 or 24 kHz (what the device agent sends)."""
    if audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
        return False
    try:
        with wave.open(io.BytesIO(audio)) as w:
            return w.getnchannels() == 1 and w.getsampwidth() == 2 and w.getframerate() in (16000, 24000) and w.getcomptype() == "NONE"
    except (wave.Error, EOFError):
        return False


def pcm_to_wav(pcm: bytes, rate: int, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


# ---------------------------------------------------------------------- voices
def missing_permission(resp: httpx.Response) -> bool:
    """ElevenLabs keys can be limited to some endpoints (401 "missing the permission ...")."""
    return resp.status_code == 401 and "missing the permission" in resp.text


def _eleven_voice(v: dict[str, Any]) -> dict[str, Any]:
    labels = v.get("labels") or {}
    languages = sorted({str(x.get("language")) for x in v.get("verified_languages") or [] if isinstance(x, dict) and x.get("language")})
    if labels.get("language") and labels["language"] not in languages:
        languages.append(labels["language"])
    return {
        "id": v["voice_id"],
        "name": v.get("name", ""),
        "description": v.get("description") or labels.get("description") or "",
        "labels": labels,
        "gender": labels.get("gender", ""),
        "accent": labels.get("accent", ""),
        "languages": languages,
        "category": v.get("category", ""),
        "preview_url": v.get("preview_url"),
        "cover": None,
    }


def _fish_url(value: Any) -> str | None:
    if not value or not isinstance(value, str):
        return None
    return value if value.startswith("http") else FISH_CDN + value.lstrip("/")


def _fish_voice(m: dict[str, Any]) -> dict[str, Any]:
    samples = [x for x in m.get("samples") or [] if isinstance(x, dict) and x.get("audio")]
    return {
        "id": m["_id"],
        "name": m.get("title", ""),
        "description": m.get("description", ""),
        "languages": m.get("languages") or [],
        "tags": m.get("tags") or [],
        "author": (m.get("author") or {}).get("nickname", ""),
        "uses": m.get("task_count", 0),
        "likes": m.get("like_count", 0),
        "preview_url": _fish_url(samples[0]["audio"]) if samples else None,
        "cover": _fish_url(m.get("cover_image")),
    }


def auto_voice(voices: list[dict[str, Any]], language: str) -> str | None:
    """A sensible default when no voice is chosen: a composed British male voice for English
    (assistant-like), a Spanish-speaking male voice for Spanish, else the English pick."""
    if not voices:
        return None

    def male(v: dict[str, Any]) -> bool:
        return v.get("gender", "").lower() == "male"

    if language == "es":
        spanish = [v for v in voices if "es" in v.get("languages", []) or "spanish" in v.get("accent", "").lower()]
        pick = next((v for v in spanish if male(v)), spanish[0] if spanish else None)
        if pick:
            return pick["id"]
    british = [v for v in voices if "brit" in v.get("accent", "").lower()]
    pick = next((v for v in british if male(v)), None) or next((v for v in voices if male(v)), None) or voices[0]
    return pick["id"]
