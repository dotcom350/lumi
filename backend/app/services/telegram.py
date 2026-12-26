"""The house's Telegram bot: camera alerts with a photo, and the house from the phone.

Set up in Admin > Telegram: the bot's token (from @BotFather) is stored encrypted, and a chat is
linked with a one-time code sent to the bot (/start 123456). Only linked chats are answered.

  /menu      the control panel: cameras, lights, music, alerts, status
  /camaras   a photo of each camera, refreshed and turned from its buttons, "what's there?"
  /luces     on, off, brightness, colors and saved scenes
  /musica    play, pause, next, previous, volume
  /alertas   alerts per camera, pause them for a while
  anything else is said to Nova (as if spoken to the display) and her answer comes back.

Long polling (no public address needed). Buttons edit the message they belong to, so the chat
stays tidy.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import secrets
import time
from typing import TYPE_CHECKING, Any

import httpx

from . import localtime
from .cameras import CameraError
from .detector import label_es
from .led_lights import LightsError

if TYPE_CHECKING:
    from .assistant import Assistant

log = logging.getLogger("lumi.telegram")

TOKEN_SECRET = "telegram_bot_token"
API = "https://api.telegram.org"
LINK_TTL_S = 600
POLL_S = 50

COLORS = [("Blanco", "White", "blanco"), ("Cálido", "Warm", "cálido"), ("Rojo", "Red", "rojo"), ("Verde", "Green", "verde"),
          ("Azul", "Blue", "azul"), ("Morado", "Purple", "morado"), ("Rosa", "Pink", "rosa"), ("Naranja", "Orange", "naranja")]

TEXT = {
    "es": {
        "title": "Lumi · Panel de control",
        "private": "Este bot es privado. Para usarlo, abre Lumi Admin > Telegram, pulsa «Vincular un chat» y envía aquí el código.",
        "linked": "Listo, {name}. Este chat quedó vinculado a Lumi: aquí recibirás las alertas de las cámaras y podrás controlar la casa.",
        "badcode": "Ese código no es válido o ya caducó. Genera uno nuevo en Lumi Admin > Telegram.",
        "cameras": "Cámaras", "lights": "Luces", "music": "Música", "alerts": "Alertas", "status": "Estado", "refresh": "Actualizar",
        "menu": "Menú", "back": "Volver", "on": "Encender", "off": "Apagar", "scenes": "Escenas", "colors": "Colores",
        "play": "Reproducir", "pause": "Pausa", "next": "Siguiente", "prev": "Anterior", "vol_down": "Vol −", "vol_up": "Vol +",
        "what": "¿Qué hay?", "photo_now": "Foto nueva", "left": "←", "right": "→", "up": "↑", "down": "↓",
        "no_cameras": "No hay cámaras configuradas. Agrégalas en Lumi Admin > Cámaras.",
        "no_lights": "Las luces no están configuradas (Lumi Admin > Integraciones > Luces).",
        "lights_on": "Encendidas", "lights_off": "Apagadas", "lights_na": "Sin conexión",
        "nothing_playing": "No suena nada", "playing": "Sonando", "paused": "En pausa",
        "alerts_on": "Activas", "alerts_muted": "Silenciadas hasta las {t}", "alerts_off": "Desactivadas",
        "mute1": "Silenciar 1 h", "mute8": "Silenciar 8 h", "resume": "Reanudar",
        "cam_alerts_on": "{name}: alertas activadas", "cam_alerts_off": "{name}: alertas desactivadas",
        "alert": "Alerta · {camera}", "seen": "Detectado: {what}", "at": "Hora: {t}",
        "seen_now": "Ahora se ve: {what}", "seen_none": "No se detecta nada en particular",
        "thinking": "Pensando…", "error": "No pude hacerlo: {e}", "test": "Mensaje de prueba de Lumi. Las alertas llegarán a este chat.",
        "timers": "Alarmas", "skills": "Skills", "weather": "Clima", "night": "Modo noche", "night_on": "Activar", "night_off": "Desactivar",
        "search_music": "Buscar y reproducir", "favorites": "Favoritos", "no_favorites": "Aún no hay favoritos.",
        "ask_music": "¿Qué quieres escuchar? Escribe una canción, un artista, una emisora o un estilo («salsa», «Bad Bunny», «música para estudiar»).",
        "ask_alarm": "¿A qué hora pongo la alarma? Por ejemplo «7:30», «mañana a las 6» o «el sábado a las 9 para el gimnasio».",
        "ask_timer": "¿De cuánto es el temporizador? Por ejemplo «20 minutos» o «1 hora para el horno».",
        "ask_skill": "Escribe lo que quieres preguntarle a «{name}», o pulsa Ejecutar.",
        "new_alarm": "Nueva alarma", "other_timer": "Otro tiempo", "cancel": "Cancelar", "run": "Ejecutar",
        "no_timers": "No hay alarmas ni temporizadores.", "alarm_at": "Alarma {label}· {t}", "timer_left": "Temporizador {label}· quedan {m}",
        "no_skills": "No hay skills activas. Agrégalas en Lumi Admin > Skills.", "skills_title": "Skills · elige una",
        "canceled": "Cancelado.", "night_title": "Modo noche: la pantalla se oscurece y el micrófono descansa.",
        "displays": "Pantallas", "online": "conectada", "offline": "desconectada",
        "guard_on": "Modo anti-intrusos: activado", "guard_off": "Modo anti-intrusos: desactivado",
        "intruder": "Intruso · {camera}", "warned": "Las pantallas le ordenaron salir (en inglés).",
        "security": "Seguridad", "home": "Casa", "assistant": "Asistente", "ask_nova_btn": "Pregúntale a Nova",
        "ask_nova": "Escríbeme lo que quieras: «apaga las luces», «¿qué hay en la cámara?», «pon una alarma a las 7».",
        "away_btn_on": "Salí de casa", "away_btn_off": "Ya llegué", "away_on": "Fuera de casa: sí", "away_off": "Fuera de casa: no",
        "away_set": "Listo: nadie en casa. Grabo si algo pasa.", "away_unset": "Bienvenido. Dejo de grabar por estar fuera.",
        "recordings": "Grabaciones", "rec_on": "Grabación: activada", "rec_off": "Grabación: desactivada",
        "rec_now": "Grabando ahora ({why})", "rec_idle": "No está grabando ahora", "rec_disabled": "La grabación está desactivada (actívala aquí o en Lumi Admin > Grabaciones).",
        "why_always": "siempre", "why_guard": "modo anti-intrusos", "why_away": "fuera de casa", "why_schedule": "horario",
        "rec_saved": "Guardadas: {n} · {size} · se borran a los {days} días", "no_recordings": "Aún no hay grabaciones guardadas.",
        "rec_clip": "Ver clip", "rec_full": "Video completo", "rec_delete": "Borrar", "rec_confirm": "Sí, borrar", "rec_deleted": "Grabación borrada.",
        "rec_gone": "Esa grabación ya no existe.", "rec_sending": "Preparando el video…", "more": "Más", "context_only": "minutos alrededor de un evento",
        "happened": "Qué pasó", "described": "Lo que se ve:", "talk": "{camera} · el intruso habló\nDijo: «{heard}»\nLe respondí: «{reply}»",
        "guard_short_on": "Anti-intrusos: activado", "guard_short_off": "Anti-intrusos: desactivado",
        "help": ("Esto es lo que puedo hacer:\n\n"
                 "/menu · el panel de control\n\nSeguridad\n/seguridad · cámaras, alertas, anti-intrusos y grabaciones\n"
                 "/camaras · fotos de las cámaras\n/grabaciones · ver, descargar y borrar grabaciones\n/alertas · alertas de las cámaras\n"
                 "/salgo · salí de casa (graba si algo pasa)\n/llegue · ya llegué\n\nCasa\n/luces · encender, apagar, colores y escenas\n"
                 "/musica · buscar, reproducir, pausar, volumen\n\nAsistente\n/alarmas · alarmas y temporizadores\n/skills · tus skills\n"
                 "/clima · el tiempo\n/estado · cómo está la casa\n\n"
                 "También puedes escribirme como le hablas a Nova: «enciende las luces en azul», «pon música relajante», "
                 "«¿qué ves en la cámara de la sala?»."),
        "commands": [("menu", "Panel de control"), ("seguridad", "Cámaras, alertas, anti-intrusos, grabaciones"),
                     ("camaras", "Fotos de las cámaras"), ("grabaciones", "Ver y descargar grabaciones"), ("salgo", "Salí de casa"),
                     ("llegue", "Ya llegué"), ("luces", "Controlar las luces"), ("musica", "Controlar la música"),
                     ("alarmas", "Alarmas y temporizadores"), ("skills", "Tus skills"), ("clima", "El tiempo"),
                     ("alertas", "Alertas de las cámaras"), ("estado", "Cómo está la casa"), ("ayuda", "Qué puedo hacer")],
    },
    "en": {
        "title": "Lumi · Control panel",
        "private": "This bot is private. To use it, open Lumi Admin > Telegram, press «Link a chat» and send the code here.",
        "linked": "Done, {name}. This chat is linked to Lumi: camera alerts arrive here and you can control the house.",
        "badcode": "That code is wrong or expired. Make a new one in Lumi Admin > Telegram.",
        "cameras": "Cameras", "lights": "Lights", "music": "Music", "alerts": "Alerts", "status": "Status", "refresh": "Refresh",
        "menu": "Menu", "back": "Back", "on": "On", "off": "Off", "scenes": "Scenes", "colors": "Colors",
        "play": "Play", "pause": "Pause", "next": "Next", "prev": "Previous", "vol_down": "Vol −", "vol_up": "Vol +",
        "what": "What's there?", "photo_now": "New photo", "left": "←", "right": "→", "up": "↑", "down": "↓",
        "no_cameras": "No cameras yet. Add them in Lumi Admin > Cameras.",
        "no_lights": "The lights are not set up (Lumi Admin > Integrations > Lights).",
        "lights_on": "On", "lights_off": "Off", "lights_na": "Not connected",
        "nothing_playing": "Nothing playing", "playing": "Playing", "paused": "Paused",
        "alerts_on": "On", "alerts_muted": "Muted until {t}", "alerts_off": "Off",
        "mute1": "Mute 1 h", "mute8": "Mute 8 h", "resume": "Resume",
        "cam_alerts_on": "{name}: alerts on", "cam_alerts_off": "{name}: alerts off",
        "alert": "Alert · {camera}", "seen": "Seen: {what}", "at": "Time: {t}",
        "seen_now": "In view now: {what}", "seen_none": "Nothing in particular in view",
        "thinking": "Thinking…", "error": "I couldn't do it: {e}", "test": "Test message from Lumi. Alerts will arrive in this chat.",
        "timers": "Alarms", "skills": "Skills", "weather": "Weather", "night": "Night mode", "night_on": "Turn on", "night_off": "Turn off",
        "search_music": "Search and play", "favorites": "Favorites", "no_favorites": "No favorites yet.",
        "ask_music": "What do you want to hear? Write a song, an artist, a station or a style («jazz», «Coldplay», «music to study»).",
        "ask_alarm": "What time for the alarm? For example «7:30», «tomorrow at 6» or «Saturday at 9 for the gym».",
        "ask_timer": "How long is the timer? For example «20 minutes» or «1 hour for the oven».",
        "ask_skill": "Write what you want to ask «{name}», or press Run.",
        "new_alarm": "New alarm", "other_timer": "Other time", "cancel": "Cancel", "run": "Run",
        "no_timers": "No alarms or timers.", "alarm_at": "Alarm {label}· {t}", "timer_left": "Timer {label}· {m} left",
        "no_skills": "No skills are on. Add them in Lumi Admin > Skills.", "skills_title": "Skills · pick one",
        "canceled": "Canceled.", "night_title": "Night mode: the screen goes dark and the microphone rests.",
        "displays": "Displays", "online": "connected", "offline": "offline",
        "guard_on": "Anti-intruder mode: on", "guard_off": "Anti-intruder mode: off",
        "intruder": "Intruder · {camera}", "warned": "The displays told them to leave.",
        "security": "Security", "home": "House", "assistant": "Assistant", "ask_nova_btn": "Ask Nova",
        "ask_nova": "Write anything: «turn off the lights», «what's on the camera?», «set an alarm for 7».",
        "away_btn_on": "I've left home", "away_btn_off": "I'm back", "away_on": "Away from home: yes", "away_off": "Away from home: no",
        "away_set": "Done: nobody home. I record if anything happens.", "away_unset": "Welcome back. I stop recording for being away.",
        "recordings": "Recordings", "rec_on": "Recording: on", "rec_off": "Recording: off",
        "rec_now": "Recording now ({why})", "rec_idle": "Not recording now", "rec_disabled": "Recording is off (turn it on here or in Lumi Admin > Recordings).",
        "why_always": "always", "why_guard": "anti-intruder mode", "why_away": "away from home", "why_schedule": "schedule",
        "rec_saved": "Saved: {n} · {size} · deleted after {days} days", "no_recordings": "No recordings saved yet.",
        "rec_clip": "Watch clip", "rec_full": "Full video", "rec_delete": "Delete", "rec_confirm": "Yes, delete", "rec_deleted": "Recording deleted.",
        "rec_gone": "That recording no longer exists.", "rec_sending": "Preparing the video…", "more": "More", "context_only": "minutes around an event",
        "happened": "What happened", "described": "What it shows:", "talk": "{camera} · the intruder spoke\nSaid: «{heard}»\nI answered: «{reply}»",
        "guard_short_on": "Anti-intruder: on", "guard_short_off": "Anti-intruder: off",
        "help": ("Here is what I can do:\n\n"
                 "/menu · the control panel\n\nSecurity\n/seguridad · cameras, alerts, anti-intruder and recordings\n"
                 "/camaras · camera photos\n/grabaciones · watch, download and delete recordings\n/alertas · camera alerts\n"
                 "/salgo · I've left home (records if anything happens)\n/llegue · I'm back\n\nHouse\n/luces · lights on, off, colors and scenes\n"
                 "/musica · search, play, pause, volume\n\nAssistant\n/alarmas · alarms and timers\n/skills · your skills\n"
                 "/clima · the weather\n/estado · how the house is\n\n"
                 "You can also write to me as you talk to Nova: «turn the lights blue», «play relaxing music», "
                 "«what do you see on the living room camera?»."),
        "commands": [("menu", "Control panel"), ("seguridad", "Cameras, alerts, anti-intruder, recordings"),
                     ("camaras", "Camera photos"), ("grabaciones", "Watch and download recordings"), ("salgo", "I've left home"),
                     ("llegue", "I'm back"), ("luces", "Control the lights"), ("musica", "Control the music"),
                     ("alarmas", "Alarms and timers"), ("skills", "Your skills"), ("clima", "The weather"),
                     ("alertas", "Camera alerts"), ("estado", "How the house is"), ("ayuda", "What I can do")],
    },
}


class TelegramError(Exception):
    pass


def kb(rows: list[list[tuple[str, str]]]) -> dict[str, Any]:
    return {"inline_keyboard": [[{"text": t, "callback_data": d[:64]} for t, d in row] for row in rows if row]}


class TelegramBot:
    def __init__(self, assistant: Assistant) -> None:
        self.a = assistant
        self._task: asyncio.Task | None = None
        self._codes: dict[str, float] = {}
        self._offset = 0
        self.me: dict[str, Any] | None = None
        self.error = ""
        self._commands_for: str = ""
        self._waiting: dict[int, tuple[str, float]] = {}  # chat -> (what the next message answers, until)

    # ---------------------------------------------------------------- setup
    async def token(self) -> str:
        return (await self.a.store.get_secret(TOKEN_SECRET)) or ""

    async def call(self, method: str, data: dict[str, Any] | None = None, files: dict[str, Any] | None = None,
                   timeout: float = 20, token: str | None = None) -> Any:
        tok = token if token is not None else await self.token()
        if not tok:
            raise TelegramError("No bot token")
        url = f"{API}/bot{tok}/{method}"
        async with httpx.AsyncClient(timeout=timeout) as client:
            if files:
                form = {k: (json.dumps(v) if isinstance(v, (dict, list)) else str(v)) for k, v in (data or {}).items()}
                r = await client.post(url, data=form, files=files)
            else:
                r = await client.post(url, json=data or {})
        try:
            body = r.json()
        except ValueError as e:
            raise TelegramError(f"HTTP {r.status_code}") from e
        if not body.get("ok"):
            raise TelegramError(body.get("description") or f"HTTP {r.status_code}")
        return body.get("result")

    async def check(self, token: str) -> dict[str, Any]:
        """The bot behind a token (raises when the token is wrong)."""
        return await self.call("getMe", token=token, timeout=10)

    def new_link_code(self) -> str:
        now = time.time()
        self._codes = {c: t for c, t in self._codes.items() if t > now}
        code = f"{secrets.randbelow(900000) + 100000}"
        self._codes[code] = now + LINK_TTL_S
        return code

    async def status(self) -> dict[str, Any]:
        tok = await self.token()
        s = (await self.a.store.get()).telegram
        bot = None
        if tok:
            try:
                bot = self.me or await self.check(tok)
                self.me = bot
            except TelegramError as e:
                self.error = str(e)
        return {"has_token": bool(tok), "bot": {"username": bot.get("username"), "name": bot.get("first_name")} if bot else None,
                "error": self.error if tok and not bot else "", "running": bool(self._task and not self._task.done()),
                **s.model_dump()}

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        if self._task:
            self._task.cancel()

    def reset(self) -> None:
        """The token changed: look the bot up again."""
        self.me = None
        self.error = ""
        self._commands_for = ""
        self._offset = 0

    # ---------------------------------------------------------------- helpers
    async def _lang(self) -> str:
        return (await self.a.store.get()).telegram.language

    async def _t(self) -> dict[str, Any]:
        return TEXT[await self._lang()]

    async def _device(self) -> str:
        """The display the bot acts on by default: the chosen one, else one that is connected."""
        s = await self.a.store.get()
        devices = await self.a.hub.list_devices()
        if s.telegram.device_id and any(d.id == s.telegram.device_id for d in devices):
            return s.telegram.device_id
        online = [d for d in devices if d.online]
        return (online or devices)[0].id if devices else ""

    async def _music_device(self) -> str:
        """Where music buttons act: the display that is playing (or the default one)."""
        return await self.a._playback_target(await self._device(), None)

    async def _names(self) -> dict[str, str]:
        return {d.id: d.name for d in await self.a.hub.list_devices()}

    async def _now_text(self, ts: float | None = None) -> str:
        settings = await self.a.store.get()
        zone = localtime.cached_zone(settings)
        t = dt.datetime.fromtimestamp(ts or time.time(), zone) if zone else dt.datetime.fromtimestamp(ts or time.time())
        return localtime.time_text(t, settings.general.clock_format)

    async def _chats(self) -> list[int]:
        return [int(c["id"]) for c in (await self.a.store.get()).telegram.chats]

    async def _allowed(self, chat_id: int) -> bool:
        return chat_id in await self._chats()

    async def send(self, chat_id: int, text: str, markup: dict[str, Any] | None = None) -> Any:
        data: dict[str, Any] = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        if markup:
            data["reply_markup"] = markup
        return await self.call("sendMessage", data)

    async def edit(self, chat_id: int, message_id: int, text: str, markup: dict[str, Any] | None = None, photo: bool = False) -> None:
        data: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id}
        if markup:
            data["reply_markup"] = markup
        try:
            if photo:
                await self.call("editMessageCaption", {**data, "caption": text})
            else:
                await self.call("editMessageText", {**data, "text": text, "disable_web_page_preview": True})
        except TelegramError as e:
            if "not modified" not in str(e):
                raise

    async def send_photo(self, chat_id: int, jpg: bytes, caption: str, markup: dict[str, Any] | None = None) -> Any:
        data: dict[str, Any] = {"chat_id": chat_id, "caption": caption}
        if markup:
            data["reply_markup"] = markup
        return await self.call("sendPhoto", data, files={"photo": ("camera.jpg", jpg, "image/jpeg")}, timeout=40)

    async def replace_photo(self, chat_id: int, message_id: int, jpg: bytes, caption: str, markup: dict[str, Any] | None = None) -> None:
        data: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id,
                                "media": {"type": "photo", "media": "attach://photo", "caption": caption}}
        if markup:
            data["reply_markup"] = markup
        await self.call("editMessageMedia", data, files={"photo": ("camera.jpg", jpg, "image/jpeg")}, timeout=40)

    # ---------------------------------------------------------------- alerts
    async def send_alert(self, alert: dict[str, Any], photo: bytes) -> None:
        s = (await self.a.store.get()).telegram
        if not s.enabled or not s.alerts or not s.chats or not await self.token():
            return
        T = TEXT[s.language]
        what = ", ".join(alert["labels_es"] if s.language == "es" else alert["labels"])
        title = T["intruder" if alert.get("guard") else "alert"].format(camera=alert["camera"])
        caption = f"{title}\n{T['seen'].format(what=what)}\n{T['at'].format(t=await self._now_text(alert['at']))}"
        if alert.get("guard"):
            caption += f"\n{T['warned']}"
        markup = kb([[(T["photo_now"], f"cam:{alert['camera_id']}"), (T["what"], f"look:{alert['camera_id']}")],
                     [(T["mute1"], "mute:1"), (T["security"], "sec")]])
        sent: list[tuple[int, int]] = []
        for chat in s.chats:
            try:
                msg = await self.send_photo(int(chat["id"]), photo, caption, markup)
                if isinstance(msg, dict) and msg.get("message_id"):
                    sent.append((int(chat["id"]), int(msg["message_id"])))
            except TelegramError as e:
                log.warning("telegram alert to %s failed: %s", chat.get("name"), e)
        return sent

    async def send_description(self, sent: list[tuple[int, int]], text: str) -> None:
        """What the AI sees in an alert's photo, as an answer to that photo."""
        T = await self._t()
        for chat_id, mid in sent:
            with contextlib.suppress(TelegramError):
                await self.call("sendMessage", {"chat_id": chat_id, "text": f"{T['described']}\n{text}"[:4000],
                                                "reply_parameters": {"message_id": mid, "allow_sending_without_reply": True}})

    async def notify_talk(self, camera: str, heard: str, reply: str) -> None:
        s = (await self.a.store.get()).telegram
        if not s.enabled or not s.alerts or not await self.token():
            return
        T = TEXT[s.language]
        for chat in s.chats:
            with contextlib.suppress(TelegramError):
                await self.send(int(chat["id"]), T["talk"].format(camera=camera, heard=heard[:500], reply=reply[:500]))

    async def send_video(self, chat_id: int, mp4: bytes, caption: str, name: str = "lumi.mp4", document: bool = False) -> Any:
        kind = "document" if document else "video"
        data: dict[str, Any] = {"chat_id": chat_id, "caption": caption[:1000]}
        if not document:
            data["supports_streaming"] = "true"
        return await self.call("sendDocument" if document else "sendVideo", data, files={kind: (name, mp4, "video/mp4")}, timeout=300)

    async def test(self) -> int:
        T = await self._t()
        sent = 0
        for chat in await self._chats():
            await self.send(chat, T["test"], kb([[(T["menu"], "menu")]]))
            sent += 1
        return sent

    # ---------------------------------------------------------------- polling
    async def _run(self) -> None:
        while True:
            try:
                s = (await self.a.store.get()).telegram
                tok = await self.token()
                if not s.enabled or not tok:
                    await asyncio.sleep(5)
                    continue
                if self._commands_for != tok + s.language:
                    await self._setup(s.language)
                    self._commands_for = tok + s.language
                updates = await self.call("getUpdates", {"offset": self._offset, "timeout": POLL_S,
                                                         "allowed_updates": ["message", "callback_query"]}, timeout=POLL_S + 10)
                self.error = ""
                for u in updates or []:
                    self._offset = max(self._offset, int(u["update_id"]) + 1)
                    asyncio.create_task(self._handle(u))
            except asyncio.CancelledError:
                raise
            except TelegramError as e:
                self.error = str(e)
                log.warning("telegram: %s", e)
                await asyncio.sleep(30 if "Unauthorized" in str(e) or "Not Found" in str(e) else 5)
            except Exception as e:  # noqa: BLE001
                self.error = type(e).__name__
                log.warning("telegram polling: %s", e)
                await asyncio.sleep(5)

    async def _setup(self, language: str) -> None:
        with contextlib.suppress(TelegramError):
            self.me = await self.call("getMe")
            await self.call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in TEXT[language]["commands"]]})
            await self.call("setMyDescription", {"description": "Lumi: alertas de cámaras y control de la casa." if language == "es"
                                                 else "Lumi: camera alerts and control of the house."})
            await self.call("setMyShortDescription", {"short_description": "Asistente de la casa Lumi" if language == "es" else "Lumi home assistant"})

    async def _handle(self, u: dict[str, Any]) -> None:
        try:
            if "callback_query" in u:
                await self._on_button(u["callback_query"])
            elif "message" in u:
                await self._on_message(u["message"])
        except Exception as e:  # noqa: BLE001
            log.warning("telegram update failed: %s", e)

    # ---------------------------------------------------------------- messages
    async def _on_message(self, m: dict[str, Any]) -> None:
        chat_id = int(m["chat"]["id"])
        text = (m.get("text") or "").strip()
        T = await self._t()
        if not await self._allowed(chat_id):
            code = text.split()[-1] if text else ""
            if code.isdigit() and self._codes.get(code, 0) > time.time():
                self._codes.pop(code, None)
                who = m.get("from", {})
                name = " ".join(x for x in (who.get("first_name"), who.get("last_name")) if x) or who.get("username") or str(chat_id)
                s = await self.a.store.get()
                chats = [c for c in s.telegram.chats if int(c["id"]) != chat_id] + [{"id": chat_id, "name": name}]
                await self.a.store.update({"telegram": {"chats": chats}})
                await self.send(chat_id, T["linked"].format(name=name.split()[0]))
                await self.menu(chat_id)
            elif code.isdigit():
                await self.send(chat_id, T["badcode"])
            else:
                await self.send(chat_id, T["private"])
            return
        if not text:
            return
        cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
        waiting = self._waiting.pop(chat_id, None)
        if waiting and not cmd and waiting[1] > time.time():
            await self._answer_prompt(chat_id, waiting[0], text)
            return
        if cmd in ("/start", "/menu"):
            await self.menu(chat_id)
        elif cmd in ("/camaras", "/cameras", "/foto", "/photo"):
            await self.cameras_menu(chat_id, photos=True)
        elif cmd in ("/luces", "/lights"):
            await self.lights_menu(chat_id)
        elif cmd in ("/musica", "/music"):
            await self.music_menu(chat_id)
        elif cmd in ("/alertas", "/alerts"):
            await self.alerts_menu(chat_id)
        elif cmd in ("/seguridad", "/security"):
            await self.security_menu(chat_id)
        elif cmd in ("/grabaciones", "/recordings"):
            await self.recordings_menu(chat_id)
        elif cmd in ("/salgo", "/away"):
            await self.set_away(chat_id, True)
        elif cmd in ("/llegue", "/back", "/home"):
            await self.set_away(chat_id, False)
        elif cmd in ("/alarmas", "/alarms", "/timers"):
            await self.timers_menu(chat_id)
        elif cmd in ("/skills",):
            await self.skills_menu(chat_id)
        elif cmd in ("/clima", "/weather"):
            await self.ask_nova(chat_id, "¿Cómo está el clima hoy y cómo estará mañana?" if await self._lang() == "es" else "What's the weather today and tomorrow?")
        elif cmd in ("/estado", "/status"):
            await self.send(chat_id, await self.status_text(), kb([[(T["menu"], "menu")]]))
        elif cmd in ("/ayuda", "/help"):
            await self.send(chat_id, T["help"], kb([[(T["menu"], "menu")]]))
        else:
            await self.ask_nova(chat_id, text)

    async def ask_nova(self, chat_id: int, text: str) -> None:
        T = await self._t()
        device = await self._device()
        with contextlib.suppress(TelegramError):
            await self.call("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        out: dict[str, Any] = {}
        try:
            s = (await self.a.store.get()).telegram
            out = await self.a.handle_text(device, text, language=await self._lang(), speak=False,
                                           prefer="chatgpt" if s.ai == "gpt" else None, via="telegram")
            reply = (out.get("reply") or "").strip() or "OK"
        except Exception as e:  # noqa: BLE001
            reply = T["error"].format(e=e)
        await self.send(chat_id, reply)
        # A camera Nova showed or looked at: its photo here too.
        for act in out.get("actions") or []:
            args = act.get("args") or {}
            if act.get("tool") == "cameras" and args.get("action") in ("show", "look"):
                with contextlib.suppress(Exception):
                    cam = await self.a.cameras.find(args.get("camera"))
                    await self.camera_photo(chat_id, cam["id"])
                break

    # ---------------------------------------------------------------- screens
    async def status_text(self) -> str:
        T = await self._t()
        lang = await self._lang()
        lines = [T["title"], ""]
        settings = await self.a.store.get()
        if await self.a.lights.configured():
            try:
                st = await self.a.lights.state(lang)
                if st.get("connected") is False:
                    lights = T["lights_na"]
                elif st.get("power"):
                    lights = f"{T['lights_on']} · {st.get('brightness', '?')}%"
                else:
                    lights = T["lights_off"]
            except LightsError:
                lights = T["lights_na"]
            lines.append(f"{T['lights']}: {lights}")
        devices = await self.a.hub.list_devices()
        playing_any = False
        for d in devices:
            np = self.a.media.now_playing(d.id)
            if np and np.get("title"):
                playing_any = True
                state = T["paused"] if np.get("status") == "paused" else T["playing"]
                artist = f" · {np['artist']}" if np.get("artist") else ""
                lines.append(f"{T['music']} ({d.name}): {state} · {np['title']}{artist}")
        if not playing_any:
            lines.append(f"{T['music']}: {T['nothing_playing']}")
        if devices:
            on = T["online"]
            lines.append(f"{T['displays']}: " + ", ".join(f"{d.name} ({on if d.online else T['offline']})" for d in devices))
        cams = [c for c in settings.cameras.items if c.get("enabled", True)]
        if cams:
            lines.append(f"{T['cameras']}: {', '.join(c['name'] for c in cams)}")
        lines.append(f"{T['alerts']}: {await self._alerts_state()}")
        lines.append(T["guard_short_on" if settings.cameras.guard else "guard_short_off"])
        if settings.recording.enabled:
            why = await self.a.recorder.why(settings)
            lines.append(T["rec_now"].format(why=T[f"why_{why}"]) if why else T["rec_idle"])
        if settings.recording.away:
            lines.append(T["away_on"])
        return "\n".join(lines)

    async def _alerts_state(self) -> str:
        T = await self._t()
        s = await self.a.store.get()
        if not s.telegram.alerts or not any(c.get("alerts") for c in s.cameras.items):
            return T["alerts_off"]
        if s.cameras.alerts_muted_until > time.time():
            return T["alerts_muted"].format(t=await self._now_text(s.cameras.alerts_muted_until))
        return T["alerts_on"]

    def _menu_kb(self, T: dict[str, Any], away: bool = False) -> dict[str, Any]:
        return kb([[(T["security"], "sec"), (T["home"], "home")],
                   [(T["assistant"], "asst"), (T["ask_nova_btn"], "ask:nova")],
                   [(T["away_btn_off"] if away else T["away_btn_on"], "away:0" if away else "away:1")],
                   [(T["refresh"], "menu")]])

    async def _show(self, chat_id: int, message_id: int | None, text: str, markup: dict[str, Any]) -> None:
        if message_id:
            await self.edit(chat_id, message_id, text, markup)
        else:
            await self.send(chat_id, text, markup)

    async def menu(self, chat_id: int, message_id: int | None = None) -> None:
        T = await self._t()
        text = await self.status_text()
        away = (await self.a.store.get()).recording.away
        await self._show(chat_id, message_id, text, self._menu_kb(T, away))

    async def security_menu(self, chat_id: int, message_id: int | None = None) -> None:
        T = await self._t()
        s = await self.a.store.get()
        why = await self.a.recorder.why(s)
        lines = [T["security"], "", T["guard_short_on" if s.cameras.guard else "guard_short_off"],
                 f"{T['alerts']}: {await self._alerts_state()}",
                 (T["rec_now"].format(why=T[f"why_{why}"]) if why else T["rec_idle"]) if s.recording.enabled else T["rec_off"],
                 T["away_on" if s.recording.away else "away_off"]]
        rows = [[(T["cameras"], "cams"), (T["recordings"], "recs")],
                [(T["alerts"], "alerts"), (T["guard_short_on" if s.cameras.guard else "guard_short_off"], "guard:sec")],
                [(T["rec_on" if s.recording.enabled else "rec_off"], "rect:sec"), (T["away_on" if s.recording.away else "away_off"], "away:t")],
                [(T["menu"], "menu")]]
        await self._show(chat_id, message_id, "\n".join(lines), kb(rows))

    async def home_menu(self, chat_id: int, message_id: int | None = None) -> None:
        T = await self._t()
        rows = [[(T["lights"], "lights"), (T["music"], "music")],
                [(T["night"], "night"), (T["favorites"], "favs")],
                [(T["menu"], "menu")]]
        await self._show(chat_id, message_id, T["home"], kb(rows))

    async def assistant_menu(self, chat_id: int, message_id: int | None = None) -> None:
        T = await self._t()
        rows = [[(T["timers"], "timers"), (T["skills"], "skills")],
                [(T["weather"], "weather"), (T["ask_nova_btn"], "ask:nova")],
                [(T["menu"], "menu")]]
        await self._show(chat_id, message_id, T["assistant"], kb(rows))

    # ---------------------------------------------------------------- recordings
    def _size(self, n: float) -> str:
        return f"{n / 1024**3:.1f} GB" if n >= 1024**3 else f"{n / 1024**2:.0f} MB"

    async def _when(self, ts: float) -> str:
        s = await self.a.store.get()
        tz = await localtime.zone(s, getattr(self.a, "weather", None))
        d = dt.datetime.fromtimestamp(ts, tz) if tz else dt.datetime.fromtimestamp(ts).astimezone()
        return d.strftime("%d/%m %H:%M")

    def _labels(self, labels: list[str], lang: str) -> str:
        names = {"motion": "movimiento" if lang == "es" else "motion"}
        return ", ".join(names.get(x) or (label_es(x) if lang == "es" else x) for x in labels)

    async def recordings_menu(self, chat_id: int, message_id: int | None = None, page: int = 0) -> None:
        T = await self._t()
        lang = await self._lang()
        s = await self.a.store.get()
        rec = self.a.recorder
        items = rec.list()
        lines = [T["recordings"]]
        if not s.recording.enabled:
            lines.append(T["rec_disabled"])
        else:
            why = await rec.why(s)
            lines.append(T["rec_now"].format(why=T[f"why_{why}"]) if why else T["rec_idle"])
        used = await asyncio.to_thread(rec.usage)
        lines.append(T["rec_saved"].format(n=len(items), size=self._size(used), days=s.recording.days))
        if not items:
            lines.append(T["no_recordings"])
        per = 8
        chunk = items[page * per:(page + 1) * per]
        rows: list[list[tuple[str, str]]] = []
        for m in chunk:
            what = self._labels(m.get("labels") or [], lang) or T["context_only"]
            rows.append([(f"{await self._when(m['start'])} · {m['camera']} · {what}"[:60], f"rv:{m['id']}")])
        if len(items) > (page + 1) * per:
            rows.append([(T["more"], f"recs:{page + 1}")])
        rows.append([(T["rec_on" if s.recording.enabled else "rec_off"], "rect:recs"), (T["refresh"], "recs")])
        rows.append([(T["security"], "sec"), (T["menu"], "menu")])
        await self._show(chat_id, message_id, "\n".join(lines), kb(rows))

    async def recording_view(self, chat_id: int, rec_id: str) -> None:
        T = await self._t()
        lang = await self._lang()
        rec = self.a.recorder
        m = rec.get(rec_id)
        if not m:
            await self.send(chat_id, T["rec_gone"])
            return
        start, end = await self._when(m["start"]), (await self._when(m["end"]))[-5:]
        lines = [f"{m['camera']} · {start}–{end} · {self._size(m.get('size', 0))}"]
        if m.get("events"):
            lines.append(f"{T['happened']}:")
            seen: set[str] = set()
            for e in m["events"]:
                key = ",".join(e["labels"])
                if key in seen:
                    continue
                seen.add(key)
                lines.append(f"· {(await self._when(e['t']))[-5:]} {self._labels(e['labels'], lang)}")
                if len(seen) >= 8:
                    break
        else:
            lines.append(T["context_only"])
        markup = kb([[(T["rec_clip"], f"rc:{rec_id}"), (T["rec_full"], f"rf:{rec_id}")],
                     [(T["rec_delete"], f"rd:{rec_id}"), (T["recordings"], "recs")]])
        thumb = rec.thumb(rec_id)
        if thumb:
            await self.send_photo(chat_id, thumb.read_bytes(), "\n".join(lines), markup)
        else:
            await self.send(chat_id, "\n".join(lines), markup)

    async def cameras_menu(self, chat_id: int, message_id: int | None = None, photos: bool = False) -> None:
        T = await self._t()
        cams = [c for c in await self.a.cameras.items() if c.get("enabled", True)]
        if not cams:
            await (self.edit(chat_id, message_id, T["no_cameras"], kb([[(T["menu"], "menu")]])) if message_id
                   else self.send(chat_id, T["no_cameras"]))
            return
        if photos or len(cams) == 1:
            for c in cams:
                await self.camera_photo(chat_id, c["id"])
            return
        markup = kb([[(c["name"], f"cam:{c['id']}")] for c in cams] + [[(T["security"], "sec"), (T["menu"], "menu")]])
        if message_id:
            await self.edit(chat_id, message_id, T["cameras"], markup)
        else:
            await self.send(chat_id, T["cameras"], markup)

    async def _camera_view(self, camera_id: str) -> tuple[bytes, str, dict[str, Any]]:
        T = await self._t()
        lang = await self._lang()
        cam = await self.a.cameras.get(camera_id)
        jpg = await self.a.cameras.snapshot(camera_id)
        found: list[dict[str, Any]] = []
        if self.a.detector.available:
            with contextlib.suppress(Exception):
                found = await self.a.detector.detect(jpg, (await self.a.store.get()).cameras.min_score)
        if found:
            from .detector import draw

            jpg = await asyncio.to_thread(draw, jpg, found, lang == "es")
        names = sorted({f["label"] for f in found})
        what = ", ".join(label_es(n) if lang == "es" else n for n in names)
        caption = f"{cam['name']} · {await self._now_text()}\n" + (T["seen_now"].format(what=what) if names else T["seen_none"])
        rows: list[list[tuple[str, str]]] = [[(T["photo_now"], f"cam:{camera_id}"), (T["what"], f"look:{camera_id}")]]
        if cam.get("ptz"):
            rows.append([(T["left"], f"ptz:{camera_id}:left"), (T["up"], f"ptz:{camera_id}:up"),
                         (T["down"], f"ptz:{camera_id}:down"), (T["right"], f"ptz:{camera_id}:right")])
        rows.append([(T["menu"], "menu")])
        return jpg, caption, kb(rows)

    async def camera_photo(self, chat_id: int, camera_id: str, message_id: int | None = None) -> None:
        T = await self._t()
        try:
            jpg, caption, markup = await self._camera_view(camera_id)
        except CameraError as e:
            await self.send(chat_id, T["error"].format(e=e))
            return
        if message_id:
            await self.replace_photo(chat_id, message_id, jpg, caption, markup)
        else:
            await self.send_photo(chat_id, jpg, caption, markup)

    async def lights_menu(self, chat_id: int, message_id: int | None = None, note: str = "") -> None:
        T = await self._t()
        lang = await self._lang()
        if not await self.a.lights.configured():
            await (self.edit(chat_id, message_id, T["no_lights"], kb([[(T["menu"], "menu")]])) if message_id
                   else self.send(chat_id, T["no_lights"]))
            return
        try:
            info = await self.a.lights.options(lang)
            st = await self.a.lights.state(lang)
        except LightsError as e:
            info, st = {}, {"connected": False, "error": str(e)}
        if st.get("connected") is False:
            state = T["lights_na"]
        elif st.get("power"):
            state = f"{T['lights_on']} · {st.get('brightness', '?')}%"
        else:
            state = T["lights_off"]
        text = f"{T['lights']}: {state}" + (f"\n{note}" if note else "")
        scenes = list((info.get("scenes") or {}).keys())[:8]
        rows = [[(T["on"], "l:on"), (T["off"], "l:off")],
                [("25%", "l:b:25"), ("50%", "l:b:50"), ("75%", "l:b:75"), ("100%", "l:b:100")],
                [(es if lang == "es" else en, f"l:c:{v}") for es, en, v in COLORS[:4]],
                [(es if lang == "es" else en, f"l:c:{v}") for es, en, v in COLORS[4:]]]
        for i in range(0, len(scenes), 3):
            rows.append([(n, f"l:s:{n}") for n in scenes[i : i + 3]])
        rows.append([(T["refresh"], "lights"), (T["menu"], "menu")])
        if message_id:
            await self.edit(chat_id, message_id, text, kb(rows))
        else:
            await self.send(chat_id, text, kb(rows))

    async def music_menu(self, chat_id: int, message_id: int | None = None, note: str = "") -> None:
        T = await self._t()
        device = await self._music_device()
        where = (await self._names()).get(device, "")
        np = self.a.media.now_playing(device)
        if np and np.get("title"):
            state = T["paused"] if np.get("status") == "paused" else T["playing"]
            text = f"{T['music']} · {where}: {state}\n{np['title']}" + (f"\n{np['artist']}" if np.get("artist") else "")
            playing = np.get("status") != "paused"
        else:
            text, playing = f"{T['music']}: {T['nothing_playing']}", False
        if note:
            text += f"\n\n{note}"
        rows = [[(T["prev"], "m:previous"), (T["pause"] if playing else T["play"], "m:pause" if playing else "m:play"), (T["next"], "m:next")],
                [(T["vol_down"], "m:vol:-10"), (T["vol_up"], "m:vol:10")],
                [(T["search_music"], "ask:music"), (T["favorites"], "favs")],
                [(T["refresh"], "music"), (T["menu"], "menu")]]
        if message_id:
            await self.edit(chat_id, message_id, text, kb(rows))
        else:
            await self.send(chat_id, text, kb(rows))

    async def alerts_menu(self, chat_id: int, message_id: int | None = None) -> None:
        T = await self._t()
        s = await self.a.store.get()
        text = f"{T['alerts']}: {await self._alerts_state()}"
        rows = [[(T["cam_alerts_on" if c.get("alerts") else "cam_alerts_off"].format(name=c["name"]), f"a:cam:{c['id']}")]
                for c in s.cameras.items if c.get("enabled", True)]
        rows.append([(T["mute1"], "mute:1"), (T["mute8"], "mute:8"), (T["resume"], "mute:0")])
        rows.append([(T["guard_on" if s.cameras.guard else "guard_off"], "guard")])
        rows.append([(T["security"], "sec"), (T["menu"], "menu")])
        if message_id:
            await self.edit(chat_id, message_id, text, kb(rows))
        else:
            await self.send(chat_id, text, kb(rows))

    async def favorites_menu(self, chat_id: int, message_id: int | None = None) -> None:
        T = await self._t()
        favs = await self.a.favorites.list(12) if self.a.favorites else []
        if not favs:
            text, rows = T["no_favorites"], []
        else:
            text = T["favorites"]
            rows = [[((f["title"] + (f" · {f['subtitle']}" if f.get("subtitle") else ""))[:60], f"fav:{f['id']}")] for f in favs]
        rows.append([(T["music"], "music"), (T["home"], "home")])
        await (self.edit(chat_id, message_id, text, kb(rows)) if message_id else self.send(chat_id, text, kb(rows)))

    async def timers_menu(self, chat_id: int, message_id: int | None = None, note: str = "") -> None:
        T = await self._t()
        device = await self._device()
        items = await self.a.timers.list(device) if device else []
        lines = [T["timers"]]
        rows: list[list[tuple[str, str]]] = []
        now = time.time()
        for t in items:
            label = f"«{t['label']}» " if t.get("label") else ""
            if t.get("kind") == "alarm":
                line = T["alarm_at"].format(label=label, t=await self._now_text(float(t["ends_at"])))
            else:
                left = max(0, int(float(t["ends_at"]) - now))
                m = f"{left // 3600} h {left % 3600 // 60} min" if left >= 3600 else f"{left // 60} min {left % 60} s"
                line = T["timer_left"].format(label=label, m=m)
            lines.append(f"· {line}")
            rows.append([(f"{T['cancel']}: {line}"[:60], f"tc:{t['id']}")])
        if not items:
            lines.append(T["no_timers"])
        if note:
            lines += ["", note]
        rows.append([("5 min", "ts:300"), ("10 min", "ts:600"), ("15 min", "ts:900"), ("30 min", "ts:1800")])
        rows.append([(T["new_alarm"], "ask:alarm"), (T["other_timer"], "ask:timer")])
        rows.append([(T["refresh"], "timers"), (T["menu"], "menu")])
        text = "\n".join(lines)
        await (self.edit(chat_id, message_id, text, kb(rows)) if message_id else self.send(chat_id, text, kb(rows)))

    async def skills_menu(self, chat_id: int, message_id: int | None = None) -> None:
        T = await self._t()
        skills = [x for x in (await self.a.skills.list() if self.a.skills else []) if x.get("enabled", True)]
        if not skills:
            text, rows = T["no_skills"], []
        else:
            text = T["skills_title"]
            rows = [[(x["name"][:60], f"sk:{x['id']}")] for x in skills[:20]]
        rows.append([(T["menu"], "menu")])
        await (self.edit(chat_id, message_id, text, kb(rows)) if message_id else self.send(chat_id, text, kb(rows)))

    async def night_menu(self, chat_id: int, message_id: int | None = None) -> None:
        T = await self._t()
        rows = [[(T["night_on"], "n:1"), (T["night_off"], "n:0")], [(T["home"], "home"), (T["menu"], "menu")]]
        await (self.edit(chat_id, message_id, T["night_title"], kb(rows)) if message_id else self.send(chat_id, T["night_title"], kb(rows)))

    async def set_away(self, chat_id: int, away: bool, message_id: int | None = None) -> None:
        T = await self._t()
        await self.a.store.update({"recording": {"away": away}})
        s = await self.a.store.get()
        note = T["away_set" if away else "away_unset"]
        if away and not s.recording.enabled:
            note += "\n" + T["rec_disabled"]
        if message_id:
            await self.menu(chat_id, message_id)
            await self.send(chat_id, note)
        else:
            await self.send(chat_id, note, self._menu_kb(T, away))

    async def _answer_prompt(self, chat_id: int, what: str, text: str) -> None:
        """The message after «Search and play», «New alarm»…: said to Nova in full words."""
        es = await self._lang() == "es"
        if what == "music":
            await self.ask_nova(chat_id, f"Pon {text}" if es else f"Play {text}")
        elif what == "alarm":
            await self.ask_nova(chat_id, f"Pon una alarma {text}" if es else f"Set an alarm {text}")
            await self.timers_menu(chat_id)
        elif what == "timer":
            await self.ask_nova(chat_id, f"Pon un temporizador de {text}" if es else f"Set a timer for {text}")
            await self.timers_menu(chat_id)
        elif what.startswith("skill:"):
            name = what[6:]
            await self.ask_nova(chat_id, f"Usa la skill «{name}»: {text}" if es else f"Use the skill «{name}»: {text}")
        else:
            await self.ask_nova(chat_id, text)

    # ---------------------------------------------------------------- buttons
    async def _on_button(self, q: dict[str, Any]) -> None:
        chat_id = int(q["message"]["chat"]["id"])
        mid = int(q["message"]["message_id"])
        is_photo = bool(q["message"].get("photo"))
        data = q.get("data", "")
        T = await self._t()
        lang = await self._lang()
        if not await self._allowed(chat_id):
            await self.call("answerCallbackQuery", {"callback_query_id": q["id"], "text": T["private"][:190], "show_alert": True})
            return
        toast = ""
        try:
            head, _, rest = data.partition(":")
            # Buttons under a photo answer in a new message (a photo can't become a menu).
            target = None if is_photo else mid
            if head == "menu":
                await self.menu(chat_id, target)
            elif head == "sec":
                await self.security_menu(chat_id, target)
            elif head == "home":
                await self.home_menu(chat_id, target)
            elif head == "asst":
                await self.assistant_menu(chat_id, target)
            elif head == "away":
                cur = (await self.a.store.get()).recording.away
                away = (not cur) if rest == "t" else rest == "1"
                if rest == "t":
                    await self.a.store.update({"recording": {"away": away}})
                    await self.security_menu(chat_id, target)
                    toast = T["away_set" if away else "away_unset"]
                else:
                    await self.set_away(chat_id, away, target)
            elif head == "rect":
                s0 = await self.a.store.get()
                await self.a.store.update({"recording": {"enabled": not s0.recording.enabled}})
                await (self.recordings_menu(chat_id, target) if rest == "recs" else self.security_menu(chat_id, target))
            elif head == "recs":
                await self.recordings_menu(chat_id, target, int(rest or 0))
            elif head == "rv":
                await self.call("answerCallbackQuery", {"callback_query_id": q["id"]})
                await self.recording_view(chat_id, rest)
                return
            elif head in ("rc", "rf"):
                m = self.a.recorder.get(rest)
                if not m:
                    toast = T["rec_gone"]
                else:
                    await self.call("answerCallbackQuery", {"callback_query_id": q["id"], "text": T["rec_sending"]})
                    await self.call("sendChatAction", {"chat_id": chat_id, "action": "upload_video"})
                    caption = f"{m['camera']} · {await self._when(m['start'])}"
                    path = self.a.recorder.video(rest)
                    if head == "rf" and path and path.stat().st_size < 48 * 1024**2:
                        await self.send_video(chat_id, path.read_bytes(), caption, f"{rest}.mp4", document=True)
                    elif head == "rf":
                        await self.send_video(chat_id, await self.a.recorder.clip(rest, 0, m["duration"]), caption, f"{rest}.mp4", document=True)
                    else:
                        await self.send_video(chat_id, await self.a.recorder.clip(rest), caption)
                    return
            elif head == "rd":
                await self.call("answerCallbackQuery", {"callback_query_id": q["id"]})
                await self.send(chat_id, T["rec_delete"] + "?", kb([[(T["rec_confirm"], f"rdy:{rest}"), (T["cancel"], "recs")]]))
                return
            elif head == "rdy":
                ok = self.a.recorder.delete(rest)
                await self.recordings_menu(chat_id, target)
                toast = T["rec_deleted"] if ok else T["rec_gone"]
            elif head == "cams":
                await self.cameras_menu(chat_id, target)
            elif head == "cam":
                await self.call("answerCallbackQuery", {"callback_query_id": q["id"]})
                await self.camera_photo(chat_id, rest, mid if is_photo else None)
                return
            elif head == "look":
                await self.call("answerCallbackQuery", {"callback_query_id": q["id"], "text": T["thinking"]})
                await self.call("sendChatAction", {"chat_id": chat_id, "action": "typing"})
                out = await self.a.cameras_look(rest, None, lang)
                await self.send(chat_id, out.get("description") or out.get("error") or T["seen_none"])
                return
            elif head == "ptz":
                cid, _, direction = rest.partition(":")
                await self.a.cameras.move(cid, direction, 0.6)
                await asyncio.sleep(0.8)
                await self.camera_photo(chat_id, cid, mid)
            elif head == "lights":
                await self.lights_menu(chat_id, target)
            elif head == "l":
                await self._lights_button(rest, lang)
                await self.lights_menu(chat_id, target)
            elif head == "music":
                await self.music_menu(chat_id, target)
            elif head == "m":
                device = await self._music_device()
                if rest.startswith("vol:"):
                    out = await self.a.run_tool(device, "set_volume", {"change": int(rest[4:])}, lang)
                else:
                    out = await self.a.run_tool(device, "media_control", {"action": rest}, lang)
                if not out.get("ok", True):
                    toast = str(out.get("error", ""))[:190]
                await asyncio.sleep(0.6)
                await self.music_menu(chat_id, target)
            elif head == "alerts":
                await self.alerts_menu(chat_id, target)
            elif head == "favs":
                await self.favorites_menu(chat_id, target)
            elif head == "fav":
                fav = next((f for f in (await self.a.favorites.list(200)) if str(f["id"]) == rest), None)
                if fav:
                    meta = {k: fav[k] for k in ("title", "subtitle", "artwork") if fav.get(k)}
                    meta["id"] = fav["uri"]
                    await self.a.media.play(await self._device(), fav["provider"], uri=fav["uri"], meta=meta)
                    await asyncio.sleep(1.0)
                await self.music_menu(chat_id, target)
            elif head == "ask":
                self._waiting[chat_id] = (rest, time.time() + 300)
                await self.call("answerCallbackQuery", {"callback_query_id": q["id"]})
                await self.send(chat_id, T[f"ask_{rest}"])
                return
            elif head == "timers":
                await self.timers_menu(chat_id, target)
            elif head == "ts":
                out = await self.a.run_tool(await self._device(), "set_timer", {"seconds": int(rest)}, lang)
                if not out.get("ok", True):
                    toast = str(out.get("error", ""))[:190]
                await self.timers_menu(chat_id, target)
            elif head == "tc":
                device = await self._device()
                await self.a.timers.cancel(rest)
                with contextlib.suppress(Exception):
                    await self.a.hub.to_displays(device, {"type": "timers", "timers": await self.a.timers.list(device)})
                await self.timers_menu(chat_id, target, T["canceled"])
            elif head == "skills":
                await self.skills_menu(chat_id, target)
            elif head == "sk":
                skill = await self.a.skills.get(rest) if self.a.skills else None
                if skill:
                    self._waiting[chat_id] = (f"skill:{skill['name']}", time.time() + 300)
                    await self.call("answerCallbackQuery", {"callback_query_id": q["id"]})
                    await self.send(chat_id, T["ask_skill"].format(name=skill["name"]), kb([[(T["run"], f"skr:{rest}")]]))
                    return
            elif head == "skr":
                skill = await self.a.skills.get(rest) if self.a.skills else None
                self._waiting.pop(chat_id, None)
                await self.call("answerCallbackQuery", {"callback_query_id": q["id"], "text": T["thinking"]})
                if skill:
                    await self.ask_nova(chat_id, f"Usa la skill «{skill['name']}»" if lang == "es" else f"Use the skill «{skill['name']}»")
                return
            elif head == "weather":
                await self.call("answerCallbackQuery", {"callback_query_id": q["id"], "text": T["thinking"]})
                await self.ask_nova(chat_id, "¿Cómo está el clima hoy y cómo estará mañana?" if lang == "es" else "What's the weather today and tomorrow?")
                return
            elif head == "night":
                await self.night_menu(chat_id, target)
            elif head == "n":
                out = await self.a.run_tool(await self._device(), "night_mode", {"on": rest == "1"}, lang)
                if not out.get("ok", True):
                    toast = str(out.get("error", ""))[:190]
                await self.menu(chat_id, target)
            elif head == "a":
                cid = rest.partition(":")[2]
                items = await self.a.cameras.items()
                for c in items:
                    if c["id"] == cid:
                        c["alerts"] = not c.get("alerts")
                        c.setdefault("alert_labels", ["person"])
                await self.a.store.update({"cameras": {"items": items}})
                await self.alerts_menu(chat_id, target)
            elif head == "guard":
                s = await self.a.store.get()
                await self.a.store.update({"cameras": {"guard": not s.cameras.guard}})
                if s.cameras.guard:
                    await self.a.camera_alerts.stop_police_lights()
                await (self.security_menu(chat_id, target) if rest == "sec" else self.alerts_menu(chat_id, target))
            elif head == "mute":
                hours = int(rest or 0)
                await self.a.store.update({"cameras": {"alerts_muted_until": time.time() + hours * 3600 if hours else 0}})
                await self.alerts_menu(chat_id, target)
        except (CameraError, LightsError, TelegramError) as e:
            toast = str(e)[:190]
        except Exception as e:  # noqa: BLE001
            log.warning("telegram button %s: %s", data, e)
            toast = T["error"].format(e=type(e).__name__)
        with contextlib.suppress(TelegramError):
            await self.call("answerCallbackQuery", {"callback_query_id": q["id"], **({"text": toast, "show_alert": True} if toast else {})})

    async def _lights_button(self, rest: str, lang: str) -> None:
        lights = self.a.lights
        kind, _, value = rest.partition(":")
        if kind == "on":
            state = await lights.change({"power": True}, lang)
        elif kind == "off":
            state = await lights.change({"power": False}, lang)
        elif kind == "b":
            state = await lights.change({"brightness": int(value), "power": True}, lang)
        elif kind == "c":
            state = await lights.change({"color": value}, lang)
        elif kind == "s":
            state = await lights.change({"scene": value}, lang)
        else:
            return
        with contextlib.suppress(Exception):
            await self.a.lights_changed(state if isinstance(state, dict) else {})
