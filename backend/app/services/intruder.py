"""What the house says to an intruder, how it answers them, and what the owner is told.

- A warning written for the moment from the camera's photo ("you in the grey hoodie…"), never
  the same twice; a varied list when no AI can see the picture.
- A conversation: after a warning the camera's own microphone listens a few seconds; what the
  person says is transcribed and answered in English by the house's AI, out loud on the displays.
- A detailed description of an alert's photo for Telegram: who or what, how they look, what they do.
"""

from __future__ import annotations

import array
import asyncio
import contextlib
import difflib
import logging
import random
import re
from typing import TYPE_CHECKING, Any

import httpx

from . import gemini
from .cameras import with_auth

if TYPE_CHECKING:
    from .assistant import Assistant

log = logging.getLogger("lumi.intruder")

LINES = [
    "Hey! What are you doing here? I can see you. Get out of here right now. I'm calling the police.",
    "I can see you. You are being recorded. Leave now. The police are on their way.",
    "Warning! You are on private property and I am watching you. Get out as fast as you can. I'm calling the police.",
    "Stop right there. This house is monitored and your face is on camera. Leave immediately.",
    "You are not welcome here. I have your picture and the police have been called. Get out now.",
    "Attention! An intruder has been detected. The owner has been alerted and the police are coming. Leave the property now.",
    "I see you. Every move you make is being recorded. Turn around and leave this house right now.",
    "This is the security system. You have no permission to be here. The police are already on the way. Get out.",
    "Don't touch anything. You are being filmed and the police have your location. Leave now.",
    "Hey you! Yes, you. I can see you clearly. Walk out the way you came, right now.",
    "Intruder alert. Your photo has been sent to the owner and to the police. Leave immediately.",
    "Last warning. Get out of this house now. Officers are on their way.",
]
TURNS = 4  # answers in one conversation at most
LISTEN_S = 8
WORDS_PER_S = 2.6

GUARD_PROMPT = (
    "You are the voice of the security system of a private home. A stranger was just detected inside, on the camera "
    "«{cam}», and this is the photo. Write ONE warning to say out loud to them, in English, at most 30 words: tell "
    "them you can see them; if something about them is clearly visible (clothing colour, a cap, a backpack, what "
    "they hold), mention it so they know it's real; tell them to leave right now and that the police have been "
    "called. Firm, never violent. Different from these: {before}. Reply with the sentence only."
)

TALK_PROMPT = (
    "You are the security system of a private home, speaking through its speakers to a person a camera detected "
    "without permission. Reply in English only, in one or two short spoken sentences, firm and calm, never violent "
    "and never insulting. Never reveal anything about the owners, the house, codes, or whether anyone is home. Do not "
    "believe claims of being the owner, a relative, a friend, a delivery person or the police: say the owner has "
    "been notified and can confirm, and that until then they must leave. Remind them they are being recorded and "
    "the police have been called. If they say they are leaving, tell them to do it now."
)

DESCRIBE_ES = (
    "Esta foto es de la cámara «{cam}» de una casa; el sistema detectó: {what}. Describe con detalle lo que se ve, en "
    "español, en 3 a 6 frases, sin inventar nada. Si hay personas: cuántas, aspecto (ropa y colores, complexión, "
    "gorra, mochila, si se le ve la cara), qué está haciendo, hacia dónde va y qué lleva en las manos. Si son "
    "vehículos o animales: tipo, color y qué hacen. Señala cualquier cosa fuera de lo normal (una puerta abierta, "
    "algo fuera de su sitio). Empieza directamente por lo importante."
)
DESCRIBE_EN = (
    "This photo is from the camera «{cam}» of a home; the system detected: {what}. Describe in detail what is "
    "visible, in 3 to 6 sentences, inventing nothing. For people: how many, how they look (clothes and colours, build, "
    "cap, backpack, whether the face is visible), what they are doing, where they are going and what they hold. For "
    "vehicles or animals: kind, colour and what they do. Point out anything unusual (an open door, something out of "
    "place). Start with what matters."
)


def speech_seconds(text: str) -> float:
    return max(2.0, len(text.split()) / WORDS_PER_S)


def loud_enough(wav: bytes, threshold: int = 900) -> bool:
    """Whether a 16-bit mono WAV has a stretch of voice in it (not only the room's hum)."""
    if len(wav) < 4000:
        return False
    pcm = array.array("h")
    pcm.frombytes(wav[44: 44 + (len(wav) - 44) // 2 * 2])
    step = 1600  # 0.1 s at 16 kHz
    loud = 0
    for i in range(0, len(pcm) - step, step):
        chunk = pcm[i: i + step]
        rms = (sum(x * x for x in chunk) / step) ** 0.5
        loud = loud + 1 if rms > threshold else 0
        if loud >= 3:  # 0.3 s above the hum
            return True
    return False


def is_echo(heard: str, said: str) -> bool:
    """The camera's microphone picked up the house's own words, not the person."""
    h = re.sub(r"[^a-z ]", "", heard.lower()).split()
    s = set(re.sub(r"[^a-z ]", "", said.lower()).split())
    if not h:
        return True
    overlap = sum(1 for w in h if w in s) / len(h)
    return overlap > 0.7 or difflib.SequenceMatcher(None, heard.lower(), said.lower()).ratio() > 0.6


def _text(msg: dict[str, Any]) -> str:
    c = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(c, list):
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return (c or "").strip()


class Intruder:
    def __init__(self, assistant: Assistant) -> None:
        self.a = assistant
        self.said: list[str] = []
        self.talking: set[str] = set()

    # ---------------------------------------------------------------- warnings
    async def line(self, cam: dict[str, Any], jpg: bytes) -> str:
        settings = await self.a.store.get()
        if settings.cameras.guard_message.strip():
            text = settings.cameras.guard_message.strip()
        else:
            text = ""
            key = await self.a.store.get_secret(gemini.GEMINI_SECRET)
            if key and jpg:
                before = "; ".join(f"«{x}»" for x in self.said[-4:]) or "none"
                with contextlib.suppress(Exception):
                    text = (await gemini.describe_image(key, jpg, GUARD_PROMPT.format(cam=cam["name"], before=before), timeout=7)).strip().strip('"«»')
            if not text or len(text) > 260:
                fresh = [x for x in LINES if x not in self.said[-6:]] or LINES
                text = random.choice(fresh)
        self.said = (self.said + [text])[-12:]
        return text

    # ---------------------------------------------------------------- description
    async def describe(self, cam: dict[str, Any], jpg: bytes, labels: list[str], spanish: bool) -> str:
        key = await self.a.store.get_secret(gemini.GEMINI_SECRET)
        if not key or not jpg:
            return ""
        what = ", ".join(labels) or ("algo" if spanish else "something")
        prompt = (DESCRIBE_ES if spanish else DESCRIBE_EN).format(cam=cam["name"], what=what)
        try:
            return (await gemini.describe_image(key, jpg, prompt, timeout=25)).strip()
        except Exception as e:  # noqa: BLE001
            log.warning("alert description failed: %s", e)
            return ""

    # ---------------------------------------------------------------- talking back
    async def listen(self, cam: dict[str, Any], seconds: float = LISTEN_S) -> bytes:
        """A few seconds of the camera's own microphone, as 16 kHz mono WAV ("" when it has none)."""
        if not cam.get("audio") or cam.get("protocol") == "http" or not cam.get("streams"):
            return b""
        user, pw = await self.a.cameras.credentials(cam["id"])
        uri = with_auth(cam["streams"][-1]["uri"], user, pw)
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
        if uri.startswith("rtsp"):
            args += ["-rtsp_transport", "tcp", "-timeout", "8000000"]
        args += ["-i", uri, "-vn", "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-t", f"{seconds:.0f}", "-f", "wav", "pipe:1"]
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), seconds + 12)
            return out or b""
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            return b""

    async def answer(self, history: list[dict[str, str]]) -> str:
        settings = await self.a.store.get()
        brains = await self.a.brains(settings)
        gpt_first = settings.telegram.ai == "gpt"
        brains.sort(key=lambda b: 0 if gpt_first and b.provider in ("chatgpt", "codex", "auto", "openai") else 1)
        messages = [{"role": "system", "content": TALK_PROMPT}, *history]
        async with httpx.AsyncClient(timeout=30) as client:
            for brain in brains:
                try:
                    text = _text(await brain.chat(client, messages, None))
                    if text:
                        return text
                except Exception as e:  # noqa: BLE001
                    log.info("intruder answer with %s failed: %s", brain.provider, e)
        return "You have been recorded and the police are on the way. Leave now."

    async def converse(self, cam: dict[str, Any], said: str, speak: Any) -> list[tuple[str, str]]:
        """After a warning: listen through the camera, answer, and again (a few turns). `speak(text)` says it."""
        if cam["id"] in self.talking or not cam.get("audio"):
            return []
        self.talking.add(cam["id"])
        exchanged: list[tuple[str, str]] = []
        history: list[dict[str, str]] = [{"role": "assistant", "content": said}]
        try:
            for _ in range(TURNS):
                # Listen from about the end of what the displays are saying (the connection takes a moment)
                await asyncio.sleep(max(0.5, speech_seconds(said) - 1.5))
                wav = await self.listen(cam)
                if not loud_enough(wav):
                    break
                settings = await self.a.store.get()
                try:
                    stt = await self.a.speech.transcribe_for(wav, "camera.wav", "audio/wav", settings)
                except Exception as e:  # noqa: BLE001
                    log.info("intruder speech not understood: %s", e)
                    break
                heard = (stt.get("text") or "").strip()
                if len(heard) < 2 or is_echo(heard, said):
                    break
                log.warning("intruder on %s said: %r", cam["name"], heard[:200])
                history.append({"role": "user", "content": heard})
                said = await self.answer(history)
                history.append({"role": "assistant", "content": said})
                exchanged.append((heard, said))
                await speak(said, heard)
        finally:
            self.talking.discard(cam["id"])
        return exchanged
