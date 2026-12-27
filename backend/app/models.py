"""Shared pydantic models: settings schema and API payloads."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class GeneralSettings(BaseModel):
    assistant_name: str = "Lumi"
    language: Literal["en", "es"] = "en"
    timezone: str = ""  # empty = use the display's local timezone
    clock_format: Literal["12h", "24h"] = "24h"
    temperature_unit: Literal["celsius", "fahrenheit"] = "celsius"
    weather_location_name: str = ""
    weather_latitude: float | None = None
    weather_longitude: float | None = None
    inactivity_timeout_s: int = Field(default=20, ge=5, le=600)
    calendar_ics_url: str = ""


class AppearanceSettings(BaseModel):
    theme: Literal["light", "dark", "auto"] = "dark"
    glass_intensity: float = Field(default=0.7, ge=0, le=1)
    background_blur: int = Field(default=44, ge=0, le=80)  # blur seen through glass cards and buttons
    glass_transparency: float = Field(default=0.0, ge=0, le=0.6)  # optional tint over the blur; 0 = pure frosted glass
    # "commons:<collection>" (Wikimedia Commons featured pictures), "gradient:<id>",
    # "custom:<id>" (uploaded), "video:<id>" (a silent loop), "videos" (every video in turn),
    # "time-of-day" or "weather".
    wallpaper: str = "commons:nature"
    wallpaper_rotate_minutes: int = Field(default=30, ge=0, le=1440)
    clock_style: Literal["classic", "thin", "rounded", "stacked"] = "thin"
    show_weather: bool = True
    show_date: bool = True
    show_events: bool = True
    show_device_status: bool = True
    lite_mode: bool = False
    night_mode: Literal["off", "auto", "on"] = "auto"
    night_start: str = "22:30"
    night_end: str = "06:30"
    night_mic_off: bool = True  # at night the display sleeps: no wake word (a tap still talks)
    night_lights_off: bool = False  # turning night mode on (button, gesture, voice) also turns the lights off
    # Asked by voice ("activa el modo noche" / "desactívalo"): on or off until the next scheduled change
    # (night_end / night_start), which each display works out on its own clock, the user's local time.
    night_override: Literal["", "on", "off"] = ""
    night_override_at: str = ""  # when it was asked (UTC ISO instant)
    visualizer: bool = True  # sound waves on the player and mini player


class AudioSettings(BaseModel):
    default_volume: int = Field(default=50, ge=0, le=100)
    ducking_enabled: bool = True
    ducking_level: int = Field(default=20, ge=0, le=100)
    activation_sound: bool = True


class VoiceSettings(BaseModel):
    wake_words: list[str] = ["hey_jarvis"]
    # Wake by any name you choose (e.g. "Lumi"): short bursts of speech are checked by the local
    # voice engine. Empty = only the built-in wake words above.
    wake_name: str = Field("", max_length=40)
    # Confirm built-in wake word detections with the voice engine (no false wakes from clicks or TV).
    wake_verify: bool = True
    custom_wake_word_models: list[str] = []
    wake_sensitivity: float = Field(default=0.5, ge=0.05, le=0.95)
    display_wake_word: bool = True  # displays without an agent (iPad, tablets) listen in the browser
    end_silence_ms: int = Field(1300, ge=600, le=4000)  # silence that ends a spoken command (longer = more patient)
    follow_up: bool = True  # after a reply, listen a few seconds more so you can continue without the wake word
    user_title: str = Field(default="", max_length=40)  # how the assistant addresses you, e.g. "señor"
    stt_model: str = "small"
    tts_provider: Literal["elevenlabs", "fishaudio", "gemini", "nvidia", "piper"] = "elevenlabs"
    # Replies are spoken with the voice of the language they are in (what you spoke).
    elevenlabs_voice_en: str = ""  # empty = elevenlabs_voice_id, else a British male voice on the account
    elevenlabs_voice_es: str = ""  # empty = a Spanish-speaking voice, else the English one
    elevenlabs_voice_id: str = ""  # legacy single voice
    elevenlabs_model: str = "eleven_flash_v2_5"
    elevenlabs_stability: float = Field(default=0.5, ge=0, le=1)
    elevenlabs_similarity: float = Field(default=0.75, ge=0, le=1)
    fish_voice_en: str = ""  # Fish Audio voice model id; empty = Fish Audio's default voice
    fish_voice_es: str = ""
    fish_model: str = "s3-pro"  # "model" header: s3-pro, s3-pro-free, s2.1-pro, drama-3
    voice_names: dict[str, str] = {}  # voice id -> display name, for the admin UI
    tts_voice_en: str = "en_US-lessac-medium"
    tts_voice_es: str = "es_ES-davefx-medium"
    tts_speed: float = Field(default=1.0, ge=0.5, le=2.0)
    ollama_url: str = ""  # empty = LUMI_OLLAMA_URL
    ollama_model: str = ""  # empty = LUMI_OLLAMA_MODEL
    response_style: Literal["brief", "normal"] = "brief"
    # Editable personality ("soul") injected into the system prompt. Empty = the bundled
    # SOUL.md default. The operational rules (tools, language, brevity) are always added
    # on top of this, so editing it can't break tool calling.
    system_prompt: str = Field(default="", max_length=4000)
    gemini_voice_en: str = ""  # Gemini prebuilt voice (Charon, Kore, ...); empty = Charon
    gemini_voice_es: str = ""
    gemini_tts_model: str = ""  # empty = gemini-3.8-flash-lite-tts
    nvidia_voice_en: str = ""  # Magpie speaker (Leo, Aria, Diego…); empty = Leo
    nvidia_voice_es: str = ""  # empty = Diego
    # Assistant brain and speech recognition. Cloud providers need their API key
    # (Admin > Integrations); without one Lumi uses Ollama / Whisper.
    openai_model: str = "gpt-5"
    llm_provider: Literal["auto", "codex", "openai", "ollama", "meta", "omniroute", "nvidia", "gemini", "chatgpt"] = "ollama"
    meta_model: str = "muse-spark-1.3"
    meta_reasoning: Literal["minimal", "low", "medium", "high"] = "low"
    stt_provider: Literal["auto", "codex", "openai", "whisper", "meta", "nvidia", "gemini"] = "whisper"
    nvidia_model: str = ""  # build.nvidia.com chat model; empty = the fastest measured
    gemini_model: str = ""  # Gemini chat model; empty = gemini-3.5-flash-lite
    # "live": spoken conversation streamed with Gemini Live (fast, interruptible; needs the Gemini key).
    # "classic": record -> transcribe -> think -> speak with the providers chosen above.
    conversation_mode: Literal["live", "classic"] = "live"
    live_model: str = ""  # Gemini Live model; empty = gemini-4-live
    gemini_reasoning: Literal["minimal", "low", "medium", "high"] = "low"  # Gemini thinking level
    chatgpt_model: str = ""  # model on the signed-in ChatGPT plan; empty = the fastest-looking listed one
    chatgpt_reasoning: Literal["none", "minimal", "low", "medium"] = "low"
    # OmniRoute (or any OpenAI-compatible gateway): base URL ending in /v1. The key is
    # stored encrypted (Admin > Integrations). Empty model = the best Claude model offered.
    omniroute_url: str = ""
    omniroute_model: str = ""


class MediaSettings(BaseModel):
    default_music_provider: Literal["spotify", "youtube", "local", "radio"] = "spotify"
    # embed: official player, switching to "direct" when YouTube blocks the video;
    # direct: always streamed through Lumi (needed on LAN addresses); native: mpv on the device.
    youtube_mode: Literal["embed", "direct", "native"] = "embed"
    spotify_device_name: str = "Lumi"


class LightsSettings(BaseModel):
    # LED Lights API (a phone beside the strip serves it): its address; the key is stored encrypted.
    url: str = ""


class CamerasSettings(BaseModel):
    # IP cameras (Admin > Cameras): name, room, protocol and stream addresses without credentials.
    # Each camera's user and password are stored encrypted (secret "camera:<id>").
    items: list[dict[str, Any]] = []
    # Object detection: how sure it must be, and alerts (per camera: "alerts" on/off and "alert_labels").
    min_score: float = Field(default=0.55, ge=0.3, le=0.95)
    alert_cooldown_s: int = Field(default=120, ge=10, le=3600)  # one alert per camera this often at most
    alerts_muted_until: float = 0  # epoch seconds: alerts paused until then (Telegram "silenciar 1 h")
    # Anti-intruder mode: a person on any camera makes every display warn them out loud, in English.
    guard: bool = False
    guard_message: str = ""  # empty: Lumi's own warnings, varied
    guard_repeat_s: int = Field(default=20, ge=8, le=600)  # warn again this often while they stay
    guard_lights: bool = True  # and the house lights flash red and blue, like a police car


class TelegramSettings(BaseModel):
    # A Telegram bot (its token is stored encrypted): camera alerts with a photo, and control of
    # the house (lights, music, cameras, anything said to Nova) from the linked chats only.
    enabled: bool = False
    chats: list[dict[str, Any]] = []  # {"id": chat id, "name": who}
    device_id: str = ""  # the display the bot acts on (empty: the first one)
    alerts: bool = True
    language: Literal["es", "en"] = "es"
    # Who answers what is written to the bot: GPT (the linked ChatGPT account) when it can, or Nova's usual brain.
    ai: Literal["gpt", "nova"] = "gpt"


class RecordingSettings(BaseModel):
    # Camera recordings on the server (Admin > Recordings): 5-minute pieces, kept when something happened.
    enabled: bool = False
    always: bool = False  # record all the time (still only keeping what matters, unless keep = "all")
    when_guard: bool = True  # while anti-intruder mode is on
    when_away: bool = True  # while nobody is home ("salí de casa")
    when_schedule: bool = False  # between two hours
    schedule_from: str = "22:00"
    schedule_to: str = "06:00"
    schedule_days: list[int] = []  # 0 = Monday; empty = every day
    away: bool = False  # nobody is home now
    keep: Literal["events", "all"] = "events"  # events: only pieces with something in them (and the ones around)
    motion: bool = True  # unusual motion counts as something, not only people, vehicles and animals
    days: int = Field(default=7, ge=1, le=365)
    max_gb: float = Field(default=100, ge=1, le=4000)
    quality: Literal["high", "low"] = "high"


class Settings(BaseModel):
    general: GeneralSettings = GeneralSettings()
    appearance: AppearanceSettings = AppearanceSettings()
    audio: AudioSettings = AudioSettings()
    voice: VoiceSettings = VoiceSettings()
    media: MediaSettings = MediaSettings()
    lights: LightsSettings = LightsSettings()
    cameras: CamerasSettings = CamerasSettings()
    telegram: TelegramSettings = TelegramSettings()
    recording: RecordingSettings = RecordingSettings()


SETTINGS_SECTIONS = tuple(Settings.model_fields.keys())


class DeviceConfig(BaseModel):
    volume: int = Field(default=50, ge=0, le=100)
    mic_enabled: bool = True
    gestures: bool = False  # hand gestures with the display's camera (cursor, scroll, media)
    gesture_cursor: Literal["hand", "pointer", "both"] = "hand"  # a holographic hand, a ring pointer, or both
    gesture_anchor: Literal["index", "palm"] = "index"
    gesture_hold_ms: int = Field(default=2000, ge=800, le=5000)  # open hand held this long: play / pause  # the pointer at the index fingertip, or the middle of the hand
    input_device: str | None = None
    output_device: str | None = None
    brightness: int | None = Field(default=None, ge=0, le=100)
    wallpaper: str | None = None  # per-device override


class DeviceOut(BaseModel):
    id: str
    name: str
    room: str
    config: DeviceConfig
    online: bool
    agent_online: bool
    displays: int
    last_seen: float | None
    capabilities: dict = {}


class DeviceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    room: str = Field(default="", max_length=64)


class DeviceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    room: str | None = Field(default=None, max_length=64)
    config: DeviceConfig | None = None


MediaAction = Literal[
    "play", "pause", "toggle", "next", "previous", "stop", "seek", "volume", "shuffle", "repeat"
]


class MediaCommand(BaseModel):
    action: MediaAction
    value: float | int | bool | str | None = None


class PlayRequest(BaseModel):
    provider: Literal["spotify", "youtube", "radio", "local"]
    # Provider-specific identifiers
    uri: str | None = None  # spotify uri, youtube id, radio stream url, local track id
    context_uri: str | None = None
    title: str | None = None
    subtitle: str | None = None
    artwork: str | None = None
    query: str | None = None  # resolve via search when no uri


class TextCommand(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    speak: bool = True
