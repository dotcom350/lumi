"""On-device voice loop: microphone -> OpenWakeWord -> VAD-bounded recording ->
server (Faster Whisper + Ollama + TTS) -> reply playback.

Levels sent to the display are measured from the real microphone input and the
real reply audio, so the orb animation reflects actual sound.
"""

from __future__ import annotations

import asyncio
import io
import logging
import time
import wave
from collections import deque
from typing import Any, Awaitable, Callable

import httpx
import numpy as np

from . import system

log = logging.getLogger("agent.voice")

RATE = 16000
FRAME = 1280  # 80 ms, the chunk size OpenWakeWord expects
PREROLL_FRAMES = 4
MAX_RECORD_S = 20.0
NO_SPEECH_TIMEOUT_S = 4.0
END_SILENCE_S = 1.3  # people pause to think mid-sentence; shorter cuts them off

Emit = Callable[[dict[str, Any]], Awaitable[None]]
Hook = Callable[[], Awaitable[None]]


def rms_level(samples: np.ndarray) -> float:
    """0..1 loudness from int16/float samples (dBFS mapped over 60 dB)."""
    if samples.size == 0:
        return 0.0
    x = samples.astype(np.float32)
    if samples.dtype == np.int16:
        x /= 32768.0
    rms = float(np.sqrt(np.mean(x * x)) + 1e-9)
    return max(0.0, min(1.0, (20 * np.log10(rms) + 60) / 60))


class VoiceLoop:
    def __init__(self, cfg: Any, emit: Emit, duck: Hook, unduck: Hook) -> None:
        self.cfg = cfg
        self.emit = emit
        self.duck = duck
        self.unduck = unduck
        self.device_id: str | None = None
        self.settings: dict[str, Any] = {}
        self.muted = False
        self.input_device: str | int | None = None
        self.output_device: str | int | None = None
        self._queue: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=200)
        self._stream: Any = None
        self._model: Any = None
        self._model_key: tuple = ()
        self._busy = False
        self._manual = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------------ lifecycle
    @property
    def voice_settings(self) -> dict[str, Any]:
        return self.settings.get("voice", {})

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.create_task(self._run())

    def update_settings(self, settings: dict[str, Any]) -> None:
        self.settings = settings
        key = (tuple(self.voice_settings.get("wake_words", [])), tuple(self.voice_settings.get("custom_wake_word_models", [])))
        if key != self._model_key:
            self._model = None  # reloaded lazily with the new wake words

    async def set_muted(self, muted: bool) -> None:
        self.muted = muted
        if muted:
            self._close_stream()
        await self.emit({"type": "mic", "muted": muted})

    def trigger(self) -> None:
        """Start listening without the wake word (tap-to-talk)."""
        self._manual.set()

    # ------------------------------------------------------------------ audio input
    def _open_stream(self) -> None:
        import sounddevice as sd

        def callback(indata: np.ndarray, frames: int, t: Any, status: Any) -> None:
            if self._loop is None:
                return
            chunk = indata[:, 0].copy()
            self._loop.call_soon_threadsafe(self._put, chunk)

        self._stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME,
                                      device=self.input_device, callback=callback)
        self._stream.start()
        log.info("microphone open (%s)", self.input_device or "default")

    def _put(self, chunk: np.ndarray) -> None:
        if self._queue.full():
            self._queue.get_nowait()
        self._queue.put_nowait(chunk)

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:  # noqa: BLE001
                pass
            self._stream = None
            log.info("microphone closed")

    def _load_model(self) -> Any:
        import openwakeword
        from openwakeword.model import Model

        names = list(self.voice_settings.get("wake_words") or ["hey_jarvis"])
        custom = [p for p in self.voice_settings.get("custom_wake_word_models") or [] if p]
        try:
            openwakeword.utils.download_models(model_names=names)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not download wake word models: %s", exc)
        self._model = Model(wakeword_models=names + custom, inference_framework="onnx")
        self._model_key = (tuple(names), tuple(custom))
        log.info("wake words loaded: %s", list(self._model.models))
        return self._model

    # ------------------------------------------------------------------ main loop
    async def _run(self) -> None:
        preroll: deque[np.ndarray] = deque(maxlen=PREROLL_FRAMES)
        while True:
            try:
                if self.muted or self.device_id is None:
                    self._close_stream()
                    await asyncio.sleep(0.5)
                    continue
                if self._stream is None:
                    self._open_stream()
                if self._model is None:
                    await asyncio.to_thread(self._load_model)
                try:
                    chunk = await asyncio.wait_for(self._queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    if self._manual.is_set():
                        self._manual.clear()
                        await self._interaction(list(preroll), "manual")
                    continue
                preroll.append(chunk)
                if self._manual.is_set():
                    self._manual.clear()
                    await self._interaction(list(preroll), "manual")
                    continue
                if self._busy:
                    continue
                scores = await asyncio.to_thread(self._model.predict, chunk)
                threshold = 1.0 - float(self.voice_settings.get("wake_sensitivity", 0.5))
                hit = max(scores.items(), key=lambda kv: kv[1]) if scores else (None, 0)
                if hit[0] and hit[1] >= threshold:
                    log.info("wake word %s (%.2f)", hit[0], hit[1])
                    self._model.reset()
                    await self._interaction(list(preroll), hit[0])
                    preroll.clear()
            except asyncio.CancelledError:
                self._close_stream()
                return
            except Exception as exc:  # noqa: BLE001
                log.exception("voice loop error: %s", exc)
                self._close_stream()
                await self.emit({"type": "assistant_state", "state": "error", "message": "Microphone error"})
                await asyncio.sleep(3)

    async def _interaction(self, preroll: list[np.ndarray], wake_word: str) -> None:
        self._busy = True
        ducking = bool(self.settings.get("audio", {}).get("ducking_enabled", True))
        try:
            if ducking:
                await self.duck()
            await self.emit({"type": "assistant_state", "state": "listening", "wake_word": wake_word})
            if self.settings.get("audio", {}).get("activation_sound", True):
                await self._play(*system.chime(), report_levels=False)
                self._drain()
            audio = await self._record()
            if audio is None:
                await self.emit({"type": "assistant_state", "state": "idle"})
                return
            await self.emit({"type": "assistant_state", "state": "processing"})
            reply = await self._send(audio)
            if reply and reply.get("audio_url"):
                await self._play_url(reply["audio_url"])
            await self.emit({"type": "assistant_state", "state": "idle"})
        except Exception as exc:  # noqa: BLE001
            log.warning("interaction failed: %s", exc)
            await self.emit({"type": "assistant_state", "state": "error", "message": "I couldn't reach the server"})
        finally:
            if ducking:
                await self.unduck()
            self._drain()
            self._busy = False

    def _drain(self) -> None:
        while not self._queue.empty():
            self._queue.get_nowait()

    async def _record(self) -> bytes | None:
        """Record until the speaker stops (energy VAD with an adaptive noise floor)."""
        frames: list[np.ndarray] = []
        floor = None
        speech_started = False
        silence_s = 0.0
        started = time.monotonic()
        last_emit = 0.0
        while True:
            chunk = await asyncio.wait_for(self._queue.get(), timeout=2.0)
            frames.append(chunk)
            level = rms_level(chunk)
            now = time.monotonic()
            if now - last_emit > 0.07:
                last_emit = now
                await self.emit({"type": "levels", "source": "mic", "value": round(level, 3)})
            if floor is None:
                floor = level
            if not speech_started:
                floor = 0.9 * floor + 0.1 * level if level < floor + 0.08 else floor
            is_speech = level > floor + (0.07 if speech_started else 0.12)  # softer trailing words still count
            if is_speech:
                speech_started = True
                silence_s = 0.0
            elif speech_started:
                silence_s += FRAME / RATE
            elapsed = now - started
            if speech_started and silence_s >= float(self.voice_settings.get("end_silence_ms") or END_SILENCE_S * 1000) / 1000:
                break
            if not speech_started and elapsed > NO_SPEECH_TIMEOUT_S:
                return None
            if elapsed > MAX_RECORD_S:
                break
        pcm = np.concatenate(frames).astype(np.int16).tobytes()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(pcm)
        return buf.getvalue()

    async def _send(self, wav: bytes) -> dict[str, Any] | None:
        url = f"{self.cfg.http_url}/api/assistant/{self.device_id}/utterance"
        async with httpx.AsyncClient(timeout=120, headers={"Authorization": f"Bearer {self.cfg.token}"}) as c:
            resp = await c.post(url, files={"file": ("speech.wav", wav, "audio/wav")})
        resp.raise_for_status()
        return resp.json()

    async def _play_url(self, path: str) -> None:
        async with httpx.AsyncClient(timeout=30, headers={"Authorization": f"Bearer {self.cfg.token}"}) as c:
            resp = await c.get(f"{self.cfg.http_url}{path}")
        resp.raise_for_status()
        with wave.open(io.BytesIO(resp.content)) as w:
            rate, channels = w.getframerate(), w.getnchannels()
            data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if channels > 1:
            data = data.reshape(-1, channels).mean(axis=1).astype(np.int16)
        await self.emit({"type": "assistant_state", "state": "speaking"})
        await self._play(data.astype(np.float32) / 32768.0, rate)

    async def _play(self, samples: np.ndarray, rate: int, report_levels: bool = True) -> None:
        """Play audio and stream its real loudness envelope to the display."""
        import sounddevice as sd

        sd.play(samples, rate, device=self.output_device)
        if report_levels:
            hop = int(rate * 0.06)
            start = time.monotonic()
            duration = len(samples) / rate
            while (t := time.monotonic() - start) < duration:
                i = int(t * rate)
                await self.emit({"type": "levels", "source": "assistant", "value": round(rms_level(samples[i:i + hop]), 3)})
                await asyncio.sleep(0.06)
        await asyncio.to_thread(sd.wait)

    async def alarm(self) -> None:
        samples, rate = system.tone(0.35, 988)
        for _ in range(4):
            await self._play(samples, rate, report_levels=False)
            await asyncio.sleep(0.25)

    async def test_mic(self, seconds: float = 3.0) -> dict[str, Any]:
        """Measure real input levels for the admin microphone test."""
        if self.muted:
            raise RuntimeError("Microphone is muted")
        if self._stream is None:
            self._open_stream()
        self._busy = True
        try:
            self._drain()
            levels = []
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                chunk = await asyncio.wait_for(self._queue.get(), timeout=2.0)
                levels.append(rms_level(chunk))
                await self.emit({"type": "levels", "source": "mic", "value": round(levels[-1], 3)})
            return {"peak": round(max(levels), 3), "average": round(sum(levels) / len(levels), 3)}
        finally:
            self._busy = False

    async def test_speaker(self) -> dict[str, Any]:
        await self._play(*system.tone(), report_levels=False)
        return {"ok": True}
