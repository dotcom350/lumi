"""Lumi voice engine: speech-to-text (Faster Whisper) and offline TTS (Piper).

Endpoints
  POST /stt     multipart `file` (+ optional `language`, `model`) -> {text, language, duration}
  POST /wav     multipart `file` -> audio/wav (mono, 16 kHz, 16-bit PCM)
  POST /tts     {"text", "voice", "length_scale"} -> audio/wav
  GET  /voices  installed + recommended Piper voices
  GET  /health

Models are downloaded on first use into $MODELS_DIR (a persistent volume):
  * Whisper models via faster-whisper / Hugging Face (Systran/faster-whisper-*)
  * Piper voices from huggingface.co/rhasspy/piper-voices
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format='{"ts":"%(asctime)s","level":"%(levelname)s","msg":"%(message)s"}')
log = logging.getLogger("voice")

MODELS_DIR = Path(os.getenv("MODELS_DIR", "/models"))
WHISPER_DIR = MODELS_DIR / "whisper"
PIPER_DIR = MODELS_DIR / "piper"
DEFAULT_WHISPER = os.getenv("WHISPER_MODEL", "small")
# Telling English from Spanish takes a full encoder pass: "tiny" does it in ~0.9 s where "small"
# takes ~5.5 s on a 4-core CPU, with the same answer. Empty = the transcribing model itself.
DETECT_WHISPER = os.getenv("WHISPER_DETECT_MODEL", "tiny")
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "auto")  # auto | cpu | cuda
WHISPER_COMPUTE = os.getenv("WHISPER_COMPUTE_TYPE", "int8")
WHISPER_ALLOWED = {"tiny", "base", "small", "medium", "large-v3", "large-v3-turbo", "distil-large-v3",
                   "tiny.en", "base.en", "small.en", "medium.en"}
PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
RECOMMENDED_VOICES = [
    "en_US-lessac-medium", "en_US-amy-medium", "en_US-ryan-high", "en_GB-alba-medium",
    "es_ES-davefx-medium", "es_ES-sharvard-medium", "es_MX-claude-high", "es_MX-ald-medium",
]
VOICE_RE = re.compile(r"^([a-z]{2})_([A-Z]{2})-([a-z0-9_]+)-(x_low|low|medium|high)$")

for d in (WHISPER_DIR, PIPER_DIR):
    d.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Lumi voice engine")
_whisper: dict[str, Any] = {}
_piper: dict[str, Any] = {}
_lock = threading.Lock()
_download_locks: dict[str, asyncio.Lock] = {}


# ---------------------------------------------------------------------- STT
def _get_whisper(name: str) -> Any:
    from faster_whisper import WhisperModel

    with _lock:
        if name not in _whisper:
            t = time.time()
            _whisper[name] = WhisperModel(name, device=WHISPER_DEVICE, compute_type=WHISPER_COMPUTE,
                                          download_root=str(WHISPER_DIR))
            log.info("loaded whisper %s in %.1fs", name, time.time() - t)
        return _whisper[name]


def _decode(path: str) -> Any:
    """Decode any container/codec (WAV, WebM/Opus from browsers, ...) to 16 kHz mono
    float32 with ffmpeg, independent of PyAV version quirks."""
    import subprocess

    import numpy as np

    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", path, "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
        capture_output=True, timeout=60,
    )
    if proc.returncode != 0:
        raise HTTPException(400, f"Could not decode audio: {proc.stderr.decode(errors='ignore')[:200]}")
    return np.frombuffer(proc.stdout, np.int16).astype(np.float32) / 32768.0


def _transcribe(path: str, language: str | None, model: str, prompt: str = "") -> dict[str, Any]:
    m = _get_whisper(model)
    audio = _decode(path)
    if audio.size < 1600:
        return {"text": "", "language": language or "en", "language_probability": 0.0, "duration": 0.0}
    if not language:
        # Only English and Spanish are supported: pick the likelier of the two instead
        # of letting Whisper choose among ~100 languages (avoids misdetections).
        try:
            detector = _get_whisper(DETECT_WHISPER) if DETECT_WHISPER in WHISPER_ALLOWED and not DETECT_WHISPER.endswith(".en") else m
            _, _, probs = detector.detect_language(audio)
            scores = dict(probs)
            language = "es" if scores.get("es", 0) > scores.get("en", 0) else "en"
        except Exception:  # noqa: BLE001 - older faster-whisper: fall back to auto-detect
            language = None
    segments, info = m.transcribe(
        audio,
        language=language or None,
        beam_size=1,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400},
        condition_on_previous_text=False,
        initial_prompt=prompt or None,  # e.g. the wake name, so an unusual name is spelled as expected
    )
    text = " ".join(s.text.strip() for s in segments).strip()
    return {"text": text, "language": info.language, "language_probability": round(info.language_probability, 3),
            "duration": round(info.duration, 2)}


@app.post("/stt")
async def stt(file: UploadFile = File(...), language: str = Form(""), model: str = Form(""), prompt: str = Form("")) -> dict[str, Any]:
    model = model or DEFAULT_WHISPER
    if model not in WHISPER_ALLOWED:
        raise HTTPException(400, f"Unsupported model {model}")
    if language and language not in ("en", "es"):
        language = ""
    data = await file.read()
    if not data:
        raise HTTPException(400, "empty audio")
    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    with tempfile.NamedTemporaryFile(suffix=suffix) as tmp:
        tmp.write(data)
        tmp.flush()
        started = time.time()
        result = await asyncio.to_thread(_transcribe, tmp.name, language or None, model, prompt[:200])
    result["elapsed"] = round(time.time() - started, 2)
    log.info("stt %.2fs audio -> %d chars in %.2fs", result["duration"], len(result["text"]), result["elapsed"])
    return result


@app.post("/wav")
async def to_wav(file: UploadFile = File(...)) -> Response:
    """Convert any audio (e.g. browser WebM/Opus) to mono 16 kHz 16-bit PCM WAV,
    the only format cloud STT such as Meta Muse Voice Transcribe accepts."""
    import numpy as np

    data = await file.read()
    if not data:
        raise HTTPException(400, "empty audio")
    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    with tempfile.NamedTemporaryFile(suffix=suffix) as tmp:
        tmp.write(data)
        tmp.flush()
        samples = await asyncio.to_thread(_decode, tmp.name)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm)
    return Response(buf.getvalue(), media_type="audio/wav")


# ---------------------------------------------------------------------- TTS
async def _ensure_voice(voice: str) -> Path:
    m = VOICE_RE.match(voice)
    if not m:
        raise HTTPException(400, "Invalid voice id")
    onnx = PIPER_DIR / f"{voice}.onnx"
    cfg = PIPER_DIR / f"{voice}.onnx.json"
    if onnx.exists() and cfg.exists():
        return onnx
    lock = _download_locks.setdefault(voice, asyncio.Lock())
    async with lock:
        if onnx.exists() and cfg.exists():
            return onnx
        lang, region, name, quality = m.groups()
        base = f"{PIPER_BASE}/{lang}/{lang}_{region}/{name}/{quality}/{voice}"
        log.info("downloading piper voice %s", voice)
        async with httpx.AsyncClient(timeout=300, follow_redirects=True) as c:
            for url, target in ((f"{base}.onnx.json", cfg), (f"{base}.onnx", onnx)):
                resp = await c.get(url)
                if resp.status_code != 200:
                    raise HTTPException(404, f"Voice {voice} not found upstream")
                tmp = target.with_suffix(target.suffix + ".part")
                tmp.write_bytes(resp.content)
                tmp.rename(target)
    return onnx


def _get_piper(path: Path) -> Any:
    from piper import PiperVoice

    key = str(path)
    with _lock:
        if key not in _piper:
            _piper[key] = PiperVoice.load(key)
        return _piper[key]


def _synthesize(path: Path, text: str, length_scale: float) -> bytes:
    voice = _get_piper(path)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        if hasattr(voice, "synthesize_wav"):  # piper-tts >= 1.3
            from piper import SynthesisConfig

            voice.synthesize_wav(text, wav, syn_config=SynthesisConfig(length_scale=length_scale))
        else:  # piper-tts 1.2
            voice.synthesize(text, wav, length_scale=length_scale)
    return buf.getvalue()


class TtsBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    voice: str = "en_US-lessac-medium"
    length_scale: float = Field(default=1.0, ge=0.5, le=2.0)


@app.post("/tts")
async def tts(body: TtsBody) -> Response:
    path = await _ensure_voice(body.voice)
    started = time.time()
    wav = await asyncio.to_thread(_synthesize, path, body.text, body.length_scale)
    log.info("tts %d chars in %.2fs", len(body.text), time.time() - started)
    return Response(wav, media_type="audio/wav")


@app.get("/voices")
async def voices() -> dict[str, Any]:
    installed = sorted(p.name.removesuffix(".onnx") for p in PIPER_DIR.glob("*.onnx"))
    return {"installed": installed, "recommended": RECOMMENDED_VOICES}


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "whisper_loaded": list(_whisper), "piper_loaded": len(_piper), "default_whisper": DEFAULT_WHISPER}


@app.on_event("startup")
async def warmup() -> None:
    if os.getenv("PRELOAD", "1") == "1":
        async def load() -> None:
            try:
                await asyncio.to_thread(_get_whisper, DEFAULT_WHISPER)
                if DETECT_WHISPER in WHISPER_ALLOWED:
                    await asyncio.to_thread(_get_whisper, DETECT_WHISPER)
                for v in ("en_US-lessac-medium", "es_ES-davefx-medium"):
                    await _ensure_voice(v)
            except Exception as exc:  # noqa: BLE001
                log.warning("warmup failed (will retry on demand): %s", exc)
        asyncio.create_task(load())
