"""NVIDIA build.nvidia.com (cloud, optional), called directly with the account's API key.

- Language models: OpenAI-compatible ``https://integrate.api.nvidia.com/v1`` (function calling).
- Speech recognition: hosted Whisper large-v3 over Riva gRPC (``grpc.nvcf.nvidia.com:443``),
  about half a second for a spoken command, English and Spanish auto-detected.
- Voice: hosted Magpie TTS Multilingual over the same Riva gRPC endpoint, about half a second
  for a reply. Its speakers (Leo, Diego, Aria…) each speak both English and Spanish.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import threading
import wave
from typing import Any

NVIDIA_SECRET = "nvidia_api_key"
NVIDIA_URL = "https://integrate.api.nvidia.com/v1"
ASR_URI = "grpc.nvcf.nvidia.com:443"
ASR_MODELS = {"whisper-large-v3": "b702f636-f60c-4a3d-a6f4-f3568c13bd7d"}  # model -> NVCF function id
ASR_MODEL = "whisper-large-v3"
ASR_TIMEOUT_S = 15
TTS_FUNCTION = "877104f7-e885-42b9-8de8-f6e4c6303969"  # Magpie TTS Multilingual on NVCF
TTS_MODEL = "Magpie-Multilingual"
TTS_RATE = 44100
TTS_TIMEOUT_S = 20
# Speakers listed by the hosted model (GetRivaSynthesisConfig, Dec 2026), each as EN-US.<name> and ES-US.<name>.
TTS_SPEAKERS = ("Leo", "Diego", "Jason", "Ray", "Pascal", "Aria", "Isabela", "Sofia", "Mia", "Louise")
TTS_DEFAULT = {"en": "Leo", "es": "Diego"}
# Chat models measured fastest with correct tool calls in Spanish (Dec 2026, median of 3:
# tool round / plain answer), best first. Others listed by NVIDIA failed or took 5 s+.
CHAT_MODELS = (
    "nvidia/nemotron-3.5-lightning-30b-a3b",  # 0.84 s / 0.84 s
    "thinkingmachines/inkling-2-mini",  # 0.97 s / 0.92 s
    "poolside/laguna-xs-2.1",  # 1.1 s / 0.4 s
    "stepfun-ai/step-5-preview",  # 1.6 s / 1.2 s
    "mistralai/mistral-large-4-1t-a52b",  # 1.5 s / 3.7 s
)
DEFAULT_MODEL = CHAT_MODELS[0]


class NvidiaError(RuntimeError):
    pass


_services: dict[str, Any] = {}
_lock = threading.Lock()


def _service(key: str, model: str) -> Any:
    """One gRPC channel per key and model, kept open (a new TLS handshake costs ~0.3 s)."""
    import riva.client  # heavy import: only when NVIDIA speech is used

    ident = hashlib.sha256(f"{model}:{key}".encode()).hexdigest()
    with _lock:
        svc = _services.get(ident)
        if svc is None:
            function = TTS_FUNCTION if model == TTS_MODEL else ASR_MODELS[model]
            auth = riva.client.Auth(uri=ASR_URI, use_ssl=True, metadata_args=[
                ["function-id", function], ["authorization", f"Bearer {key}"]])
            svc = riva.client.SpeechSynthesisService(auth) if model == TTS_MODEL else riva.client.ASRService(auth)
            for old in [k for k, v in _services.items() if v[0] == model]:
                del _services[old]  # a new key replaces the old channel
            _services[ident] = (model, svc)
        return svc[1] if isinstance(svc, tuple) else svc


def _forget(key: str, model: str) -> None:
    with _lock:
        _services.pop(hashlib.sha256(f"{model}:{key}".encode()).hexdigest(), None)


def _recognize(key: str, wav: bytes, language: str, model: str) -> str:
    import grpc
    import riva.client
    from riva.client.proto import riva_asr_pb2

    svc = _service(key, model)
    config = riva.client.RecognitionConfig(language_code=language, max_alternatives=1,
                                           enable_automatic_punctuation=True, verbatim_transcripts=False)
    request = riva_asr_pb2.RecognizeRequest(config=config, audio=wav)
    try:
        resp = svc.stub.Recognize(request, metadata=svc.auth.get_auth_metadata(), timeout=ASR_TIMEOUT_S)
    except grpc.RpcError as exc:
        code = exc.code() if hasattr(exc, "code") else None
        detail = (exc.details() if hasattr(exc, "details") else "") or ""
        if code in (grpc.StatusCode.UNAUTHENTICATED, grpc.StatusCode.PERMISSION_DENIED):
            _forget(key, model)
            raise NvidiaError(f"NVIDIA rejected the API key ({detail or code.name})") from exc
        if code == grpc.StatusCode.UNAVAILABLE:
            _forget(key, model)  # broken channel: reconnect next time
        raise NvidiaError(f"NVIDIA speech recognition failed ({code.name if code else 'error'}: {detail[:200]})") from exc
    return " ".join(r.alternatives[0].transcript.strip() for r in resp.results if r.alternatives).strip()


async def transcribe(key: str, wav: bytes, language: str = "multi", model: str = ASR_MODEL) -> str:
    """Transcribe a WAV clip. ``language`` "multi" lets Whisper detect it (en/es/...)."""
    if model not in ASR_MODELS:
        model = ASR_MODEL
    return await asyncio.to_thread(_recognize, key, wav, language or "multi", model)


def tts_voice(speaker: str, language: str) -> tuple[str, str]:
    """(Riva voice name, language code) for a speaker ("Leo", "Leo.Calm") speaking `language`."""
    speaker = (speaker or "").strip() or TTS_DEFAULT["es" if language == "es" else "en"]
    if "." in speaker and speaker.split(".", 1)[0].upper() in ("EN-US", "ES-US"):
        speaker = speaker.split(".", 1)[1]  # a full subvoice name: keep the speaker, follow the reply's language
    locale = "es-US" if language == "es" else "en-US"
    return f"{TTS_MODEL}.{locale.upper()}.{speaker}", locale


def _synthesize(key: str, text: str, voice: str, locale: str) -> bytes:
    import grpc
    from riva.client.proto import riva_audio_pb2, riva_tts_pb2

    svc = _service(key, TTS_MODEL)
    request = riva_tts_pb2.SynthesizeSpeechRequest(text=text, language_code=locale, voice_name=voice, sample_rate_hz=TTS_RATE,
                                                   encoding=riva_audio_pb2.AudioEncoding.LINEAR_PCM)
    try:
        resp = svc.stub.Synthesize(request, metadata=svc.auth.get_auth_metadata(), timeout=TTS_TIMEOUT_S)
    except grpc.RpcError as exc:
        code = exc.code() if hasattr(exc, "code") else None
        detail = (exc.details() if hasattr(exc, "details") else "") or ""
        if code in (grpc.StatusCode.UNAUTHENTICATED, grpc.StatusCode.PERMISSION_DENIED):
            _forget(key, TTS_MODEL)
            raise NvidiaError(f"NVIDIA rejected the API key ({detail or code.name})") from exc
        if code == grpc.StatusCode.UNAVAILABLE:
            _forget(key, TTS_MODEL)
        raise NvidiaError(f"NVIDIA voice failed ({code.name if code else 'error'}: {detail[:200]})") from exc
    if not resp.audio:
        raise NvidiaError("NVIDIA voice returned no audio")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(TTS_RATE)
        w.writeframes(resp.audio)
    return buf.getvalue()


_TRAITS = {"Leo": "male, warm", "Diego": "male, Latin American Spanish", "Jason": "male, bright", "Ray": "male, deep",
           "Pascal": "male, European accent", "Aria": "female, clear", "Isabela": "female, Latin American Spanish",
           "Sofia": "female, soft", "Mia": "female, young", "Louise": "female, European accent"}


def voices() -> list[dict[str, Any]]:
    """Magpie speakers for the admin voice picker (each speaks English and Spanish)."""
    return [{"id": name, "name": name, "description": _TRAITS.get(name, ""), "languages": ["en", "es"], "labels": {},
             "gender": "", "accent": "", "category": "prebuilt", "preview_url": None, "cover": None} for name in TTS_SPEAKERS]


async def speak(key: str, text: str, speaker: str, language: str) -> bytes:
    """A WAV of `text` in the Magpie voice of `speaker`, in English or Spanish."""
    voice, locale = tts_voice(speaker, language)
    return await asyncio.to_thread(_synthesize, key, text[:2000], voice, locale)


def silence(seconds: float = 0.3, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


async def verify_key(key: str) -> None:
    """The model list answers without a key, so check it where it is used: speech recognition."""
    await transcribe(key, silence(), "en")


def pick_model(models: list[str], chosen: str = "") -> str:
    if chosen:
        return chosen
    return next((m for m in CHAT_MODELS if m in models), DEFAULT_MODEL or (models[0] if models else ""))
