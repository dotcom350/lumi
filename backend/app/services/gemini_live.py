"""Live voice conversation with Gemini Live: speech in, speech out, streamed both ways.

The display streams its microphone (16 kHz mono 16-bit PCM, binary frames) to
``/ws/assistant/live``; this module relays it to Gemini's ``BidiGenerateContent`` socket
and streams the spoken reply back (24 kHz PCM, binary frames) as it is generated. Gemini
detects when you stop talking, can be interrupted while it speaks (barge-in) and calls the
same tools as the classic assistant, which run here on the server. The API key never
leaves the server.

Messages to the display (JSON text frames, besides the audio):
``ready`` · ``heard`` (your words, as recognised) · ``said`` (the reply's words) ·
``interrupted`` (stop playing now) · ``turn_complete`` · ``action`` (a tool ran) · ``error``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from typing import Any

import websockets
from fastapi import WebSocket, WebSocketDisconnect

from . import gemini
from .assistant import is_closing

log = logging.getLogger("lumi.live")

LIVE_URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
LIVE_MODEL = "gemini-4-live"  # measured fastest: first spoken audio ~0.7 s, including a tool call
IN_RATE = 16000
OUT_RATE = 24000
MAX_SESSION_S = 15 * 60
LIVE_NOTE = (
    " This is a live spoken conversation: you hear the user directly and answer out loud. "
    "Reply in the language of the user's last words (Spanish to Spanish, English to English, any other the same), never "
    "in a different one because of earlier turns or the system language. "
    "Talk naturally, like a person on a call: short, warm and to the point "
    "(except when a skill answers: then follow its skill_prompt and reading_rules, even if that means a long answer). "
    "Before a tool call that takes a moment, you may say a couple of words (e.g. \"Un momento\"). "
    "If the user interrupts you, stop and listen. "
    "You are a device in a home: people near you talk to each other, read aloud, take calls or have the TV on. Only "
    "answer what is meant for you: a request or question to you, a reply to what you just asked, or anything that "
    "says your name. If what you hear is not for you, say NOTHING at all and call end_conversation silently. "
    "The user may pause in the middle of a sentence to think: if what you heard sounds unfinished, "
    "wait or say a short \"¿Sí?\" instead of answering half a request. "
    "Think before you answer anything that needs reasoning (plans, comparisons, advice, math); "
    "for those you may start with a brief \"Déjame pensar…\" and then give a considered answer."
)


END_TOOL = {
    "name": "end_conversation",
    "description": ("Stop listening and close the conversation. Call it when the user is done: they say goodbye, "
                    "thanks and nothing else, \"that's all\", \"eso es todo\", \"ya está\", \"nada más\", \"para\", \"entendido\", "
                    "\"ok, gracias\", or ask you to stop listening; also, silently, when what you hear isn't meant for you (people "
                    "talking to each other, someone reading aloud, the TV). When the user is done, answer out loud first, warmly and briefly, in their language, to what they said: "
                    "\"gracias\" -> \"¡De nada, señor! Aquí estoy si me necesita.\"; \"está bien\" / \"perfecto\" -> "
                    "\"¡Perfecto! Cualquier cosa me avisa.\" Only the not-meant-for-you case closes in silence."),
    "parameters": {"type": "object", "properties": {}},
}


def live_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"functionDeclarations": [
        *({"name": t["function"]["name"], "description": t["function"].get("description", ""),
           "parameters": t["function"].get("parameters") or {"type": "object", "properties": {}}}
          for t in tools if t.get("function")),
        END_TOOL,
    ]}]


def setup_message(model: str, system: str, tools: list[dict[str, Any]], voice: str, end_silence_ms: int) -> dict[str, Any]:
    # No thinkingConfig: with any thinking level, Gemini Live stops calling tools (it answers
    # "there was a system error" instead; measured on gemini-4-live). It still reasons a little.
    return {"setup": {
        "model": f"models/{model}",
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice or gemini.DEFAULT_VOICE}}},
        },
        "systemInstruction": {"parts": [{"text": system}]},
        "tools": live_tools(tools),
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "realtimeInputConfig": {"automaticActivityDetection": {
            "endOfSpeechSensitivity": "END_SENSITIVITY_LOW",  # don't take a thinking pause for the end
            "silenceDurationMs": int(end_silence_ms),
        }},
    }}


class LiveBridge:
    """One conversation: the display's socket <-> a Gemini Live session."""

    def __init__(self, ws: WebSocket, device_id: str, assistant: Any, hub: Any, store: Any) -> None:
        self.ws = ws
        self.device_id = device_id
        self.assistant = assistant
        self.hub = hub
        self.store = store
        self.language = "es"
        self.heard = ""
        self.said = ""
        self.turn_started = 0.0
        self.first_audio = False
        self.asked = False  # the last reply ended with a question
        self.closing_sent = False
        self.wake_name = ""
        self.tasks: set[asyncio.Task[Any]] = set()

    async def run(self) -> None:
        from .assistant import _guess_language

        self._guess = _guess_language
        settings = await self.store.get()
        key = await self.store.get_secret(gemini.GEMINI_SECRET)
        if not key:
            await self._send({"type": "error", "message": "Gemini API key not configured"})
            return
        v = settings.voice
        self.language = settings.general.language if settings.general.language in ("es", "en") else "es"
        voice = (v.gemini_voice_es if self.language == "es" else v.gemini_voice_en) or gemini.DEFAULT_VOICE
        from . import localtime

        await localtime.zone(settings, self.assistant.weather)  # the house's date and time in the prompt
        system = self.assistant._system_prompt(settings, self.language) + LIVE_NOTE
        self.wake_name = v.wake_name.strip()
        if v.wake_name.strip():
            system += f" People call you “{v.wake_name.strip()}”: that is your name, and they may start with it."
        model = v.live_model or LIVE_MODEL
        try:
            gws = await self._open(key, model, setup_message(model, system, await self.assistant.tools(), voice, v.end_silence_ms))
            async with gws:
                log.info("live session on %s (%s, voice %s)", self.device_id, model, voice)
                await self._send({"type": "ready", "model": model, "rate": OUT_RATE})
                await self.hub.set_assistant_state(self.device_id, "listening")
                up = asyncio.create_task(self._uplink(gws))
                down = asyncio.create_task(self._downlink(gws))
                done, pending = await asyncio.wait({up, down}, timeout=MAX_SESSION_S, return_when=asyncio.FIRST_COMPLETED)
                for t in pending | self.tasks:
                    t.cancel()
                for t in done:
                    if t.exception() and not isinstance(t.exception(), (WebSocketDisconnect, websockets.ConnectionClosed)):
                        raise t.exception()  # type: ignore[misc]
        except (OSError, asyncio.TimeoutError, websockets.WebSocketException, RuntimeError) as exc:
            log.warning("live session on %s failed: %s", self.device_id, exc)
            await self._send({"type": "error", "message": str(exc)[:300]})
        finally:
            self._remember()
            await self.hub.set_assistant_state(self.device_id, "idle")

    async def _open(self, raw_key: str, model: str, setup: dict[str, Any]) -> Any:
        """A ready Gemini Live session, with the first of the keys that can open one."""
        last: Exception = RuntimeError("Gemini API key not configured")
        for key in gemini.key_order(raw_key):
            gws = None
            try:
                gws = await websockets.connect(LIVE_URL, additional_headers={"x-goog-api-key": key}, max_size=None,
                                               open_timeout=10, ping_interval=20)
                await gws.send(json.dumps(setup))
                first = json.loads(await asyncio.wait_for(gws.recv(), 10))
                if "setupComplete" not in first:
                    raise RuntimeError(f"Gemini Live refused the session: {str(first)[:200]}")
                gemini.mark_good(key)
                return gws
            except (OSError, asyncio.TimeoutError, websockets.WebSocketException, RuntimeError, ValueError) as exc:
                last = exc
                gemini.mark_bad(key, 429)
                log.warning("live session with key %s (%s) failed: %s", gemini.mask(key), model, exc)
                if gws is not None:
                    await gws.close()
        raise last

    async def _uplink(self, gws: Any) -> None:
        """Display microphone -> Gemini."""
        while True:
            msg = await self.ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return
            if msg.get("bytes"):
                data = base64.b64encode(msg["bytes"]).decode()
                await gws.send(json.dumps({"realtimeInput": {"audio": {"data": data, "mimeType": f"audio/pcm;rate={IN_RATE}"}}}))
            elif msg.get("text"):
                try:
                    ctl = json.loads(msg["text"])
                except ValueError:
                    continue
                if ctl.get("type") == "end":
                    return
                if ctl.get("type") == "text" and ctl.get("text"):
                    await gws.send(json.dumps({"realtimeInput": {"text": str(ctl["text"])[:2000]}}))

    async def _downlink(self, gws: Any) -> None:
        """Gemini -> display: audio, transcripts, interruptions; tool calls run here."""
        async for raw in gws:
            m = json.loads(raw)
            sc = m.get("serverContent") or {}
            if (t := (sc.get("inputTranscription") or {}).get("text")):
                if not self.heard:
                    self.turn_started = time.perf_counter()
                    self.first_audio = False
                    self.said = ""
                self.heard += t
                await self._send({"type": "heard", "text": self.heard.strip()})
            for part in (sc.get("modelTurn") or {}).get("parts") or []:
                blob = part.get("inlineData")
                if blob and blob.get("data"):
                    if not self.first_audio:
                        self.first_audio = True
                        if self.heard:
                            log.info("live heard on %s: %r", self.device_id, self.heard.strip())
                        await self.hub.set_assistant_state(self.device_id, "speaking", transcript=self.heard.strip())
                    await self.ws.send_bytes(base64.b64decode(blob["data"]))
            if (t := (sc.get("outputTranscription") or {}).get("text")):
                self.said += t
                await self._send({"type": "said", "text": self.said.strip()})
            if sc.get("interrupted"):
                await self._send({"type": "interrupted"})
            if sc.get("turnComplete"):
                final = sc.get("interactionStatus") != "IN_PROGRESS"
                # "Gracias", "para", "eso es todo"…: close once the goodbye has played, even when
                # Gemini didn't call end_conversation itself.
                if final and self.heard and not self.closing_sent and is_closing(self.heard, self.wake_name, self.asked):
                    log.info("live session on %s: %r closes the conversation", self.device_id, self.heard.strip())
                    self.closing_sent = True
                    await self._send({"type": "end_conversation"})
                if final and self.said:
                    self.asked = self.said.rstrip().endswith("?")
                if self.said:
                    log.info("live replied on %s: %r", self.device_id, self.said.strip())
                    self._remember()
                    await self.hub.set_assistant_state(self.device_id, "listening", transcript=self.heard.strip(), reply=self.said.strip())
                # IN_PROGRESS: a filler ("Déjame revisar…") before a tool call; the answer follows.
                await self._send({"type": "turn_complete", "final": final})
                if self.said:
                    self.heard = ""
            if (call := m.get("toolCall")):
                task = asyncio.create_task(self._tools(gws, call.get("functionCalls") or []))
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
            if m.get("goAway"):
                log.info("live session on %s: Gemini asked to end it (%s)", self.device_id, m["goAway"])

    async def _tools(self, gws: Any, calls: list[dict[str, Any]]) -> None:
        lang = self._guess(self.heard, self.language) if self.heard else self.language
        replies = []
        for call in calls:
            name, args = call.get("name", ""), call.get("args") or {}
            if name == END_TOOL["name"]:
                self.closing_sent = True
                log.info("live session on %s: the user is done", self.device_id)
                await self._send({"type": "end_conversation"})
                replies.append({"id": call.get("id"), "name": name, "response": {"ok": True}})
                continue
            output = await self.assistant.run_tool(self.device_id, name, args, lang)
            log.info("live tool on %s: %s(%s) -> ok=%s", self.device_id, name, json.dumps(args, ensure_ascii=False)[:120], output.get("ok"))
            await self._send({"type": "action", "tool": name, "args": args, "ok": output.get("ok")})
            replies.append({"id": call.get("id"), "name": name, "response": output})
        await gws.send(json.dumps({"toolResponse": {"functionResponses": replies}}))

    def _remember(self) -> None:
        """Keep the exchange in the assistant's short history, for a later classic turn."""
        heard, said = self.heard.strip(), self.said.strip()
        if heard and said:
            hist = self.assistant._history.setdefault(self.device_id, [])
            hist[:] = [*hist, {"role": "user", "content": heard}, {"role": "assistant", "content": said}][-6:]
            self.heard = self.said = ""

    async def _send(self, msg: dict[str, Any]) -> None:
        try:
            await self.ws.send_text(json.dumps(msg, ensure_ascii=False))
        except Exception:  # noqa: BLE001 - the display went away
            pass
