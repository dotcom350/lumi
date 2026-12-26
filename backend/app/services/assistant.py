"""Voice assistant pipeline: transcript -> language model (Ollama, or Meta Muse when
selected) with structured tool calling -> real system actions -> spoken reply.

The LLM never "pretends" to act: every action goes through a tool whose handler
calls the media service, timers, hub, etc. Tool results (including errors) are fed
back so the model can phrase an accurate answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

import httpx

from ..config import Config
from . import chatgpt, codex, gemini, localtime, meta_ai, nvidia, openai_compat, openrouter
from .calendar import CalendarService
from .hub import Hub
from .camera_alerts import CameraAlerts
from .cameras import CameraError, Cameras
from .detector import Detector, label_es
from .led_lights import LedLights, LightsError
from .markets import MarketError, MarketService
from .media import MediaError, MediaService
from .settings_store import SettingsStore
from .speech import SpeechService
from .timers import TimerService
from .weather import WeatherService

log = logging.getLogger("lumi.assistant")

_SOUL_PATH = Path(__file__).resolve().parent.parent / "SOUL.md"


def _default_soul() -> str:
    """The bundled SOUL.md persona, used when the admin hasn't set a custom one."""
    try:
        return _SOUL_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return "You are a warm, calm and helpful voice assistant on a smart display at home."


MAX_TOOL_ROUNDS = 4
ROOM_PARAM = {"type": "string", "description": "Room or device name if the user names one, e.g. 'living room'. Omit otherwise."}

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "play_music",
            "description": "Play music. Use for songs, artists, albums, genres or moods (e.g. 'relaxing music').",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to play, e.g. 'Queen', 'Thriller', 'relaxing jazz'"},
                    "kind": {"type": "string", "enum": ["track", "artist", "album", "playlist", "any"]},
                    "provider": {"type": "string", "enum": ["spotify", "youtube", "local", "default"]},
                    "variety": {"type": "boolean", "description": "true when the request is a mood, genre or 'something' (relaxing music, jazz, something to dance to): each time a different pick, avoiding what played recently. false for a specific song, artist, album or station."},
                    "room": ROOM_PARAM,
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play_playlist",
            "description": "Play one of the user's own Spotify playlists. Omit name for their liked/favorite songs.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "shuffle": {"type": "boolean"}, "room": ROOM_PARAM},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play_youtube",
            "description": "Search YouTube and play the best matching video on the display.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}, "full_screen": {"type": "boolean", "description": "true when they ask for it full screen (\"en pantalla completa\", \"en grande\")."}, "variety": {"type": "boolean", "description": "true when the request is a mood, genre or 'something' (relaxing music, jazz, something to dance to): each time a different pick, avoiding what played recently. false for a specific song, artist, album or station."}, "room": ROOM_PARAM},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play_radio",
            "description": "Play an internet radio station by name or genre.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}, "variety": {"type": "boolean", "description": "true when the request is a mood, genre or 'something' (relaxing music, jazz, something to dance to): each time a different pick, avoiding what played recently. false for a specific song, artist, album or station."}, "room": ROOM_PARAM},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media_control",
            "description": "Control current playback.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["play", "pause", "next", "previous", "stop", "shuffle_on", "shuffle_off", "repeat_off", "repeat_all", "repeat_one"]},
                    "room": ROOM_PARAM,
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_volume",
            "description": "Set the volume to an absolute percent, or change it relatively ('turn it up' = +10).",
            "parameters": {
                "type": "object",
                "properties": {
                    "level": {"type": "integer", "description": "Absolute volume 0-100"},
                    "change": {"type": "integer", "description": "Relative change, e.g. 10 or -10"},
                    "room": ROOM_PARAM,
                },
            },
        },
    },
    {
        "type": "function",
        "function": {"name": "now_playing", "description": "What is currently playing.", "parameters": {"type": "object", "properties": {}}},
    },
    {
        "type": "function",
        "function": {"name": "get_weather", "description": (
            "Weather at home (or in another place with 'location'): temperature, feels-like, condition, humidity, wind "
            "speed, direction and gusts, rain chance and amount, UV index, cloud cover, pressure, visibility, dew point, "
            "sunrise and sunset, the next hours and the forecast for the coming days (up to 10). Use it for ANY question "
            "about the weather or one of those details (\"¿a qué velocidad va el viento?\", \"¿va a llover?\", \"¿hay "
            "mucho sol?\"), and answer exactly what was asked from it. For tomorrow, the weekend or a weekday, set 'days' "
            "to cover it and answer about that day."),
                     "parameters": {"type": "object", "properties": {
                         "days": {"type": "integer", "description": "How many days of forecast to include, counting today (1-10). Default 1."},
                         "location": {"type": "string", "description": "A city or place other than home, only when the user names one."}}}},
    },
    {
        "type": "function",
        "function": {"name": "get_time", "description": "Current local date and time.", "parameters": {"type": "object", "properties": {}}},
    },
    {
        "type": "function",
        "function": {
            "name": "get_market",
            "description": (
                "Live prices with a chart on screen (Market View): crypto (Bitcoin, Ethereum, Solana…, from CoinGecko), the Cuban "
                "exchange rates of every currency elTOQUE follows (USD, EUR, MLC, CAD, MXN, ZELLE, CLA, GBP, CHF, JPY, CNY…, the "
                "informal street rate in CUP plus the official bank table) and official rates between two currencies (ECB). ALWAYS "
                "use it for any price, rate, exchange or market question (\"¿cómo está Bitcoin?\", \"¿a cuánto está el dólar?\", "
                "\"¿cuánto valía ayer?\", \"¿y el 10 de diciembre?\", \"¿cómo ha cambiado esta semana?\", \"compárame el dólar con el euro\", \"analiza la "
                "tendencia\"), and call it again for each follow-up so the screen follows the conversation: keep the same asset "
                "and change only what was asked (range, compare, focus). A currency on its own (\"el dólar\", \"el euro\", \"el "
                "MLC\") means its rate in Cuban pesos (CUP)."),
            "parameters": {"type": "object", "properties": {
                "asset": {"type": "string", "description": "What to price: BTC, ETH, bitcoin, USD, EUR, MLC, \"USD/EUR\"…"},
                "quote": {"type": "string", "description": "Currency to price it in, only if the user says one (e.g. EUR for Bitcoin in euros, or USD/EUR between currencies)."},
                "compare": {"type": "string", "description": "A second asset drawn on the same chart (\"compárame el dólar con el euro\" -> asset USD, compare EUR)."},
                "range": {"type": "string", "enum": ["1h", "24h", "7d", "1m", "1y"], "description": "Time span of the chart: today/now 24h, this week 7d, this month 1m, this year 1y."},
                "date": {"type": "string", "description": "A past day asked about (\"¿cuánto valía el 15 de diciembre?\", \"hace una semana\", \"el lunes pasado\"), as YYYY-MM-DD worked out from today's date. Up to a year back."},
                "focus": {"type": "string", "enum": ["yesterday", "trend"], "description": "yesterday: point at yesterday's value; trend: mark the highs, lows and big moves while you explain them."},
            }, "required": ["asset"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_timer",
            "description": "Start a countdown timer.",
            "parameters": {
                "type": "object",
                "properties": {"seconds": {"type": "integer"}, "label": {"type": "string"}},
                "required": ["seconds"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_timer",
            "description": "Cancel timers and/or alarms. Cancels all of them on this device when no label (and no kind) is given.",
            "parameters": {"type": "object", "properties": {"kind": {"type": "string", "enum": ["timer", "alarm", "any"], "description": "Only timers or only alarms; default any"}, "label": {"type": "string"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_alarm",
            "description": "Set an alarm that rings on the display at a time of day (local time), e.g. 'despiértame a las 7', 'alarma a las 6:30 de la tarde', 'alarma el viernes a las 8'. For 'in 10 minutes' use set_timer instead.",
            "parameters": {
                "type": "object",
                "properties": {
                    "time": {"type": "string", "description": "24-hour local time HH:MM, e.g. '07:00' or '18:30'"},
                    "date": {"type": "string", "description": "YYYY-MM-DD, only for a day other than the next occurrence of that time (up to a week ahead)"},
                    "label": {"type": "string", "description": "What it's for, e.g. 'gimnasio'"},
                },
                "required": ["time"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_timers",
            "description": "The running timers and the alarms that are set, with the time left or the time they ring.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "video_fullscreen",
            "description": "Show the video that is playing full screen (full=true: \"ponlo en pantalla completa\", \"más grande\") or back in its card (false: \"quita la pantalla completa\", \"hazlo pequeño\").",
            "parameters": {"type": "object", "properties": {"full": {"type": "boolean"}}, "required": ["full"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_timers",
            "description": "Show the timers and alarms full screen with big numbers (full_screen=true), or close that view "
                           "(false). After setting a timer or alarm, ask whether to leave it full screen and call this if they say yes.",
            "parameters": {"type": "object", "properties": {"full_screen": {"type": "boolean"}}, "required": ["full_screen"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_alarm",
            "description": "Silence an alarm or timer that is ringing right now ('para la alarma', 'apágala', 'ya').",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_screen",
            "description": "Navigate the display.",
            "parameters": {
                "type": "object",
                "properties": {"screen": {"type": "string", "enum": ["home", "weather", "music", "search", "timers"]}},
                "required": ["screen"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "night_mode",
            "description": "Turn night mode on ('activa el modo noche', 'a dormir', 'buenas noches, Lumi') or off "
                           "('desactiva el modo noche', 'despierta'). On: dark dim screen and the microphone sleeps "
                           "(no wake word) until the scheduled night end; off: normal until the next scheduled night start.",
            "parameters": {"type": "object", "properties": {"on": {"type": "boolean"}}, "required": ["on"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lights",
            "description": "Everything about the house lights (an LED strip). Examples: 'enciende las luces' (on), 'apaga la luz' "
                           "(off), 'pon las luces en azul' / 'luz cálida' (set color), 'baja la luz' (set brightness_step -20), "
                           "'luz al 30' (set brightness 30), 'pon un efecto arcoíris' (set effect fade_colors_slow), 'más rápido' "
                           "(set speed), 'que bailen con la música' (set music), 'apágalas poco a poco' (off with transition), "
                           "'modo relax' / 'escena cena' (scene), 'guarda esta luz como Lectura' (save_scene), 'borra la escena X' "
                           "(delete_scene), 'alterna rojo y azul cada segundo' (sequence), 'para la secuencia' (stop_sequence), "
                           "'apaga las luces en 30 minutos' (timer), 'enciende las luces en 5 minutos' (timer, power true), "
                           "'en 10 minutos pon la escena Noche' (timer, scene), 'quita el temporizador' (cancel_timer), "
                           "'enciende las luces cada mañana a las 7' (schedule, time 07:00, power true, no days = every day), "
                           "'de lunes a viernes a las 6:30 luz blanca' (schedule, days 1-5, color), 'apágalas cada noche a "
                           "las 23:00' (schedule, power false), 'borra el horario X' (delete_schedule), 'cómo están "
                           "las luces' / 'qué efectos hay' / 'qué escenas tengo' (status, which lists everything). Send only "
                           "what changes. Colors: a name (rojo, azul, verde, amarillo, naranja, morado, rosa, cian, blanco, "
                           "cálido, frío…), #rrggbb or 'random'. Effects: show_<color>, blink_<color>, flash_<color> (red, "
                           "green, blue, yellow, teal, purple, white), fade_colors_slow, fade_colors_quick, switch_rgb, "
                           "switch_all_preset_colors, flash_all_preset_colors, fade_red_green, fade_red_blue, fade_green_blue, "
                           "strobe_rgb, strobe_all_colors. Music modes: classic, soft, dynamic, disco. For timer and schedule "
                           "the color / brightness / effect / scene / power fields say what to do then (a timer with nothing "
                           "turns them off).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["on", "off", "toggle", "set", "scene", "save_scene", "delete_scene",
                                                          "sequence", "stop_sequence", "timer", "cancel_timer", "schedule",
                                                          "delete_schedule", "status"]},
                    "color": {"type": "string"},
                    "brightness": {"type": "integer", "description": "0-100"},
                    "brightness_step": {"type": "integer", "description": "-100..100: brighter (+) or dimmer (-)"},
                    "effect": {"type": "string"},
                    "speed": {"type": "integer", "description": "effect speed 1-100"},
                    "music": {"type": "string", "enum": ["classic", "soft", "dynamic", "disco"],
                              "description": "lights follow the music (the strip's microphone)"},
                    "transition": {"type": "number", "description": "fade seconds"},
                    "power": {"type": "boolean", "description": "for timer / schedule: on or off then"},
                    "scene": {"type": "string", "description": "scene to apply (scene, timer, schedule)"},
                    "name": {"type": "string", "description": "name of the scene or schedule to save or delete"},
                    "steps": {
                        "type": "array",
                        "description": "sequence steps, in order",
                        "items": {
                            "type": "object",
                            "properties": {
                                "color": {"type": "string"},
                                "brightness": {"type": "integer"},
                                "effect": {"type": "string"},
                                "transition": {"type": "number"},
                                "seconds": {"type": "number", "description": "wait after this step"},
                            },
                        },
                    },
                    "repeat": {"type": "integer", "description": "sequence repetitions; 0 = forever"},
                    "minutes": {"type": "integer", "description": "timer minutes (1-1440)"},
                    "time": {"type": "string", "description": "schedule time HH:MM"},
                    "days": {"type": "array", "items": {"type": "integer"}, "description": "schedule days, 1 = Monday … 7 = Sunday; omit for every day"},
                    "enabled": {"type": "boolean", "description": "schedule on (default) or paused"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cameras",
            "description": "The house's IP cameras. Examples: 'muéstrame la cámara' / 'enséñame la cámara de la sala' / 'quiero "
                           "ver la entrada' (show, camera = its name or room; all of them when none is named and there are "
                           "several), 'muéstrame todas las cámaras' (show, no camera), 'quita la cámara' / 'cierra la cámara' "
                           "(close), 'gira la cámara a la izquierda' / 'mueve la cámara arriba' / 'acerca la imagen' (move: "
                           "left, right, up, down, zoom_in, zoom_out; only cameras that can move), 'qué cámaras hay' (list), "
                           "'qué ves en la cámara' / 'hay alguien en la entrada?' / 'qué hay en la sala' / 'está el carro afuera?' "
                           "(look: takes a photo, detects what's in it and describes it; put the question in 'question'). "
                           "'activa el modo anti intrusos' / 'vigila la casa' (guard_on: a person on any camera hears every "
                           "display tell them, in English, to leave and that the police are called), 'desactiva el modo anti "
                           "intrusos' (guard_off). 'salí de casa' / 'me voy' / 'no hay nadie en casa' (away_on: records when "
                           "something happens), 'ya llegué' / 'estoy en casa' (away_off; also turns anti-intruder mode off), 'graba "
                           "las cámaras' / 'activa la grabación' (record_on), 'deja de grabar' (record_off), 'qué grabaciones hay' / "
                           "'pasó algo hoy?' (recordings: what was recorded lately). Answer from what look returns, briefly.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["show", "close", "move", "list", "look", "guard_on", "guard_off", "away_on", "away_off",
                                                          "record_on", "record_off", "recordings"]},
                    "question": {"type": "string", "description": "for look: what was asked about the picture"},
                    "camera": {"type": "string", "description": "the camera's name or room, as said"},
                    "direction": {"type": "string", "enum": ["left", "right", "up", "down", "zoom_in", "zoom_out"]},
                    "seconds": {"type": "number", "description": "how long to turn (0.2-3, default 0.6)"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "close_panel",
            "description": "Close what is shown full screen over the display: the market chart, a reading, the timers "
                           "screen or a full-screen video ('cierra la gráfica', 'quita eso', 'cierra eso', 'ya está'). "
                           "Playback continues.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "display_sleep",
            "description": "Turn the display off (sleep) or wake it. Playback continues.",
            "parameters": {"type": "object", "properties": {"sleep": {"type": "boolean"}}, "required": ["sleep"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_favorite",
            "description": "Add the song, video or station playing right now to the user's favorites (e.g. 'save this', 'add this to favorites', 'me gusta'). Set remove=true to take the current item out of favorites instead.",
            "parameters": {"type": "object", "properties": {"remove": {"type": "boolean"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clear_history",
            "description": "Remove items from the recently-played history (this also stops them seeding recommendations). scope 'current' forgets just the item playing now ('remove this from history'); scope 'all' clears the whole history ('clear my history').",
            "parameters": {
                "type": "object",
                "properties": {"scope": {"type": "string", "enum": ["current", "all"]}},
                "required": ["scope"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_playlist",
            "description": "Create one of the user's own playlists, saved on this display. If 'query' is given, search the provider and fill the playlist with the best matches (e.g. 'make a playlist of 5 relaxing songs on YouTube' -> name a playlist, query='relaxing music', provider='youtube', count=5). Set play=true to start playing it right away.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Name for the playlist"},
                    "query": {"type": "string", "description": "What to search for, to fill it"},
                    "provider": {"type": "string", "enum": ["youtube", "spotify", "local", "radio", "default"]},
                    "count": {"type": "integer", "description": "How many items to add, 1-25"},
                    "play": {"type": "boolean"},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_to_playlist",
            "description": "Add to one of the user's own playlists (created if it doesn't exist yet). With no 'query', adds the item playing right now ('add this to my playlist X'). With 'query', searches and adds the best match.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "query": {"type": "string"},
                    "provider": {"type": "string", "enum": ["youtube", "spotify", "local", "radio", "default"]},
                    "count": {"type": "integer"},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play_my_playlist",
            "description": "Play one of the user's own playlists (made on this display) by name. For the user's Spotify playlists use play_playlist instead.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "shuffle": {"type": "boolean"}, "room": ROOM_PARAM},
                "required": ["name"],
            },
        },
    },
]


@dataclass
class Brain:
    """The language model the assistant talks to."""

    provider: str  # "ollama" | "meta" | "omniroute" | "nvidia" | "openrouter" | "gemini" | "chatgpt"
    model: str
    url: str = ""
    key: str = ""
    reasoning: str = "low"
    store: Any = field(default=None, repr=False)
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return BRAIN_LABELS.get(self.provider, "Ollama")

    async def chat(self, client: httpx.AsyncClient, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> dict[str, Any]:
        """One round; returns the assistant message (role, content, tool_calls)."""
        if self.provider == "meta":
            return await meta_ai.chat(self.key, self.model, messages, tools, self.reasoning)
        if self.provider in codex.PROVIDERS:
            return await codex.respond(self.store, self.provider, self.model, messages, tools, self.reasoning)
        if self.provider == "chatgpt":
            return await chatgpt.respond(self.key, self.model, messages, tools, reasoning=self.reasoning, timeout=CLOUD_TIMEOUT_S)
        if self.provider == "gemini":
            return await gemini.chat(self.key, self.model, messages, tools, self.reasoning, timeout=CLOUD_TIMEOUT_S)
        if self.provider in OPENAI_GATEWAYS:
            return await openai_compat.chat(self.url, self.key, self.model, messages, tools, timeout=CLOUD_TIMEOUT_S)
        body: dict[str, Any] = {"model": self.model, "messages": messages, "stream": False, "keep_alive": "30m",
                                "options": {"temperature": 0.3}}
        if tools:
            body["tools"] = tools
        resp = await client.post(f"{self.url}/api/chat", json=body)
        resp.raise_for_status()
        return resp.json().get("message", {})

    def tool_result(self, call: dict[str, Any], name: str, output: dict[str, Any]) -> dict[str, Any]:
        content = json.dumps(output, ensure_ascii=False)
        if self.provider != "ollama":  # OpenAI shape: results are matched by call id
            return {"role": "tool", "tool_call_id": call.get("id", ""), "content": content}
        return {"role": "tool", "tool_name": name, "content": content}


BRAIN_LABELS = {"meta": "Meta Muse", "omniroute": "OmniRoute", "nvidia": "NVIDIA", "openrouter": "OpenRouter", "gemini": "Gemini",
                "chatgpt": "ChatGPT", "auto": "OpenAI auto", "codex": "ChatGPT Codex", "openai": "OpenAI"}
OPENAI_GATEWAYS = ("omniroute", "nvidia", "openrouter")
# Tried in this order when the chosen one fails; OpenRouter serves NVIDIA's model when NVIDIA refuses the key.
CLOUD_BRAINS = ("chatgpt", "nvidia", "openrouter", "gemini", "omniroute", "meta")
CLOUD_TIMEOUT_S = 25  # a voice reply that takes longer is better answered by the next brain
BRAIN_ERRORS = (httpx.HTTPError, meta_ai.MetaError, openai_compat.GatewayError, chatgpt.ChatGPTError, gemini.GeminiError)


class Assistant:
    def __init__(self, cfg: Config, store: SettingsStore, hub: Hub, media: MediaService, speech: SpeechService,
                 weather: WeatherService, timers: TimerService, calendar: CalendarService,
                 history: Any = None, favorites: Any = None, playlists: Any = None, skills: Any = None) -> None:
        self.cfg = cfg
        self.store = store
        self.hub = hub
        self.media = media
        self.speech = speech
        self.weather = weather
        self.timers = timers
        self.calendar = calendar
        self.history = history
        self.favorites = favorites
        self.playlists = playlists
        self.skills = skills
        self.markets = MarketService()
        self.lights = LedLights(store)
        self.cameras = Cameras(store)
        self.detector = Detector()
        self.camera_alerts = CameraAlerts(self)
        from .recorder import Recorder

        self.recorder = Recorder(self, self.cfg.data_dir / "recordings")
        from .telegram import TelegramBot

        self.telegram = TelegramBot(self)
        self._stream_failures: dict[tuple[str, str], float] = {}
        self._via: dict[str, str] = {}
        self._history: dict[str, list[dict[str, Any]]] = {}
        self.gateway_models = openai_compat.ModelCache()
        self._handlers: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
            "play_music": self._t_play_music,
            "play_playlist": self._t_play_playlist,
            "play_youtube": self._t_play_youtube,
            "play_radio": self._t_play_radio,
            "media_control": self._t_media_control,
            "set_volume": self._t_set_volume,
            "now_playing": self._t_now_playing,
            "get_weather": self._t_weather,
            "get_market": self._t_market,
            "get_time": self._t_time,
            "run_skill": self._t_run_skill,
            "set_alarm": self._t_set_alarm,
            "list_timers": self._t_list_timers,
            "stop_alarm": self._t_stop_alarm,
            "show_timers": self._t_show_timers,
            "video_fullscreen": self._t_video_fullscreen,
            "set_timer": self._t_set_timer,
            "cancel_timer": self._t_cancel_timer,
            "show_screen": self._t_show_screen,
            "display_sleep": self._t_display_sleep,
            "night_mode": self._t_night_mode,
            "close_panel": self._t_close_panel,
            "lights": self._t_lights,
            "cameras": self._t_cameras,
            "save_favorite": self._t_save_favorite,
            "clear_history": self._t_clear_history,
            "create_playlist": self._t_create_playlist,
            "add_to_playlist": self._t_add_to_playlist,
            "play_my_playlist": self._t_play_my_playlist,
        }

    # ------------------------------------------------------------------ pipeline
    async def handle_audio(self, device_id: str, audio: bytes, filename: str, content_type: str,
                           follow_up: bool = False) -> dict[str, Any]:
        settings = await self.store.get()
        await self.hub.set_assistant_state(device_id, "processing")
        try:
            stt = await self.speech.transcribe_for(audio, filename, content_type, settings)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, chatgpt.ChatGPTError):
                await self.hub.set_assistant_state(device_id, "error", message=str(exc))
                return {"ok": False, "error": str(exc)}
            log.exception("STT failed")
            await self.hub.set_assistant_state(device_id, "error", message="Speech recognition is unavailable")
            return {"ok": False, "error": f"stt: {exc}"}
        text = (stt.get("text") or "").strip()
        if stt.get("language") in ("en", "es"):
            language = stt["language"]
        else:
            language = _guess_language(text, settings.general.language)
        log.info("heard on %s (%s, %s ms%s): %r", device_id, stt.get("provider"), stt.get("latency_ms"),
                 ", follow-up" if follow_up else "", text[:160])
        if not text or _is_noise(text):
            await self.hub.set_assistant_state(device_id, "idle")
            return {"ok": True, "transcript": "", "reply": None}
        return await self.handle_text(device_id, text, language=language, speak=True, follow_up=follow_up)

    async def handle_text(self, device_id: str, text: str, language: str | None = None, speak: bool = True,
                          follow_up: bool = False, prefer: str | None = None, via: str | None = None) -> dict[str, Any]:
        """`prefer`: a brain to try first (Telegram uses GPT when ChatGPT is linked), then the usual ones.
        `via`: where the request comes from ("telegram": away from the displays)."""
        settings = await self.store.get()
        if via:
            self._via[device_id] = via
        else:
            self._via.pop(device_id, None)
        language = language or _guess_language(text, settings.general.language)
        last = next((m["content"] for m in reversed(self._history.get(device_id, [])) if m["role"] == "assistant"), "")
        closing = is_closing(text, settings.voice.wake_name, str(last).rstrip().endswith("?"))
        await self.hub.set_assistant_state(device_id, "processing", transcript=text)
        actions: list[dict[str, Any]] = []
        brains = await self.brains(settings)
        if prefer and prefer != brains[0].provider:
            first = await self._cloud_brain(prefer, settings.voice)
            if first:
                brains = [first, *(b for b in brains if b.provider != first.provider)]
        for i, brain in enumerate(brains):
            try:
                reply = await self._converse(device_id, text, language, actions, brain, follow_up)
                break
            except BRAIN_ERRORS as exc:
                if brain.provider in codex.PROVIDERS and isinstance(exc, chatgpt.ChatGPTError):
                    await self.hub.set_assistant_state(device_id, "error", message=str(exc), transcript=text)
                    return await self._finish(device_id, text, str(exc), language, speak, actions, error=True)
                log.warning("%s (%s) failed: %s", brain.label, brain.model, exc)
                if actions or i == len(brains) - 1:  # never repeat actions already taken
                    reply = _t(language, "I can't reach my language model right now.", "No puedo conectar con mi modelo de lenguaje ahora mismo.")
                    await self.hub.set_assistant_state(device_id, "error", message=f"{brains[0].label} is unreachable", transcript=text)
                    return await self._finish(device_id, text, reply, language, speak, actions, error=True)
        if reply is None:  # heard without the wake word and not meant for us (TV, video, people talking)
            log.info("ignored on %s: not addressed to the assistant", device_id)
            await self.hub.set_assistant_state(device_id, "idle")
            return {"ok": True, "transcript": text, "reply": None, "ignored": True}
        # A quick confirmation is in the user's language whatever the title in it (e.g. "Playing La Bamba").
        quick = bool(actions) and reply == _quick_reply(actions[-1:], language, settings.voice.user_title)
        result = await self._finish(device_id, text, reply, language, speak, actions, voice_language=language if quick else None)
        if closing:  # "gracias", "para", "eso es todo": the display stops listening after this reply
            result["end"] = True
            result["expects_reply"] = False
        return result

    async def _finish(self, device_id: str, text: str, reply: str, language: str, speak: bool,
                      actions: list[dict[str, Any]], error: bool = False, voice_language: str | None = None) -> dict[str, Any]:
        settings = await self.store.get()
        result: dict[str, Any] = {"ok": not error, "transcript": text, "reply": reply, "language": language, "actions": actions,
                                  # A question keeps the conversation open: the display listens again without the wake word.
                                  "expects_reply": not error and (reply or "").rstrip().endswith("?")}
        log.info("replied on %s: %r (tools: %s)", device_id, (reply or "")[:160], ", ".join(a.get("tool", "?") for a in actions) or "none")
        if speak and reply:
            try:
                # The voice of the language the reply is actually in.
                clip = await self.speech.synthesize(reply, voice_language or _guess_language(reply, language), settings)
                result["audio_url"] = f"/api/assistant/clips/{clip.id}"
                result["tts_provider"] = clip.provider
            except Exception as exc:  # noqa: BLE001
                log.warning("TTS failed: %s", exc)
        await self.hub.set_assistant_state(
            device_id,
            "speaking" if result.get("audio_url") else ("error" if error else "responded"),
            transcript=text,
            reply=reply,
            audio_url=result.get("audio_url"),
        )
        return result

    async def brain(self, settings: Any | None = None) -> Brain:
        """The selected cloud brain when it is set up, otherwise Ollama."""
        settings = settings or await self.store.get()
        v = settings.voice
        if v.llm_provider != "ollama":
            brain = await self._cloud_brain(v.llm_provider, v)
            if brain:
                return brain
            for name in CLOUD_BRAINS:  # e.g. the ChatGPT session ended: another cloud brain before Ollama
                if name != v.llm_provider and (brain := await self._cloud_brain(name, v)):
                    log.info("%s selected but it isn't available; using %s", BRAIN_LABELS.get(v.llm_provider), brain.label)
                    return brain
            log.info("%s selected but it isn't set up (API key / URL / model); using Ollama", BRAIN_LABELS.get(v.llm_provider))
        headers = {}
        api_key = await self.store.get_secret("ollama_api_key") or self.cfg.ollama_api_key
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return Brain("ollama", v.ollama_model or self.cfg.ollama_model, url=(v.ollama_url or self.cfg.ollama_url).rstrip("/"), headers=headers)

    async def brains(self, settings: Any | None = None) -> list[Brain]:
        """The selected brain, then the other cloud brains that are set up (fallbacks)."""
        settings = settings or await self.store.get()
        first = await self.brain(settings)
        found = [first]
        if first.provider != "ollama" and first.provider not in codex.PROVIDERS:
            for name in CLOUD_BRAINS:
                if name != first.provider and (brain := await self._cloud_brain(name, settings.voice)):
                    found.append(brain)
        return found

    async def _cloud_brain(self, name: str, v: Any) -> Brain | None:
        if name in codex.PROVIDERS:
            return Brain(name, v.openai_model or "gpt-5", store=self.store, reasoning=v.chatgpt_reasoning)
        if name == "chatgpt":
            try:
                token = await chatgpt.access_token(self.store)
                if not token:
                    return None
                model = chatgpt.pick_model(await chatgpt.list_models(token), v.chatgpt_model)
            except BRAIN_ERRORS as exc:
                log.warning("ChatGPT unavailable: %s", exc)
                return None
            return Brain("chatgpt", model, key=token, reasoning=v.chatgpt_reasoning) if model else None
        if name == "nvidia":
            key = await self.store.get_secret(nvidia.NVIDIA_SECRET)
            model = v.nvidia_model or nvidia.DEFAULT_MODEL
            return Brain("nvidia", model, url=nvidia.NVIDIA_URL, key=key) if key and model else None
        if name == "openrouter":
            key = await self.store.get_secret(openrouter.OPENROUTER_SECRET)
            if not key:
                return None
            wanted = v.nvidia_model or nvidia.DEFAULT_MODEL
            try:
                model = openrouter.same_model(wanted, await openrouter.chat_models())
            except (httpx.HTTPError, openrouter.OpenRouterError) as exc:
                log.warning("OpenRouter model list unavailable: %s", exc)
                model = openrouter.DEFAULT_CHAT_MODEL
            return Brain("openrouter", model, url=openrouter.API, key=key)
        if name == "gemini":
            key = await self.store.get_secret(gemini.GEMINI_SECRET)
            return Brain("gemini", v.gemini_model or gemini.CHAT_MODEL, key=key, reasoning=v.gemini_reasoning) if key else None
        if name == "omniroute":
            url = v.omniroute_url.strip().rstrip("/")
            if not url:
                return None
            key = await self.store.get_secret(openai_compat.OMNI_SECRET)
            model = v.omniroute_model
            if not model:
                try:
                    model = openai_compat.best_model(await self.gateway_models.models(url, key)) or ""
                except BRAIN_ERRORS as exc:
                    log.warning("OmniRoute model list unavailable: %s", exc)
            return Brain("omniroute", model, url=url, key=key or "") if model else None
        if name == "meta":
            key = await self.store.get_secret(meta_ai.META_SECRET)
            return Brain("meta", v.meta_model or meta_ai.META_MODELS[0], key=key, reasoning=v.meta_reasoning) if key else None
        return None

    async def probe(self, language: str = "en") -> dict[str, Any]:
        """Ask the configured model for a one-line greeting (admin "test" button)."""
        settings = await self.store.get()
        brain = await self.brain(settings)
        prompt = _t(language, "Say hello in one short sentence.", "Saluda en una frase corta.")
        messages = [{"role": "system", "content": self._system_prompt(settings, language)}, {"role": "user", "content": prompt}]
        started = time.perf_counter()
        async with httpx.AsyncClient(timeout=90, headers=brain.headers) as client:
            msg = await brain.chat(client, messages, None)
        return {"provider": brain.provider, "model": brain.model, "reply": _strip_markup(msg.get("content") or ""),
                "latency_ms": round((time.perf_counter() - started) * 1000)}

    async def _converse(self, device_id: str, text: str, language: str, actions: list[dict[str, Any]], brain: Brain,
                        follow_up: bool = False) -> str | None:
        """The reply, or None when a follow-up turn wasn't addressed to the assistant."""
        settings = await self.store.get()
        await localtime.zone(settings, self.weather)  # so "today" in the prompt is the house's
        history = self._history.setdefault(device_id, [])[-6:]
        system = self._system_prompt(settings, language) + await self._displays_note(device_id)
        if follow_up:
            system += (
                " The display kept listening after your last reply, so the latest message was heard without the wake word "
                "and may not be meant for you: a TV, video or song playing, or people talking among themselves. "
                f"If it is not plausibly said to you (an answer to you, a request, or a remark to you), reply with exactly {IGNORE} and nothing else."
            )
        messages = [{"role": "system", "content": system}, *history, {"role": "user", "content": text}]
        reply = ""
        tools = await self.tools()
        async with httpx.AsyncClient(timeout=90, headers=brain.headers) as client:
            for _ in range(MAX_TOOL_ROUNDS):
                msg = await brain.chat(client, messages, tools)
                calls = msg.get("tool_calls") or []
                messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
                if not calls:
                    reply = (msg.get("content") or "").strip()
                    break
                for call in calls:
                    fn = call.get("function", {})
                    name = fn.get("name", "")
                    args = fn.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {}
                    output = await self.run_tool(device_id, name, args, language)
                    actions.append({"tool": name, "args": args, "result": output})
                    messages.append(brain.tool_result(call, name, output))
                # A plain action that worked is confirmed right away, without another model round.
                quick = _quick_reply(actions[-len(calls):], language, settings.voice.user_title)
                if quick:
                    reply = quick
                    break
            else:
                reply = reply or _t(language, "Done.", "Hecho.")
        reply = _strip_markup(reply)
        if follow_up and _IGNORED.match(reply):
            if not actions:
                return None  # kept out of the history too
            reply = _t(language, "Done.", "Hecho.")
        self._history[device_id] = [*history, {"role": "user", "content": text}, {"role": "assistant", "content": reply}][-6:]
        return reply

    def _system_prompt(self, settings: Any, language: str) -> str:
        name = settings.general.assistant_name
        lang = "Spanish" if language == "es" else "English"
        brevity = "one short sentence" if settings.voice.response_style == "brief" else "two or three sentences"
        title = settings.voice.user_title.strip()
        # The editable "soul" (persona) comes first; the operational backbone below is
        # always appended, so a custom persona can shape tone but not break tool calling.
        soul = (settings.voice.system_prompt or "").strip() or _default_soul()
        return (
            f"Your name is {name}.\n{soul}\n\n"
            f"You are {name}, a voice assistant on a smart display at home, in a spoken back-and-forth conversation. "
            "Always answer in the language the user just spoke to you, whatever it is (Spanish, English, French, Portuguese…), "
            f"and switch whenever they switch; use {lang} only when you can't tell. "
            "Skill texts are the exception: read those in their own language, as the skill says. Answer "
            f"in {brevity}, plain spoken text with no markdown, lists or emoji. "
            + (f"Address the user as “{title}” (in English use the equivalent, e.g. “sir”). " if title else "")
            + "Use the tools for any action (music, video, volume, timers, screens, weather, time, prices and exchange rates, "
            "saving what's playing to favorites, clearing or forgetting the recently-played history, "
            "and making, filling and playing the user's own playlists). "
            "If a request is missing what you need to act (e.g. “open YouTube” or “play something” without saying what), "
            "ask one short question instead of guessing; the user answers right away without the wake word, "
            "and earlier turns of the conversation give you the context. "
            "Never claim you did something unless a tool returned ok=true; if a tool returns an error, explain it briefly. "
            f"Today is {_today(settings)}. "
            f"The default music provider is {settings.media.default_music_provider}. "
            "Convert spoken durations to seconds for timers. "
            "For any price, exchange rate (Cuba's included) or crypto question use get_market, never a skill, and call it "
            "again on every follow-up about it so the chart on screen follows what you say. "
            "After setting a timer or an alarm, confirm it and always end by asking whether to leave it full screen "
            "(e.g. “¿Lo dejo en pantalla completa?”); if they say yes, call show_timers with full_screen=true."
        )

    async def run_tool(self, device_id: str, name: str, args: dict[str, Any], language: str) -> dict[str, Any]:
        handler = self._handlers.get(name)
        if not handler:
            return {"ok": False, "error": f"unknown tool {name}"}
        try:
            return {"ok": True, **(await handler(device_id, language=language, **_clean_args(args)))}
        except (MediaError, MarketError) as exc:
            return {"ok": False, "error": str(exc)}
        except TypeError as exc:
            return {"ok": False, "error": f"bad arguments: {exc}"}
        except Exception as exc:  # noqa: BLE001
            log.exception("tool %s failed", name)
            return {"ok": False, "error": str(exc)}

    async def _target(self, device_id: str, room: str | None) -> str:
        return await self.hub.resolve_target(room, device_id)

    async def _displays_note(self, device_id: str) -> str:
        """The displays of the house, which are on and what each one plays: so a request can go to the right one."""
        try:
            devices = await self.hub.list_devices()
        except Exception:  # noqa: BLE001
            return ""
        if not devices:
            return ""
        parts = []
        for d in devices:
            bits = [f"«{d.name}»" + (f" (room {d.room})" if d.room and d.room != d.name else "")]
            if d.id == device_id:
                bits.append("the one this request comes through" if self._via.get(device_id) != "telegram" else "the default one")
            bits.append("connected" if d.online else "offline")
            np = self.media.now_playing(d.id)
            if np and np.get("title"):
                who = f" by {np['artist']}" if np.get("artist") else ""
                bits.append(f"{np.get('status') or 'playing'}: «{np['title']}»{who} ({np.get('provider')})")
            else:
                bits.append("nothing playing")
            parts.append(", ".join(bits))
        via = ""
        if self._via.get(device_id) == "telegram":
            via = (" The user is writing from Telegram, away from the displays: say which display you acted on, and to act on "
                   "another display pass its name as room.")
        return (" Displays in the house: " + "; ".join(parts) + ". To act on a specific display, pass its name or room as "
                "room. Music commands without a room (pause, stop, next, volume) go to the display that is playing." + via)

    async def _playback_target(self, device_id: str, room: str | None) -> str:
        """Where a music command goes: the display named, else this one if it plays something, else the one that does."""
        if room:
            return await self._target(device_id, room)
        if self.media.now_playing(device_id):
            return device_id
        try:
            devices = await self.hub.list_devices()
        except Exception:  # noqa: BLE001
            return device_id
        playing = [d.id for d in devices if d.online and (np := self.media.now_playing(d.id))]
        best = [i for i in playing if (self.media.now_playing(i) or {}).get("status") == "playing"]
        return (best or playing or [device_id])[0]

    # ------------------------------------------------------------------ tools
    async def _t_play_music(self, device_id: str, query: str, kind: str | None = None, provider: str | None = None,
                            room: str | None = None, variety: bool | None = None, language: str = "en") -> dict[str, Any]:
        settings = await self.store.get()
        prov = provider if provider in ("spotify", "youtube", "local") else settings.media.default_music_provider
        target = await self._target(device_id, room)
        k = None if kind in (None, "any") else kind
        if prov == "youtube":
            k = "music"
        result = await self.media.play(target, prov, query=query, kind=k, variety=bool(variety))
        return {"playing": result, "device": target}

    async def _t_play_playlist(self, device_id: str, name: str | None = None, shuffle: bool | None = None,
                               room: str | None = None, language: str = "en") -> dict[str, Any]:
        target = await self._target(device_id, room)
        kind = "playlist" if name else "liked"
        result = await self.media.play(target, "spotify", query=name, kind=kind, shuffle=shuffle)
        return {"playing": result}

    async def _t_play_youtube(self, device_id: str, query: str, room: str | None = None, variety: bool | None = None,
                              full_screen: bool | None = None, language: str = "en") -> dict[str, Any]:
        target = await self._target(device_id, room)
        playing = await self.media.play(target, "youtube", query=query, variety=bool(variety))
        if full_screen:  # after the load (which opens it in its card), on the same socket: it arrives in order
            await self.hub.to_displays(target, {"type": "video_full", "full": True})
        return {"playing": playing, **({"full_screen": True} if full_screen else {})}

    async def _t_video_fullscreen(self, device_id: str, full: bool, language: str = "en") -> dict[str, Any]:
        if not await self.hub.to_displays(device_id, {"type": "video_full", "full": bool(full)}):
            raise MediaError("No display is connected")
        return {"full_screen": bool(full)}

    async def _t_play_radio(self, device_id: str, query: str, room: str | None = None, variety: bool | None = None,
                            language: str = "en") -> dict[str, Any]:
        target = await self._target(device_id, room)
        return {"playing": await self.media.play(target, "radio", query=query, variety=bool(variety))}

    async def _t_media_control(self, device_id: str, action: str, room: str | None = None, language: str = "en") -> dict[str, Any]:
        target = await self._playback_target(device_id, room)
        mapping = {
            "shuffle_on": ("shuffle", True), "shuffle_off": ("shuffle", False),
            "repeat_off": ("repeat", "off"), "repeat_all": ("repeat", "context"), "repeat_one": ("repeat", "track"),
        }
        act, value = mapping.get(action, (action, None))
        return await self.media.control(target, act, value)

    async def _t_set_volume(self, device_id: str, level: int | None = None, change: int | None = None,
                            room: str | None = None, language: str = "en") -> dict[str, Any]:
        target = await self._playback_target(device_id, room)
        if level is None and change is None:
            change = 10
        new = level if level is not None else self.media.current_volume(target) + int(change or 0)
        new = max(0, min(100, int(new)))
        await self.media.control(target, "volume", new)
        return {"volume": new}

    async def _t_now_playing(self, device_id: str, language: str = "en") -> dict[str, Any]:
        target = await self._playback_target(device_id, None)
        names = {d.id: d.name for d in await self.hub.list_devices()}
        return {"now_playing": self.media.now_playing(target), "display": names.get(target, target)}

    async def _t_weather(self, device_id: str, days: int | None = None, location: str | None = None,
                         language: str = "en") -> dict[str, Any]:
        from .weather import compass

        s = (await self.store.get()).general
        lang = "es" if language == "es" else "en"
        place = s.weather_location_name
        lat, lon = s.weather_latitude, s.weather_longitude
        elsewhere = bool(location and location.strip())
        if elsewhere:
            found = await self.weather.geocode(location.strip(), lang)
            if not found:
                return {"ok": False, "error": f"No place called {location} was found"}
            hit = found[0]
            lat, lon = hit["latitude"], hit["longitude"]
            place = ", ".join(x for x in (hit["name"], hit.get("admin"), hit.get("country")) if x)
        if lat is None or lon is None:
            return {"ok": False, "error": "No weather location configured in settings"}
        w = await self.weather.current(lat, lon, s.temperature_unit, language)
        if not elsewhere:  # the weather screen shows home; the display goes back once the conversation ends
            await self.hub.to_displays(device_id, {"type": "navigate", "screen": "weather", "by_voice": True})
        u, wu = w["unit"], w.get("wind_unit", "km/h")
        today = w["forecast"][0] if w.get("forecast") else {}
        out: dict[str, Any] = {
            "location": place, "now": f"{w['temperature']}{u} {w['description']}", "unit": u, "feels_like": w.get("apparent"),
            "humidity_percent": w.get("humidity"),
            "wind": None if w.get("wind") is None else {"speed": f"{w['wind']} {wu}", "from": compass(w.get("wind_direction"), lang),
                     "gusts": None if w.get("wind_gusts") is None else f"{w['wind_gusts']} {wu}"},
            "uv_index": w.get("uv_index"), "cloud_cover_percent": w.get("cloud_cover"),
            "pressure_hpa": w.get("pressure_hpa"), "dew_point": w.get("dew_point"),
            "visibility_km": None if w.get("visibility_m") is None else round(w["visibility_m"] / 1000, 1),
            "precipitation_now_mm": w.get("precipitation_mm"),
            "today": {"high": w["today"]["max"], "low": w["today"]["min"], "rain_chance_percent": w["today"].get("precipitation"),
                      "rain_mm": today.get("precipitation_mm"), "max_wind": today.get("wind_max") and f"{today['wind_max']} {wu}",
                      "max_gusts": today.get("gusts_max") and f"{today['gusts_max']} {wu}", "uv_max": today.get("uv_max"),
                      "sunrise": (w["today"].get("sunrise") or "")[11:16], "sunset": (w["today"].get("sunset") or "")[11:16]},
            "next_hours": [{"time": h["time"][11:16], "temp": h["temperature"], "rain_chance_percent": h.get("precipitation"),
                            "wind": h.get("wind") and f"{h['wind']} {wu}"} for h in (w.get("hourly") or [])[:6]],
        }
        n = max(1, min(10, int(days or 1)))
        if n > 1:
            out["forecast"] = [{"date": d["date"], "weekday": dt.date.fromisoformat(d["date"]).strftime("%A"), "high": d["max"],
                                "low": d["min"], "condition": d["condition"], "rain_chance_percent": d.get("precipitation"),
                                "rain_mm": d.get("precipitation_mm"), "max_wind": d.get("wind_max") and f"{d['wind_max']} {wu}",
                                "wind_from": compass(d.get("wind_direction"), lang), "uv_max": d.get("uv_max")}
                               for d in w["forecast"][:n]]
        out = {k: v for k, v in out.items() if v not in (None, [], {})}
        out["note"] = ("Temperatures are in the given unit. Answer only what was asked, from these values; say units in "
                       "words (kilómetros por hora, grados).")
        return out

    async def _t_market(self, device_id: str, asset: str, quote: str | None = None, compare: str | None = None,
                        range: str | None = None, focus: str | None = None, date: str | None = None,  # noqa: A002
                        language: str = "en") -> dict[str, Any]:
        settings = await self.store.get()
        lang = "es" if (language or settings.general.language) == "es" else "en"
        panel = await self.markets.panel(asset, quote, range, compare, focus, lang=lang, date=date)
        await self.hub.to_displays(device_id, {"type": "panel", "panel": panel})
        return self.markets.summary(panel)

    async def stream_failed(self, device_id: str, provider: str, uri: str, title: str | None = None) -> None:
        """A display gave up on a stream (YouTube, radio): say so and put on another result instead."""
        key = (device_id, uri)
        now = time.time()
        if now - self._stream_failures.get(key, 0) < 30:  # reported twice (two displays, a retry)
            return
        self._stream_failures[key] = now
        settings = await self.store.get()
        es = settings.general.language == "es"
        name = (title or "").strip() or (("esa emisora" if es else "that station") if provider == "radio" else ("ese vídeo" if es else "that video"))
        alt = await self.media.alternative(device_id, provider, uri, title)
        new = (alt or {}).get("title") or ""
        if alt:
            text = (f"{name} no funciona. Te pongo {new} en su lugar." if es else f"{name} isn't working. Playing {new} instead.")
        else:
            text = (f"{name} no funciona y no encontré otra opción." if es else f"{name} isn't working and I found nothing else to play.")
        log.info("stream failed on %s (%s %s): %s", device_id, provider, uri, "trying " + new if alt else "no alternative")
        msg: dict[str, Any] = {"type": "say", "text": text, "tone": "error"}
        try:
            clip = await self.speech.synthesize(text, settings.general.language, settings)
            msg["audio_url"] = f"/api/assistant/clips/{clip.id}"
        except Exception as exc:  # noqa: BLE001 - the notice still shows on screen
            log.warning("TTS for the stream notice failed: %s", exc)
        await self.hub.to_displays(device_id, msg)
        if alt:
            await asyncio.sleep(1.5)  # let the notice start before the next stream does
            try:
                await self.media.play_alternative(device_id, provider, alt)
            except MediaError as exc:
                log.info("alternative stream on %s failed to start: %s", device_id, exc)

    async def tools(self) -> list[dict[str, Any]]:
        """The built-in tools, plus `run_skill` when the user has set up skills."""
        if not self.skills:
            return TOOLS
        from .skills import tool

        try:
            extra = tool(await self.skills.list())
        except Exception as exc:  # noqa: BLE001 - a broken skill table must not silence the assistant
            log.warning("skills unavailable: %s", exc)
            extra = None
        return [*TOOLS, extra] if extra else TOOLS

    async def _t_run_skill(self, device_id: str, name: str, input: str | None = None, language: str = "en") -> dict[str, Any]:  # noqa: A002
        if not self.skills:
            return {"ok": False, "error": "Skills are not available"}
        settings = await self.store.get()
        now = await localtime.now(settings, self.weather)
        result = await self.skills.run(name, input or "", language, now=now, clock=settings.general.clock_format)
        if (panel := result.pop("_panel", None)):
            await self.hub.to_displays(device_id, {"type": "panel", "panel": panel})
        log.info("skill %r on %s -> %s", name, device_id, str(result.get("result"))[:200])
        return result

    async def _t_time(self, device_id: str, language: str = "en") -> dict[str, Any]:
        settings = await self.store.get()
        now = await localtime.now(settings, self.weather)
        lang = "es" if language == "es" else "en"
        return {"time": localtime.time_text(now, settings.general.clock_format), "date": localtime.date_text(now, lang),
                "iso": now.isoformat(timespec="minutes"), "timezone": str(now.tzinfo), "clock_format": settings.general.clock_format}

    async def _t_set_alarm(self, device_id: str, time: str, date: str | None = None, label: str = "",  # noqa: A002
                           language: str = "en") -> dict[str, Any]:
        settings = await self.store.get()
        now = await localtime.now(settings, self.weather)
        m = re.match(r"^\s*(\d{1,2})[:.h]?(\d{2})?\s*$", str(time))
        if not m or int(m.group(1)) > 23 or int(m.group(2) or 0) > 59:
            return {"ok": False, "error": f"Not a time of day: {time} (use HH:MM, 24-hour)"}
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        day = now.date()
        if date:
            try:
                day = dt.date.fromisoformat(date)
            except ValueError:
                return {"ok": False, "error": f"Not a date: {date} (use YYYY-MM-DD)"}
        at = now.replace(year=day.year, month=day.month, day=day.day, hour=hour, minute=minute, second=0, microsecond=0)
        if at <= now:
            if date:
                return {"ok": False, "error": "That time has already passed"}
            at += dt.timedelta(days=1)
        alarm = await self.timers.create(device_id, (at - now).total_seconds(), label or "", kind="alarm")
        await self.hub.to_displays(device_id, {"type": "timers", "timers": await self.timers.list(device_id), "added": alarm["id"]})
        lang = "es" if language == "es" else "en"
        return {"alarm_id": alarm["id"], "rings_at": localtime.time_text(at, settings.general.clock_format),
                "day": localtime.date_text(at, lang), "in_hours": round((at - now).total_seconds() / 3600, 1),
                "then_ask": "whether to leave it full screen (call show_timers if yes)"}

    async def _t_list_timers(self, device_id: str, language: str = "en") -> dict[str, Any]:
        settings = await self.store.get()
        tz = await localtime.zone(settings, self.weather)
        lang = "es" if language == "es" else "en"
        out = []
        for t in await self.timers.list(device_id):
            left = max(0, round(t["ends_at"] - time.time()))
            item = {"kind": t.get("kind") or "timer", "label": t["label"]}
            if item["kind"] == "alarm":
                at = dt.datetime.fromtimestamp(t["ends_at"], tz)
                item.update(rings_at=localtime.time_text(at, settings.general.clock_format), day=localtime.date_text(at, lang))
            else:
                item.update(minutes_left=left // 60, seconds_left=left % 60)
            out.append(item)
        return {"items": out} if out else {"items": [], "note": "No timers or alarms are set"}

    async def _t_show_timers(self, device_id: str, full_screen: bool = True, language: str = "en") -> dict[str, Any]:
        sent = await self.hub.to_displays(device_id, {"type": "timer_screen", "full": bool(full_screen)})
        if not sent:
            raise MediaError("No display is connected")
        return {"full_screen": bool(full_screen)}

    async def _t_stop_alarm(self, device_id: str, language: str = "en") -> dict[str, Any]:
        await self.hub.to_displays(device_id, {"type": "alarm_stop"})
        return {"stopped": True}

    async def _t_set_timer(self, device_id: str, seconds: int, label: str = "", language: str = "en") -> dict[str, Any]:
        timer = await self.timers.create(device_id, float(seconds), label or "")
        # "added": the display shows the new timer big for a moment, then keeps it in a corner.
        await self.hub.to_displays(device_id, {"type": "timers", "timers": await self.timers.list(device_id), "added": timer["id"]})
        return {"timer_id": timer["id"], "seconds": seconds, "on_screen": "shown big for a moment, then in a corner",
                "then_ask": "whether to leave it full screen (call show_timers if yes)"}

    async def _t_cancel_timer(self, device_id: str, label: str | None = None, kind: str | None = None,
                              language: str = "en") -> dict[str, Any]:
        timers = await self.timers.list(device_id)
        targets = [t for t in timers if (not label or label.lower() in t["label"].lower())
                   and (kind not in ("timer", "alarm") or (t.get("kind") or "timer") == kind)]
        for t in targets:
            await self.timers.cancel(t["id"])
        await self.hub.to_displays(device_id, {"type": "timers", "timers": await self.timers.list(device_id)})
        return {"cancelled": len(targets)}

    async def _t_show_screen(self, device_id: str, screen: str, language: str = "en") -> dict[str, Any]:
        sent = await self.hub.to_displays(device_id, {"type": "navigate", "screen": screen, "by_voice": True})
        if not sent:
            raise MediaError("No display is connected")
        return {"screen": screen}

    async def _t_night_mode(self, device_id: str, on: bool, language: str = "en") -> dict[str, Any]:
        settings = await self.store.get()
        # The display works out "until" on its own clock (the user's time), not the server's.
        until = settings.appearance.night_end if on else settings.appearance.night_start
        at = dt.datetime.now(dt.timezone.utc).isoformat()
        await self.store.update({"appearance": {"night_override": "on" if on else "off", "night_override_at": at}})
        if on:
            await self.hub.to_displays(device_id, {"type": "navigate", "screen": "home"})
            await self.hub.to_all_displays({"type": "night_rest"})
            await self.night_lights()
        return {
            "night_mode": on,
            "until": until,
            "microphone_sleeps": on and settings.appearance.night_mic_off,
            "note": _t(language, "Say a short good night; the microphone closes right after.",
                       "Despídete con un breve buenas noches; el micrófono se cierra enseguida.") if on else "",
            "end_conversation": on,
        }

    async def night_lights(self) -> None:
        """Night mode turned on: the lights go off too, when that's chosen (never blocks night mode)."""
        settings = await self.store.get()
        if not settings.appearance.night_lights_off or not await self.lights.configured():
            return
        try:
            await self.lights_changed(await self.lights.change({"power": False}))
        except LightsError as exc:
            log.info("night mode: lights not turned off: %s", exc)

    async def cameras_look(self, camera_id: str | None, question: str | None, language: str, name: str | None = None) -> dict[str, Any]:
        """A camera's picture now: the things detected in it, and a short description (Gemini)."""
        cams = self.cameras
        try:
            cam = await cams.get(camera_id) if camera_id else await cams.find(name)
            jpg = await cams.snapshot(cam["id"])
        except CameraError as exc:
            return {"ok": False, "error": str(exc)}
        settings = await self.store.get()
        found: list[dict[str, Any]] = []
        if self.detector.available:
            try:
                found = await self.detector.detect(jpg, settings.cameras.min_score)
            except Exception as exc:  # noqa: BLE001
                log.warning("detection failed: %s", exc)
        counts: dict[str, int] = {}
        for f in found:
            counts[f["label"]] = counts.get(f["label"], 0) + 1
        objects = [{"what": label_es(k) if language == "es" else k, "count": n} for k, n in counts.items()]
        out: dict[str, Any] = {"camera": cam["name"], "objects": objects}
        key = await self.store.get_secret(gemini.GEMINI_SECRET)
        if key:
            es = language == "es"
            prompt = (
                ("Eres Nova, la asistente de la casa. Esta es la imagen actual de la cámara «{cam}». "
                 "Responde en español, en 1 a 3 frases naturales y concretas, sin inventar nada que no se vea. "
                 "Pregunta: {q}") if es else
                ("You are Nova, the home assistant. This is the camera «{cam}» right now. Answer in 1 to 3 plain, concrete "
                 "sentences, without inventing anything not visible. Question: {q}")
            ).format(cam=cam["name"], q=question or ("¿Qué se ve?" if es else "What is there?"))
            try:
                out["description"] = await gemini.describe_image(key, jpg, prompt)
            except Exception as exc:  # noqa: BLE001
                log.warning("camera description failed: %s", exc)
        if not out.get("description"):
            what = ", ".join(f"{o['count']} {o['what']}" for o in objects)
            out["description"] = (("En {cam} se ve: {w}." if what else "En {cam} no detecto nada en particular.") if language == "es"
                                  else ("On {cam}: {w}." if what else "Nothing in particular on {cam}.")).format(cam=cam["name"], w=what)
        out["camera_id"] = cam["id"]
        return out

    async def _t_cameras(self, device_id: str, action: str, camera: str | None = None, direction: str | None = None,
                         seconds: float | None = None, question: str | None = None, language: str = "en") -> dict[str, Any]:
        cams = self.cameras
        try:
            if action == "look":
                out = await self.cameras_look(None, question, language, name=camera)
                if out.get("camera_id"):
                    with contextlib.suppress(Exception):
                        await self.hub.to_displays(device_id, {"type": "panel", "panel": {"kind": "camera", "cameras": [out["camera_id"]], "focus": out["camera_id"]}})
                return out
            if action in ("guard_on", "guard_off"):
                on = action == "guard_on"
                items = [c for c in await cams.items() if c.get("enabled", True)]
                if on and not items:
                    raise CameraError("No cameras are set up (Admin > Cameras)")
                if on and not self.detector.available:
                    raise CameraError("Object detection is not available on the server")
                await self.store.update({"cameras": {"guard": on}})
                if not on:
                    await self.camera_alerts.stop_police_lights()
                return {"anti_intruder_mode": "on" if on else "off", "cameras_watched": [c["name"] for c in items] if on else []}
            if action in ("away_on", "away_off"):
                away = action == "away_on"
                patch: dict[str, Any] = {"recording": {"away": away}}
                if not away:
                    patch["cameras"] = {"guard": False}
                await self.store.update(patch)
                if not away:
                    await self.camera_alerts.stop_police_lights()
                s = await self.store.get()
                return {"away": away, "recording_enabled": s.recording.enabled,
                        "records_when_away": s.recording.enabled and s.recording.when_away,
                        **({} if away else {"anti_intruder_mode": "off"})}
            if action in ("record_on", "record_off"):
                await self.store.update({"recording": {"enabled": action == "record_on"}})
                s = await self.store.get()
                return {"recording_enabled": s.recording.enabled, "recording_now": await self.recorder.why(s) or "no (waits for its rules)",
                        "keeps": "only pieces where something happened" if s.recording.keep == "events" else "everything",
                        "days_kept": s.recording.days}
            if action == "recordings":
                items = self.recorder.list(since=time.time() - 3 * 86400)
                s = await self.store.get()
                tz = await localtime.zone(s, self.weather)
                out_items = []
                for m in items[:12]:
                    when = dt.datetime.fromtimestamp(m["start"], tz) if tz else dt.datetime.fromtimestamp(m["start"]).astimezone()
                    labs = [("movimiento" if x == "motion" else label_es(x)) if language == "es" else x for x in m.get("labels") or []]
                    out_items.append({"camera": m["camera"], "when": when.strftime("%a %d %H:%M"), "what": labs or ["context"]})
                return {"recordings_last_3_days": out_items, "total_saved": len(self.recorder.list())}
            if action == "list":
                items = [c for c in await cams.items() if c.get("enabled", True)]
                return {"cameras": [{"name": c["name"], "room": c.get("room", ""), "can_move": bool(c.get("ptz"))} for c in items]}
            if action == "close":
                await self.hub.to_displays(device_id, {"type": "close_panel"})
                return {"closed": True}
            if action == "show":
                items = [c for c in await cams.items() if c.get("enabled", True)]
                if not items:
                    raise CameraError("No cameras are set up (Admin > Cameras)")
                chosen = [await cams.find(camera)] if camera or len(items) == 1 else items
                panel = {"kind": "camera", "cameras": [c["id"] for c in chosen], "focus": chosen[0]["id"] if len(chosen) == 1 else None}
                if not await self.hub.to_displays(device_id, {"type": "panel", "panel": panel}):
                    raise CameraError("No display is connected")
                return {"showing": [c["name"] for c in chosen]}
            if action == "move":
                if not direction:
                    return {"ok": False, "error": "Say which way: left, right, up, down, closer or farther"}
                cam = await cams.find(camera)
                await cams.move(cam["id"], direction, seconds or 0.6)
                return {"moved": direction, "camera": cam["name"]}
            return {"ok": False, "error": f"Unknown action {action}"}
        except CameraError as exc:
            return {"ok": False, "error": str(exc)}

    async def lights_changed(self, state: dict[str, Any]) -> None:
        """Every screen shows the lights as they are now."""
        await self.hub.to_all_displays({"type": "lights", "state": state})

    async def _t_lights(self, device_id: str, action: str, language: str = "en", name: str | None = None,
                        steps: list[dict[str, Any]] | None = None, repeat: int | None = None, minutes: int | None = None,
                        time: str | None = None, days: list[int] | None = None, enabled: bool | None = None,
                        **fields: Any) -> dict[str, Any]:
        lights = self.lights
        change = {k: v for k, v in fields.items() if v not in (None, "")}
        try:
            if action == "status":
                return {"ok": True, **(await lights.overview(language))}
            if action == "toggle":
                result = await lights.toggle(language)
            elif action == "on":
                change.pop("power", None)
                result = await lights.change({"power": True, **change}, language)
            elif action == "off":
                body: dict[str, Any] = {"power": False}
                if change.get("transition"):
                    body["transition"] = change["transition"]  # "poco a poco"
                result = await lights.change(body, language)
            elif action == "scene":
                result = await lights.change({"scene": change.get("scene") or name}, language)
            elif action == "save_scene":
                if not name:
                    return {"ok": False, "error": "Say the scene's name"}
                change.pop("power", None)
                await lights.save_scene(name, change, language)
                return {"ok": True, "saved_scene": name, "scenes": (await lights.options(language)).get("scenes")}
            elif action == "delete_scene":
                await lights.delete_scene(name or change.get("scene", ""), language)
                return {"ok": True, "deleted_scene": name or change.get("scene")}
            elif action == "sequence":
                await lights.sequence(steps or [], repeat or 0, language)
                return {"ok": True, "sequence": len(steps or []), "repeat": repeat or 0}
            elif action == "stop_sequence":
                await lights.stop_sequence(language)
                result = await lights.state(language)
            elif action == "timer":
                if not minutes:
                    return {"ok": False, "error": "Say in how many minutes"}
                timer = await lights.timer(minutes, change, language)
                return {"ok": True, "timer": timer}
            elif action == "cancel_timer":
                await lights.cancel_timer(language)
                return {"ok": True, "timer": None}
            elif action == "schedule":
                if not time:
                    return {"ok": False, "error": "A schedule needs a time (HH:MM)"}
                if not name:  # "cada mañana a las 7": named after what it does and when
                    what = "on" if change.get("power") else "off" if change.get("power") is False else (change.get("scene") or change.get("color") or "luces")
                    name = f"{what} {time}"
                saved = await lights.save_schedule(name, time, change, days, enabled if enabled is not None else True, language)
                return {"ok": True, "schedule": name, "saved": saved}
            elif action == "delete_schedule":
                await lights.delete_schedule(name or "", language)
                return {"ok": True, "deleted_schedule": name}
            else:  # set
                change.pop("power", None)
                result = await lights.change(change, language)
        except LightsError as exc:
            return {"ok": False, "error": str(exc)}
        except (TypeError, ValueError) as exc:
            return {"ok": False, "error": f"Bad value: {exc}"}
        state = result if isinstance(result, dict) and "power" in result else await lights.state(language)
        await self.lights_changed(state)
        return {"ok": True, "state": state}

    async def _t_close_panel(self, device_id: str, language: str = "en") -> dict[str, Any]:
        await self.hub.to_displays(device_id, {"type": "close_panel"})
        return {"closed": True}

    async def _t_display_sleep(self, device_id: str, sleep: bool, language: str = "en") -> dict[str, Any]:
        await self.hub.to_displays(device_id, {"type": "display", "sleep": sleep})
        try:
            await self.hub.agent_rpc(device_id, "system.display_power", {"on": not sleep}, timeout=4)
        except Exception:  # noqa: BLE001 - backlight control is optional; the UI still dims
            pass
        return {"sleep": sleep}

    async def _current_item(self, device_id: str) -> dict[str, Any] | None:
        """The item playing now (or the last one played), with its uri — for favorite/history actions.
        The latest play-history row is recorded on every play, so it carries the uri that
        `now_playing` (title/artist only) does not."""
        if not self.history:
            return None
        recent = await self.history.recent(None, 1)
        return recent[0] if recent else None

    async def _t_save_favorite(self, device_id: str, remove: bool = False, language: str = "en") -> dict[str, Any]:
        if not self.favorites:
            raise MediaError("Favorites are unavailable")
        item = await self._current_item(device_id)
        if not item or not item.get("uri"):
            raise MediaError(_t(language, "Nothing is playing to save", "No hay nada reproduciéndose para guardar"))
        title = _speakable_title(item.get("title")) or _t(language, "this", "esto")
        if remove:
            await self.favorites.remove(item["provider"], item["uri"])
            return {"removed": title}
        await self.favorites.add(item)
        return {"saved": title}

    async def _t_clear_history(self, device_id: str, scope: str = "all", language: str = "en") -> dict[str, Any]:
        if not self.history:
            raise MediaError("History is unavailable")
        if scope == "current":
            item = await self._current_item(device_id)
            if not item or not item.get("uri"):
                raise MediaError(_t(language, "Nothing is playing to remove", "No hay nada reproduciéndose para quitar"))
            await self.history.delete(item["provider"], item["uri"])
            return {"forgot": _speakable_title(item.get("title")) or _t(language, "this", "esto")}
        await self.history.clear()
        return {"cleared": "all"}

    async def _search_items(self, provider: str | None, query: str, count: int) -> list[dict[str, Any]]:
        """Best matches for `query` on one provider, as playlist-ready items."""
        settings = await self.store.get()
        prov = provider if provider in ("youtube", "spotify", "local", "radio") else settings.media.default_music_provider
        count = max(1, min(int(count or 10), 25))
        if prov == "youtube":
            return await self.media.youtube.search(query, limit=count, music=True)
        if prov == "radio":
            return await self.media.radio.search(query, limit=count)
        if prov == "local":
            return await self.media.local.search(query, limit=count)
        if prov == "spotify":
            if not await self.media.spotify.available():
                raise MediaError("Spotify isn't connected")
            return await self.media.spotify.search(query, "track", count)
        return []

    async def _t_create_playlist(self, device_id: str, name: str, query: str | None = None, provider: str | None = None,
                                 count: int = 10, play: bool = False, language: str = "en") -> dict[str, Any]:
        if not self.playlists:
            raise MediaError("Playlists are unavailable")
        pl = await self.playlists.create(name)
        added = 0
        if query:
            items = await self._search_items(provider, query, count)
            for it in items:
                if await self.playlists.add_item(pl["id"], it):
                    added += 1
        result = {"playlist": pl.get("name"), "id": pl["id"], "added": added}
        if play and added:
            await self.media.play_items(await self._target(device_id, None), await self.playlists.items(pl["id"]))
            result["playing"] = True
        return result

    async def _t_add_to_playlist(self, device_id: str, name: str, query: str | None = None, provider: str | None = None,
                                 count: int = 1, language: str = "en") -> dict[str, Any]:
        if not self.playlists:
            raise MediaError("Playlists are unavailable")
        pl = await self.playlists.find_by_name(name) or await self.playlists.create(name)
        added = 0
        if query:
            for it in await self._search_items(provider, query, count):
                if await self.playlists.add_item(pl["id"], it):
                    added += 1
        else:
            item = await self._current_item(device_id)
            if not item or not item.get("uri"):
                raise MediaError(_t(language, "Nothing is playing to add", "No hay nada reproduciéndose para agregar"))
            if await self.playlists.add_item(pl["id"], item):
                added += 1
        return {"playlist": pl.get("name") or name, "added": added}

    async def _t_play_my_playlist(self, device_id: str, name: str, shuffle: bool = False,
                                  room: str | None = None, language: str = "en") -> dict[str, Any]:
        if not self.playlists:
            raise MediaError("Playlists are unavailable")
        pl = await self.playlists.find_by_name(name)
        if not pl:
            raise MediaError(_t(language, f"You don't have a playlist called {name}", f"No tienes una playlist llamada {name}"))
        items = await self.playlists.items(pl["id"])
        if not items:
            raise MediaError(_t(language, "That playlist is empty", "Esa playlist está vacía"))
        target = await self._target(device_id, room)
        result = await self.media.play_items(target, items, shuffle)
        return {"playlist": pl["name"], "playing": result}


# ---------------------------------------------------------------------- helpers
_NOISE = {"", "you", "thank you.", "thanks for watching!", "gracias.", "subtítulos realizados por la comunidad de amara.org"}


IGNORE = "IGNORE"
_IGNORED = re.compile(r"^\W*ignore\W*$", re.IGNORECASE)


# Saying one of these (and nothing else) ends the conversation: the microphone closes after the
# goodbye. Words that also answer a question ("ok", "vale", "perfecto") only close when the
# assistant didn't just ask something.
_CLOSING_ALWAYS = (
    "gracias", "muchas gracias", "mil gracias", "no gracias", "te lo agradezco", "para", "parale", "detente", "basta",
    "callate", "silencio", "ya", "ya esta", "eso es todo", "es todo", "seria todo", "nada mas", "nada", "adios", "chao", "chau",
    "hasta luego", "hasta manana", "nos vemos", "olvidalo", "dejalo", "no importa", "deja de escuchar", "termina", "terminamos",
    "thanks", "thank you", "thank you very much", "no thanks", "stop", "stop listening", "that's all", "thats all",
    "that is all", "nothing else", "never mind", "nevermind", "bye", "goodbye", "see you", "forget it", "be quiet",
)
_CLOSING_UNLESS_ASKED = (
    "ok", "okay", "okey", "vale", "bueno", "bien", "muy bien", "esta bien", "perfecto", "listo", "entendido", "entiendo",
    "de acuerdo", "genial", "excelente", "chevere", "magnifico", "claro", "si", "dale", "got it", "understood", "great",
    "perfect", "fine", "alright", "all right", "cool", "good", "sounds good",
)
_FILLER = ("senor", "senora", "senorita", "sir", "madam", "por favor", "please", "amigo", "y", "and", "pues", "entonces", "eh", "ah")


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", text)).strip()


def is_closing(text: str, name: str = "", asked: bool = False) -> bool:
    """The user is done talking: thanks, goodbye, "para", "eso es todo"… and nothing else."""
    words = _fold(text)
    if not words:
        return False
    for n in {_fold(name), "lumi", "nova"} - {""}:
        words = re.sub(rf"\b(hey |oye |ok )?{re.escape(n)}\b", " ", words)
    phrases = _CLOSING_ALWAYS + (() if asked else _CLOSING_UNLESS_ASKED)
    allowed = sorted({*_CLOSING_ALWAYS, *_CLOSING_UNLESS_ASKED, *_FILLER}, key=len, reverse=True)
    rest = re.sub(r"\b(" + "|".join(re.escape(p) for p in allowed) + r")\b", " ", words)
    closing = re.search(r"\b(" + "|".join(re.escape(p) for p in sorted(phrases, key=len, reverse=True)) + r")\b", words)
    return bool(closing) and not rest.strip()


def _is_noise(text: str) -> bool:
    """Speech recognition hallucinates stock phrases on silence, and turns music or a TV into text in
    other scripts (Arabic, Chinese…). Lumi is spoken to in English or Spanish: drop those."""
    if text.strip().lower() in _NOISE or len(re.sub(r"\W", "", text)) < 2:
        return True
    letters = [c for c in text if c.isalpha()]
    latin = sum(1 for c in letters if c.isascii() or "LATIN" in unicodedata.name(c, ""))
    return latin < len(letters) / 2


_ES_WORDS = frozenset(
    "el la los las del de que qué en un una unos unas por para con sin pon ponme pónme quiero quisiera está estás es son y "
    "mi tu su al lo como cómo cuál cuál cuánto cuánta cuándo dónde quién hora tiempo clima música canción canciones volumen "
    "pantalla inicio regresa vuelve vuelva apaga enciende prende sube baja reproduce abre busca dime hola gracias favor "
    "otra otro esto eso esta este ahora hoy mañana noche día video vídeo algo nada también pero muy más menos sí "
    "temporizador alarma minutos segundos radio pausa siguiente anterior quita cambia escucha dice solamente solo parte "
    "puedes podrías quiero dame ponle súbele bájale".split()
)
_EN_WORDS = frozenset(
    "the an of to is are was what what's whats how play open turn set please my it this that and for you can could "
    "would time weather volume music song songs show stop pause next go back home screen i i'm want some up down "
    "from with without on off timer minutes seconds radio video videos something nothing now today tomorrow tonight "
    "who where when which thanks thank hello hi hey".split()
)


def _today(settings: Any) -> str:
    """Weekday and date where the display is (for "tomorrow", "this weekend"…)."""
    tz = localtime.cached_zone(settings)
    now = dt.datetime.now(tz) if tz else dt.datetime.now().astimezone()
    return now.strftime("%A, %Y-%m-%d, %H:%M") + (f" ({tz})" if tz else "")


def _guess_language(text: str, default: str) -> str:
    """English or Spanish, from the words used (cloud speech recognition doesn't say)."""
    t = text.lower()
    words = re.findall(r"[a-záéíóúüñ']+", t)
    es = sum(w in _ES_WORDS for w in words) + 2 * len(re.findall(r"[¿¡ñáéíóú]", t))
    en = sum(w in _EN_WORDS for w in words)
    if es == en:
        return default
    return "es" if es > en else "en"


def _t(lang: str, en: str, es: str) -> str:
    return es if lang == "es" else en


_CONTROL_SAID = {
    "play": ("Resuming", "Reanudando"), "pause": ("Paused", "En pausa"), "stop": ("Stopped", "Detenido"),
    "next": ("Next one", "Siguiente"), "previous": ("Previous one", "Anterior"),
    "shuffle_on": ("Shuffle on", "Aleatorio activado"), "shuffle_off": ("Shuffle off", "Aleatorio desactivado"),
    "repeat_off": ("Repeat off", "Repetición desactivada"), "repeat_all": ("Repeating all", "Repitiendo todo"),
    "repeat_one": ("Repeating this one", "Repitiendo esta"),
}
_TITLE_IN_ENGLISH = {"señor": "sir", "senor": "sir", "señora": "ma'am", "senora": "ma'am", "señorita": "miss", "jefe": "boss"}


def _address(title: str, language: str) -> str:
    title = (title or "").strip()
    return _TITLE_IN_ENGLISH.get(title.lower(), title) if language != "es" else title


def _speakable_title(title: Any) -> str:
    """A track/video title as it reads aloud: without (Official Video), [4K], hashtags, emoji or a long tail."""
    t = re.sub(r"[(\[{【].*?[)\]}】]", " ", str(title or ""))
    t = re.split(r"\s[|•]+\s|\s//\s", t)[0]
    t = re.sub(r"#\S+", " ", t)
    t = "".join(c for c in t if c.isalnum() or c.isspace() or c in "'’.,&-:!¡/")
    t = re.sub(r"\s+", " ", t).strip(" -:,.")
    return t if len(t) <= 70 else t[:70].rsplit(" ", 1)[0]


def _duration(seconds: Any, language: str) -> str:
    try:
        total = max(1, int(float(seconds)))
    except (TypeError, ValueError):
        return ""
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    units = ((h, "hour", "hora", "una"), (m, "minute", "minuto", "un"), (s, "second", "segundo", "un"))
    parts = []
    for n, en, es, one in units:
        if n:
            parts.append(_t(language, f"{n} {en}{'s' if n != 1 else ''}", f"{one if n == 1 else n} {es}{'s' if n != 1 else ''}"))
    return _t(language, " and ", " y ").join(parts)


def _quick_reply(done: list[dict[str, Any]], language: str, title: str) -> str | None:
    """The spoken confirmation of one plain action that worked (volume, play, pause, timer, screen),
    so the model isn't asked again just to say it. None: let the model answer."""
    if len(done) != 1 or not (done[0].get("result") or {}).get("ok"):
        return None
    name, args, out = done[0]["tool"], done[0].get("args") or {}, done[0]["result"]
    phrase = ask = ""
    if name == "set_volume" and isinstance(out.get("volume"), int):
        phrase = _t(language, f"Volume at {out['volume']} percent", f"Volumen al {out['volume']} por ciento")
    elif name == "media_control" and args.get("action") in _CONTROL_SAID:
        phrase = _t(language, *_CONTROL_SAID[args["action"]])
    elif name == "play_playlist" and not args.get("name"):
        phrase = _t(language, "Playing your liked songs", "Reproduciendo tus canciones favoritas")
    elif name in ("play_music", "play_youtube", "play_radio", "play_playlist"):
        playing = out.get("playing") if isinstance(out.get("playing"), dict) else {}
        said = _speakable_title(playing.get("title"))
        phrase = _t(language, f"Playing {said}", f"Reproduciendo {said}") if said else ""
    elif name == "set_timer" and not args.get("label"):  # a named timer ("pasta") reads better from the model
        said = _duration(out.get("seconds"), language)
        phrase = _t(language, f"Timer set for {said}", f"Temporizador de {said} en marcha") if said else ""
        ask = _t(language, "Want it full screen?", "¿Lo dejo en pantalla completa?")
    elif name == "show_screen":
        phrase = _t(language, "Done", "Listo")
    elif name == "save_favorite" and out.get("saved"):
        phrase = _t(language, f"Saved {out['saved']} to your favorites", f"Guardé {out['saved']} en tus favoritos")
    elif name == "save_favorite" and out.get("removed"):
        phrase = _t(language, f"Removed {out['removed']} from your favorites", f"Quité {out['removed']} de tus favoritos")
    elif name == "clear_history" and out.get("cleared"):
        phrase = _t(language, "Cleared your recently played", "Borré lo que escuchaste recientemente")
    elif name == "clear_history" and out.get("forgot"):
        phrase = _t(language, f"Removed {out['forgot']} from your history", f"Quité {out['forgot']} del historial")
    elif name == "create_playlist" and out.get("playlist"):
        n, pl = out.get("added") or 0, out["playlist"]
        if n:
            phrase = _t(language, f"Made the playlist {pl} with {n} song{'s' if n != 1 else ''}",
                        f"Creé la playlist {pl} con {n} canción{'es' if n != 1 else ''}")
        else:
            phrase = _t(language, f"Created the empty playlist {pl}", f"Creé la playlist vacía {pl}")
    elif name == "add_to_playlist" and out.get("playlist"):
        n, pl = out.get("added") or 0, out["playlist"]
        phrase = (_t(language, f"Added {n} to {pl}", f"Agregué {n} a {pl}") if n > 1
                  else _t(language, f"Added it to {pl}", f"Lo agregué a {pl}") if n == 1
                  else _t(language, f"Nothing to add to {pl}", f"Nada que agregar a {pl}"))
    elif name == "play_my_playlist" and out.get("playlist"):
        phrase = _t(language, f"Playing your playlist {out['playlist']}", f"Reproduciendo tu playlist {out['playlist']}")
    if not phrase:
        return None
    addr = _address(title, language)
    said = f"{phrase}, {addr}." if addr else f"{phrase}."
    return f"{said} {ask}" if ask else said


def _strip_markup(text: str) -> str:
    text = re.sub(r"<think>.*?(</think>|$)", "", text, flags=re.S)  # reasoning models
    text = re.sub(r"[*_`#>]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _clean_args(args: dict[str, Any]) -> dict[str, Any]:
    """Drop empty strings/nulls that small models like to emit for optional params."""
    return {k: v for k, v in args.items() if v not in (None, "", "null")}
