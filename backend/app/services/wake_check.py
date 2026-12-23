"""Wake by name: is a short clip someone calling the assistant by its name?

The display spots short bursts of speech locally and sends them here; the local voice engine
(Whisper "tiny", ~0.5 s on a 4-core CPU, nothing leaves the house) transcribes them with the
name as a hint, and the name must be among the first words. The same check confirms the
built-in wake words (Alexa, Hey Jarvis…) so a keyboard, a click or the TV doesn't wake it.
"""

from __future__ import annotations

import difflib
import re
import unicodedata

import httpx

WAKE_MODEL = "tiny"
LEAD_WORDS = ("oye", "hey", "hola", "ey", "ok", "okay", "eh", "hi", "hello", "oiga")
BUILTIN_NAMES = {"alexa": "Alexa", "hey_jarvis": "Hey Jarvis", "hey_mycroft": "Hey Mycroft"}


def _norm(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", text)


def _close(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) <= 3:  # short names: one letter off at most
        return len(a) == len(b) and sum(x != y for x, y in zip(a, b)) <= 1
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.75


def match(name: str, transcript: str) -> tuple[bool, str]:
    """(called by name?, what was said after the name). The name may follow "oye"/"hey"."""
    target = [w for w in _norm(name) if w not in LEAD_WORDS] or _norm(name)
    words = _norm(transcript)
    if not target or not words:
        return False, ""
    joined = "".join(target)
    for start in range(min(3, len(words))):
        if any(w not in LEAD_WORDS for w in words[:start]):
            break
        for size in (len(target), 1, 2):  # "Lumi", or a name split/merged by the recogniser
            chunk = words[start:start + size]
            if chunk and _close("".join(chunk), joined):
                rest_words = transcript.split()[start + size:]
                return True, " ".join(rest_words).strip(" ,.;:!?¡¿")
    return False, ""


async def transcribe(voice_url: str, wav: bytes, name: str, language: str) -> str:
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(f"{voice_url}/stt", files={"file": ("wake.wav", wav, "audio/wav")},
                                 data={"model": WAKE_MODEL, "language": language, "prompt": f"{name}."})
    resp.raise_for_status()
    return str(resp.json().get("text") or "")
