export type Lang = "en" | "es";

export interface Settings {
  general: {
    assistant_name: string;
    language: Lang;
    timezone: string;
    clock_format: "12h" | "24h";
    temperature_unit: "celsius" | "fahrenheit";
    weather_location_name: string;
    weather_latitude: number | null;
    weather_longitude: number | null;
    inactivity_timeout_s: number;
    calendar_ics_url: string;
  };
  appearance: {
    theme: "light" | "dark" | "auto";
    glass_intensity: number;
    background_blur: number;
    glass_transparency: number;
    wallpaper: string;
    wallpaper_rotate_minutes: number;
    clock_style: "classic" | "thin" | "rounded" | "stacked";
    show_weather: boolean;
    show_date: boolean;
    show_events: boolean;
    show_device_status: boolean;
    lite_mode: boolean;
    night_mode: "off" | "auto" | "on";
    night_start: string;
    night_end: string;
    night_mic_off: boolean;
    night_lights_off?: boolean;
    night_override: "" | "on" | "off";
    night_override_at: string;
    visualizer: boolean;
  };
  audio: { default_volume: number; ducking_enabled: boolean; ducking_level: number; activation_sound: boolean };
  voice: {
    wake_words: string[];
    custom_wake_word_models: string[];
    wake_sensitivity: number;
    display_wake_word: boolean;
    follow_up: boolean;
    wake_name: string;
    wake_verify: boolean;
    end_silence_ms: number;
    user_title: string;
    stt_model: string;
    tts_provider: "elevenlabs" | "fishaudio" | "gemini" | "nvidia" | "piper";
    elevenlabs_voice_en: string;
    elevenlabs_voice_es: string;
    elevenlabs_voice_id: string;
    elevenlabs_model: string;
    elevenlabs_stability: number;
    elevenlabs_similarity: number;
    fish_voice_en: string;
    fish_voice_es: string;
    fish_model: string;
    gemini_voice_en: string;
    gemini_voice_es: string;
    gemini_tts_model: string;
    nvidia_voice_en: string;
    nvidia_voice_es: string;
    voice_names: Record<string, string>;
    tts_voice_en: string;
    tts_voice_es: string;
    tts_speed: number;
    ollama_url: string;
    ollama_model: string;
    response_style: "brief" | "normal";
    system_prompt: string;
    openai_model: string;
    llm_provider: "auto" | "codex" | "openai" | "ollama" | "meta" | "omniroute" | "nvidia" | "gemini" | "chatgpt";
    omniroute_url: string;
    omniroute_model: string;
    meta_model: string;
    meta_reasoning: "minimal" | "low" | "medium" | "high";
    stt_provider: "auto" | "codex" | "openai" | "whisper" | "meta" | "nvidia" | "gemini";
    nvidia_model: string;
    gemini_model: string;
    gemini_reasoning: "minimal" | "low" | "medium" | "high";
    conversation_mode: "live" | "classic";
    live_model: string;
    chatgpt_model: string;
    chatgpt_reasoning: "none" | "minimal" | "low" | "medium";
  };
  media: {
    default_music_provider: "spotify" | "youtube" | "local" | "radio";
    youtube_mode: "embed" | "direct" | "native";
    spotify_device_name: string;
  };
  lights?: {
    url: string;
  };
  cameras?: {
    items: CameraItem[];
    min_score?: number;
    alert_cooldown_s?: number;
    alerts_muted_until?: number;
    guard?: boolean;
    guard_message?: string;
    guard_repeat_s?: number;
    guard_lights?: boolean;
  };
  recording?: {
    enabled: boolean;
    always: boolean;
    when_guard: boolean;
    when_away: boolean;
    when_schedule: boolean;
    schedule_from: string;
    schedule_to: string;
    schedule_days: number[];
    away: boolean;
    keep: "events" | "all";
    motion: boolean;
    days: number;
    max_gb: number;
    quality: "high" | "low";
  };
  telegram?: {
    enabled: boolean;
    chats: { id: number; name: string }[];
    device_id: string;
    alerts: boolean;
    language: "es" | "en";
    ai?: "gpt" | "nova";
  };
}

/** An IP camera (Admin > Cameras). Its user and password stay on the server. */
export interface CameraItem {
  id: string;
  name: string;
  room: string;
  protocol: "onvif" | "rtsp" | "http";
  host: string;
  model: string;
  streams: { label: string; uri: string; width: number; height: number; token?: string }[];
  ptz: boolean;
  audio: boolean;
  enabled: boolean;
  quality: "auto" | "low" | "high";
  http_kind?: string;
  /** Watched by the server: an alert when one of alert_labels appears. */
  alerts?: boolean;
  alert_labels?: string[];
  /** Admin only. */
  username?: string;
  has_password?: boolean;
  error?: string;
}

export interface DeviceConfig {
  volume: number;
  mic_enabled: boolean;
  /** Hand gestures with the device's camera. */
  gestures?: boolean;
  gesture_cursor?: "hand" | "pointer" | "both";
  gesture_anchor?: "index" | "palm";
  /** Open hand held this long (ms) to play / pause. */
  gesture_hold_ms?: number;
  input_device: string | null;
  output_device: string | null;
  brightness: number | null;
  wallpaper: string | null;
}

export interface Device {
  id: string;
  name: string;
  room: string;
  config: DeviceConfig;
  online: boolean;
  agent_online: boolean;
  displays: number;
  last_seen: number | null;
  capabilities: Record<string, boolean>;
}

export interface SpotifyTrack {
  uri: string;
  name: string;
  artists: string[];
  album: string;
  duration_ms: number;
  artwork: string | null;
  kind: string;
}

export interface SpotifyState {
  device_name?: string;
  status: "disconnected" | "idle" | "loading" | "playing" | "paused" | "unavailable";
  connected: boolean;
  user?: string | null;
  client_name?: string | null;
  track?: SpotifyTrack | null;
  position_ms?: number;
  position_ts?: number;
  volume?: number;
  shuffle?: boolean;
  repeat?: "off" | "context" | "track";
  error?: string | null;
}

export interface BrowserPlayerState {
  provider: "youtube" | "radio" | "local";
  status: "loading" | "playing" | "paused" | "ended" | "error";
  title?: string;
  subtitle?: string;
  artwork?: string | null;
  position_ms?: number;
  position_ts?: number;
  duration_ms?: number;
  volume?: number;
  queue?: MediaItem[];
  error?: string;
  /** What to load again after a reload (kept by the server for resume). */
  uri?: string;
  mode?: "embed" | "direct";
  item_id?: string;
}

export interface MpvState {
  provider: "youtube";
  status: "loading" | "playing" | "paused";
  title?: string;
  channel?: string;
  artwork?: string | null;
  position_ms: number;
  position_ts: number;
  duration_ms: number;
  volume: number;
}

export interface MediaSnapshot {
  active: "spotify" | "youtube" | "radio" | "local" | "mpv" | null;
  spotify: SpotifyState | null;
  browser: BrowserPlayerState | null;
  mpv: MpvState | null;
  agent_online: boolean;
  capabilities: Record<string, boolean>;
}

export type AssistantPhase = "idle" | "listening" | "processing" | "speaking" | "responded" | "error";

export interface AssistantState {
  state: AssistantPhase;
  transcript?: string;
  reply?: string;
  message?: string;
  audio_url?: string;
  ts?: number;
}

export interface Timer {
  id: string;
  device_id: string;
  label: string;
  duration_s: number;
  ends_at: number;
  created_at: number;
  kind?: "timer" | "alarm";
}

export interface MediaItem {
  provider: "spotify" | "youtube" | "radio" | "local";
  kind: string;
  id?: string;
  uri: string;
  title: string;
  subtitle?: string;
  artwork?: string | null;
  duration_s?: number | null;
  live?: boolean;
}

export interface PlaylistSummary {
  id: number;
  name: string;
  count: number;
  artwork: (string | null)[];
  created_at: number;
  updated_at: number;
}

export interface Weather {
  temperature: number;
  apparent: number;
  humidity: number;
  wind: number;
  code: number;
  condition: string;
  description: string;
  is_day: boolean;
  unit: string;
  location: string;
  today: { max: number; min: number; sunrise: string; sunset: string; precipitation: number | null };
  forecast: { date: string; max: number; min: number; condition: string }[];
  hourly: { time: string; temperature: number; condition: string }[];
}

export interface VideoWallpaper {
  id: string;
  title: string;
  source: string;
  duration?: number | null;
  status: "ready" | "downloading" | "processing" | "error";
  error?: string | null;
  url?: string;
  thumb?: string;
}

export interface CommonsWallpaper {
  id: string;
  collection: string;
  title: string;
  author: string;
  license: string;
  license_url: string;
  source_url: string;
  url: string;
  blur?: string;
  width: number;
  height: number;
}

export interface CalendarEvent {
  title: string;
  start: string;
  all_day: boolean;
  location: string | null;
}

export interface KioskStatus {
  locked?: boolean;
  lock_mode?: "locked" | "pinned" | "none";
  device_owner?: boolean;
  default_home?: boolean;
  battery?: number;
  charging?: boolean;
  ip?: string;
  server_url?: string;
  app_version?: string;
  app_version_code?: number;
  model?: string;
  android?: string;
  webview?: string;
  screen_on?: boolean;
  error?: string;
  seen_at?: number;
}

export interface Kiosk {
  id: string;
  name: string;
  approved: boolean;
  locked: boolean;
  brightness: number | null;
  device_id: string | null;
  device_name: string | null;
  info: { model?: string; android?: string; app_version?: string; ip?: string };
  status: KioskStatus;
  online: boolean;
  last_seen: number | null;
  created_at: number;
}

export interface KioskSettings {
  auto_approve: boolean;
  lock_on_enroll: boolean;
  default_device_id: string | null;
  unlock_pin_set: boolean;
}

/** Full-screen reading of a skill ("reading" display mode): lit word by word as the assistant reads it. */
export interface ReadingPanel {
  kind: "reading";
  id: string;
  title: string;
  subtitle: string;
  reference: string;
  text: string;
  sections: { label: string; text: string }[];
}

export type Point = [number, number]; // [ms, value]

/** Market View: a price with its chart, by voice ("¿cómo está Bitcoin?") or a tap on a range. */
export interface MarketPanel {
  kind: "market";
  id: string;
  key: string;
  market: "crypto" | "cuba" | "forex";
  code: string;
  quote: string;
  name: string;
  pair: string;
  symbol: string;
  price: number;
  change_abs: number | null;
  change_pct: number | null;
  range: string;
  ranges: string[];
  series: Point[];
  yesterday: { t: number; v: number } | null;
  stats: { label: string; value: number | string; format: "price" | "compact" | "text" }[];
  source: string;
  source_label?: string | null;
  updated?: string | null;
  trend: { direction?: "up" | "down" | "flat"; change_pct?: number; volatility_pct?: number };
  highlights: { t: number; v: number; label: string }[];
  focus: "" | "yesterday" | "trend";
  lang: Lang;
  query: { asset: string; quote?: string | null; compare?: string | null; market?: string | null; date?: string | null };
  /** A past day asked about ("¿cuánto valía el 15 de diciembre?"), marked on the chart. */
  point?: { t: number; v: number; label: string; date: string };
  compare?: {
    code: string;
    name: string;
    pair: string;
    price: number;
    change_pct: number | null;
    series: Point[];
    same_scale: boolean;
    yesterday: { t: number; v: number } | null;
  };
  banks?: Record<string, { compra: number; venta: number }>;
}

/** Live cameras: a grid of them, or one full screen ("muéstrame la cámara de la sala"). */
export interface CameraPanel {
  kind: "camera";
  cameras: string[];
  focus: string | null;
}

export type Panel = ReadingPanel | MarketPanel | CameraPanel;
