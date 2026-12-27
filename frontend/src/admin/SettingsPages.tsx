import { AlertCircle, Film, ImagePlus, Loader2, MapPin, Shuffle, Trash2, Youtube } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { adminApi, authedUrl } from "@/lib/api";
import type { CommonsWallpaper, VideoWallpaper } from "@/lib/types";
import { cn } from "@/lib/utils";

import { Group, Notice, Page, Row, SelectRow, SliderRow, ToggleRow, useSettings } from "./common";

export function GeneralPage() {
  const { settings, update } = useSettings();
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<{ name: string; admin: string; country: string; latitude: number; longitude: number; timezone?: string }[]>([]);
  const [searching, setSearching] = useState(false);
  if (!settings) return null;
  const g = settings.general;
  const zones = (Intl as any).supportedValuesOf?.("timeZone") as string[] | undefined;

  const geocode = async (e: React.FormEvent) => {
    e.preventDefault();
    setSearching(true);
    try {
      setResults(await adminApi.get(`/api/admin/geocode?q=${encodeURIComponent(query)}`));
    } finally {
      setSearching(false);
    }
  };

  return (
    <Page title="General" description="Identity, language, time and location.">
      <Group>
        <Row label="Assistant name" htmlFor="assistant-name">
          <Input id="assistant-name" value={g.assistant_name} onChange={(e) => update("general", { assistant_name: e.target.value })} />
        </Row>
        <SelectRow label="Language" value={g.language} options={[{ value: "en", label: "English" }, { value: "es", label: "Español" }]} onChange={(v) => update("general", { language: v })} />
        <SelectRow label="Clock format" value={g.clock_format} options={[{ value: "24h", label: "24-hour" }, { value: "12h", label: "12-hour" }]} onChange={(v) => update("general", { clock_format: v })} />
        <Row label="Time zone" hint="Leave empty to use each display's own time zone.">
          <Input list="tz-list" value={g.timezone} placeholder="Automatic" onChange={(e) => update("general", { timezone: e.target.value })} />
          <datalist id="tz-list">{zones?.map((z) => <option key={z} value={z} />)}</datalist>
        </Row>
        <SliderRow label="Return to ambient after" value={g.inactivity_timeout_s} min={5} max={300} step={5} format={(v) => `${v} seconds of inactivity`} onChange={(v) => update("general", { inactivity_timeout_s: v })} />
      </Group>

      <Group title="Weather" footer="Weather data from Open-Meteo (no API key, no account).">
        <Row label="Location" hint={g.weather_location_name || "Not set"} stack>
          <form onSubmit={geocode} className="flex gap-2">
            <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search a city" aria-label="Search a city" />
            <Button type="submit" variant="secondary" disabled={query.length < 2 || searching}>
              {searching ? <Loader2 className="animate-spin" /> : <MapPin />} Find
            </Button>
          </form>
          {results.length > 0 && (
            <ul className="mt-2 divide-y rounded-xl border">
              {results.map((r) => (
                <li key={`${r.latitude},${r.longitude}`}>
                  <button
                    type="button"
                    className="w-full px-3 py-2.5 text-left text-sm hover:bg-accent"
                    onClick={() => {
                      update("general", { weather_location_name: r.name, weather_latitude: r.latitude, weather_longitude: r.longitude });
                      setResults([]);
                      setQuery("");
                    }}
                  >
                    <b>{r.name}</b> <span className="text-muted-foreground">{[r.admin, r.country].filter(Boolean).join(", ")}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Row>
        <SelectRow label="Temperature" value={g.temperature_unit} options={[{ value: "celsius", label: "Celsius (°C)" }, { value: "fahrenheit", label: "Fahrenheit (°F)" }]} onChange={(v) => update("general", { temperature_unit: v })} />
      </Group>

      <Group title="Calendar" footer="Any ICS/iCal URL: Nextcloud, Radicale, Fastmail, or a Google Calendar secret address. Fetched by your server only.">
        <Row label="ICS URL" stack>
          <Input type="url" value={g.calendar_ics_url} placeholder="https://…/calendar.ics" onChange={(e) => update("general", { calendar_ics_url: e.target.value })} />
        </Row>
      </Group>
    </Page>
  );
}

const BUILTIN = [
  { id: "weather", label: "Weather-reactive" },
  { id: "time-of-day", label: "Time of day" },
  { id: "gradient:blue", label: "Abstract blue" },
  { id: "gradient:aurora", label: "Animated aurora" },
  { id: "gradient:dark", label: "Dark ambient" },
  { id: "black", label: "Minimal black" },
];

/** Video wallpapers: YouTube links downloaded to the server, or uploaded files, played as silent loops. */
function VideoWallpapers({ selected, onSelect }: { selected: string; onSelect: (id: string) => void }) {
  const [videos, setVideos] = useState<VideoWallpaper[]>([]);
  const [link, setLink] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const load = () => adminApi.get<VideoWallpaper[]>("/api/wallpapers/videos").then(setVideos).catch((e) => setError(e.message));
  useEffect(() => {
    load();
  }, []);
  const pending = videos.some((v) => v.status === "downloading" || v.status === "processing");
  useEffect(() => {
    if (!pending) return;
    const id = window.setInterval(load, 3000);
    return () => clearInterval(id);
  }, [pending]);
  // A video that just finished becomes the wallpaper when it was the one asked for.
  const [want, setWant] = useState<string | null>(null);
  useEffect(() => {
    if (want && videos.some((v) => v.id === want && v.status === "ready")) {
      onSelect(`video:${want}`);
      setWant(null);
    }
  }, [videos, want]); // eslint-disable-line react-hooks/exhaustive-deps

  const add = async () => {
    if (!link.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const job = await adminApi.post<VideoWallpaper>("/api/admin/wallpapers/videos", { url: link.trim() });
      setLink("");
      setWant(job.id);
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const upload = async (file: File) => {
    setBusy(true);
    setError(null);
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await adminApi.post<VideoWallpaper>("/api/admin/wallpapers/videos/upload", form);
      await load();
      onSelect(`video:${res.id}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const remove = async (v: VideoWallpaper) => {
    await adminApi.del(`/api/admin/wallpapers/videos/${v.id}`).catch((e) => setError(e.message));
    if (selected === `video:${v.id}`) onSelect("commons:nature");
    load();
  };
  const ready = videos.filter((v) => v.status === "ready");

  return (
    <div className="border-t px-4 pb-4 pt-3">
      <div className="mb-1 flex items-center gap-2 text-sm font-medium">
        <Film className="h-4 w-4" /> Videos
      </div>
      <p className="mb-3 text-xs text-muted-foreground">
        Paste a YouTube link: the video is downloaded to the server and plays as a silent loop (videos longer than 10 minutes keep their first 10). You can also upload a video file.
      </p>
      <form
        className="mb-3 flex flex-wrap gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          add();
        }}
      >
        <Input value={link} onChange={(e) => setLink(e.target.value)} placeholder="https://youtu.be/..." className="min-w-0 flex-1" />
        <Button type="submit" disabled={busy || !link.trim()}>
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Youtube className="h-4 w-4" />}
          Add from YouTube
        </Button>
        <label className="inline-flex cursor-pointer items-center gap-2 rounded-md border px-3 text-sm hover:bg-accent">
          <Film className="h-4 w-4" /> Upload video
          <input type="file" accept="video/mp4,video/quicktime,video/webm" className="sr-only" onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
        </label>
      </form>
      {error && <p className="mb-3 text-sm text-destructive">{error}</p>}
      {videos.length > 0 && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
          {ready.length > 1 && (
            <button
              type="button"
              onClick={() => onSelect("videos")}
              aria-pressed={selected === "videos"}
              className={cn("relative flex aspect-video w-full flex-col items-center justify-center gap-1 overflow-hidden rounded-2xl border-2 bg-secondary text-sm font-medium transition", selected === "videos" ? "border-primary" : "border-transparent")}
            >
              <Shuffle className="h-6 w-6" />
              All videos in turn
            </button>
          )}
          {videos.map((v) => {
            const id = `video:${v.id}`;
            const isReady = v.status === "ready";
            return (
              <div key={v.id} className="relative">
                <button
                  type="button"
                  disabled={!isReady}
                  onClick={() => onSelect(id)}
                  aria-pressed={selected === id}
                  title={v.title}
                  className={cn("group relative aspect-video w-full overflow-hidden rounded-2xl border-2 bg-secondary text-left transition", selected === id ? "border-primary" : "border-transparent")}
                >
                  {isReady && v.thumb ? (
                    <img src={authedUrl(v.thumb, "admin")} alt="" loading="lazy" className="h-full w-full object-cover transition group-hover:scale-105" />
                  ) : (
                    <div className="grid h-full w-full place-items-center text-muted-foreground">
                      {v.status === "error" ? <AlertCircle className="h-6 w-6 text-destructive" /> : <Loader2 className="h-6 w-6 animate-spin" />}
                    </div>
                  )}
                  <span className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/75 to-transparent px-3 pb-2 pt-6 text-sm font-medium text-white">
                    <span className="line-clamp-1">{v.title}</span>
                    <span className="block text-xs font-normal text-white/70">
                      {v.status === "downloading" ? "Downloading..." : v.status === "processing" ? "Preparing..." : v.status === "error" ? v.error || "Failed" : v.duration ? `${Math.round(v.duration)} s loop` : "Video"}
                    </span>
                  </span>
                </button>
                {(isReady || v.status === "error") && (
                  <button type="button" aria-label="Delete video" className="absolute right-2 top-2 grid h-9 w-9 place-items-center rounded-full bg-black/60 text-white" onClick={() => remove(v)}>
                    <Trash2 className="h-4 w-4" />
                  </button>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

export function AppearancePage() {
  const { settings, update } = useSettings();
  const [catalog, setCatalog] = useState<{ commons: { id: string; label: string }[]; custom: { id: string; url: string }[] } | null>(null);
  const [preview, setPreview] = useState<Record<string, CommonsWallpaper | null>>({});
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadCatalog = () => adminApi.get<typeof catalog>("/api/wallpapers").then(setCatalog).catch((e) => setError(e.message));
  useEffect(() => {
    loadCatalog();
  }, []);
  useEffect(() => {
    catalog?.commons.forEach((c) => {
      if (c.id in preview) return;
      setPreview((p) => ({ ...p, [c.id]: null }));
      adminApi
        .get<CommonsWallpaper[]>(`/api/wallpapers/commons/${c.id}`)
        .then((list) => setPreview((p) => ({ ...p, [c.id]: list[0] ?? null })))
        .catch(() => undefined);
    });
  }, [catalog]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!settings) return null;
  const a = settings.appearance;

  const upload = async (file: File) => {
    setUploading(true);
    setError(null);
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await adminApi.post<{ id: string }>("/api/admin/wallpapers", form);
      await loadCatalog();
      update("appearance", { wallpaper: `custom:${res.id}` });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setUploading(false);
    }
  };

  const tile = (id: string, label: string, img?: string | null, extra?: React.ReactNode) => (
    <div key={id} className="relative">
      <button
        type="button"
        onClick={() => update("appearance", { wallpaper: id })}
        aria-pressed={a.wallpaper === id}
        className={cn("group relative aspect-video w-full overflow-hidden rounded-2xl border-2 bg-secondary text-left transition", a.wallpaper === id ? "border-primary" : "border-transparent")}
      >
        {img ? <img src={img} alt="" loading="lazy" className="h-full w-full object-cover transition group-hover:scale-105" /> : <div className={cn("h-full w-full", gradientClass(id))} />}
        <span className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/70 to-transparent px-3 pb-2 pt-6 text-sm font-medium text-white">{label}</span>
      </button>
      {extra}
    </div>
  );

  return (
    <Page title="Appearance" description="Liquid Glass, wallpapers and the ambient clock.">
      <Group title="Theme">
        <SelectRow label="Appearance" value={a.theme} options={[{ value: "dark", label: "Dark" }, { value: "light", label: "Light" }, { value: "auto", label: "Automatic" }]} onChange={(v) => update("appearance", { theme: v })} />
        <SliderRow label="Liquid Glass intensity" value={a.glass_intensity} min={0} max={1} step={0.05} format={(v) => `${Math.round(v * 100)}%`} onChange={(v) => update("appearance", { glass_intensity: v })} />
        <SliderRow label="Glass blur" hint="How blurred the wallpaper looks through cards, buttons and panels. The wallpaper itself stays sharp." value={a.background_blur} min={0} max={80} format={(v) => `${v}px`} onChange={(v) => update("appearance", { background_blur: v })} />
        <SliderRow label="Glass tint" hint="0% = pure blur with no tint on top" value={a.glass_transparency} min={0} max={0.6} step={0.01} format={(v) => `${Math.round(v * 100)}%`} onChange={(v) => update("appearance", { glass_transparency: v })} />
        <ToggleRow label="Lightweight mode" hint="Disables blur and refraction for low-powered displays (auto-enabled on very weak hardware)." checked={a.lite_mode} onChange={(v) => update("appearance", { lite_mode: v })} />
      </Group>

      <Group title="Wallpaper" footer="Photos are Featured Pictures from Wikimedia Commons, freely licensed. They're cached on your server, and the author and license show on screen.">
        <div className="grid grid-cols-2 gap-3 p-4 sm:grid-cols-3">
          {catalog?.commons.map((c) => tile(`commons:${c.id}`, c.label, preview[c.id]?.url))}
          {BUILTIN.map((b) => tile(b.id, b.label))}
          {catalog?.custom.map((c) =>
            tile(
              `custom:${c.id}`,
              "Custom",
              authedUrl(c.url, "admin"),
              <button
                type="button"
                aria-label="Delete wallpaper"
                className="absolute right-2 top-2 grid h-9 w-9 place-items-center rounded-full bg-black/60 text-white"
                onClick={async () => {
                  await adminApi.del(`/api/admin/wallpapers/${c.id}`);
                  if (a.wallpaper === `custom:${c.id}`) update("appearance", { wallpaper: "commons:nature" });
                  loadCatalog();
                }}
              >
                <Trash2 className="h-4 w-4" />
              </button>,
            ),
          )}
          <label className="flex aspect-video cursor-pointer flex-col items-center justify-center gap-1 rounded-2xl border-2 border-dashed text-sm text-muted-foreground hover:bg-accent">
            {uploading ? <Loader2 className="h-6 w-6 animate-spin" /> : <ImagePlus className="h-6 w-6" />}
            Upload
            <input type="file" accept="image/jpeg,image/png,image/webp,image/avif" className="sr-only" onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
          </label>
        </div>
        {error && <p className="px-4 pb-3 text-sm text-destructive">{error}</p>}
        <VideoWallpapers selected={a.wallpaper} onSelect={(id) => update("appearance", { wallpaper: id })} />
        <SliderRow label="Rotate photos and videos every" value={a.wallpaper_rotate_minutes} min={0} max={240} step={5} format={(v) => (v ? `${v} minutes` : "Never")} onChange={(v) => update("appearance", { wallpaper_rotate_minutes: v })} />
      </Group>

      <Group title="Ambient screen">
        <SelectRow
          label="Clock style"
          value={a.clock_style}
          options={[{ value: "thin", label: "Thin" }, { value: "classic", label: "Classic" }, { value: "rounded", label: "Rounded" }, { value: "stacked", label: "Stacked" }]}
          onChange={(v) => update("appearance", { clock_style: v })}
        />
        <ToggleRow label="Date" checked={a.show_date} onChange={(v) => update("appearance", { show_date: v })} />
        <ToggleRow label="Weather widget" checked={a.show_weather} onChange={(v) => update("appearance", { show_weather: v })} />
        <ToggleRow label="Calendar widget" checked={a.show_events} onChange={(v) => update("appearance", { show_events: v })} />
        <ToggleRow label="Device status" hint="Connection and microphone indicators." checked={a.show_device_status} onChange={(v) => update("appearance", { show_device_status: v })} />
        <ToggleRow label="Sound waves" hint="Live waves from what is playing on the player and home screen." checked={a.visualizer} onChange={(v) => update("appearance", { visualizer: v })} />
      </Group>

      <Group title="Night mode" footer="OLED-friendly: black background, dimmed clock that slowly drifts to prevent burn-in. Playback is never interrupted.">
        <SelectRow label="Night mode" value={a.night_mode} options={[{ value: "auto", label: "Scheduled" }, { value: "on", label: "Always" }, { value: "off", label: "Off" }]} onChange={(v) => update("appearance", { night_mode: v })} />
        <ToggleRow
          label="Microphone sleeps at night"
          hint="No wake word during night mode; tapping the screen still lets you talk. Saying “activa el modo noche” turns it on until the end time; “desactiva el modo noche” turns it off until the start time."
          checked={a.night_mic_off !== false}
          onChange={(v) => update("appearance", { night_mic_off: v })}
        />
        {(
          <Row label="Schedule">
            <div className="flex items-center gap-2">
              <Input type="time" value={a.night_start} onChange={(e) => update("appearance", { night_start: e.target.value })} aria-label="Night start" />
              <span className="text-muted-foreground">–</span>
              <Input type="time" value={a.night_end} onChange={(e) => update("appearance", { night_end: e.target.value })} aria-label="Night end" />
            </div>
          </Row>
        )}
      </Group>
      <Notice>Screen brightness is set per device in Devices (needs a controllable backlight on that device).</Notice>
    </Page>
  );
}

function gradientClass(id: string) {
  return (
    {
      "gradient:blue": "bg-[linear-gradient(160deg,#cfe3f7,#6fa8e8_35%,#1f5fd6_70%,#0b2f8f)]",
      "gradient:aurora": "bg-[radial-gradient(circle_at_30%_30%,#1fe0a0,transparent_50%),radial-gradient(circle_at_70%_40%,#a34dff,transparent_50%),#03060f]",
      "gradient:dark": "bg-[radial-gradient(circle_at_25%_20%,#23233a,#030305)]",
      black: "bg-black",
      "time-of-day": "bg-[linear-gradient(135deg,#ffb38a,#c86f9a_35%,#3b3f8f_75%,#141a3d)]",
      weather: "bg-[linear-gradient(135deg,#bfe3ff,#5aa7ff_40%,#7d8899)]",
    } as Record<string, string>
  )[id];
}

export function AudioPage() {
  const { settings, update } = useSettings();
  if (!settings) return null;
  const au = settings.audio;
  return (
    <Page title="Audio" description="Volume, ducking and sounds. Input/output devices, mic and speaker tests, and Bluetooth are per device, under Devices.">
      <Group>
        <SliderRow label="Default volume" value={au.default_volume} min={0} max={100} format={(v) => `${v}%`} onChange={(v) => update("audio", { default_volume: v })} />
        <ToggleRow label="Audio ducking" hint="Lower music while the assistant listens or speaks." checked={au.ducking_enabled} onChange={(v) => update("audio", { ducking_enabled: v })} />
        {au.ducking_enabled && <SliderRow label="Ducked volume" value={au.ducking_level} min={0} max={100} format={(v) => `${v}% of current volume`} onChange={(v) => update("audio", { ducking_level: v })} />}
        <ToggleRow label="Activation sound" hint="Short chime when the wake word is detected." checked={au.activation_sound} onChange={(v) => update("audio", { activation_sound: v })} />
      </Group>
    </Page>
  );
}

const WAKE_WORDS = [
  { id: "hey_jarvis", label: "Hey Jarvis" },
  { id: "alexa", label: "Alexa" },
  { id: "hey_mycroft", label: "Hey Mycroft" },
];

export function VoicePage() {
  const { settings, update } = useSettings();
  const [ollama, setOllama] = useState<{ models: string[]; url: string } | null>(null);
  const [ollamaError, setOllamaError] = useState<string | null>(null);
  const [customPath, setCustomPath] = useState("");

  const loadModels = () =>
    adminApi
      .get<{ models: string[]; url: string }>("/api/admin/integrations/ollama/models")
      .then((r) => (setOllama(r), setOllamaError(null)))
      .catch((e) => setOllamaError(e.message));
  useEffect(() => {
    loadModels();
  }, []);

  if (!settings) return null;
  const v = settings.voice;
  const toggleWake = (id: string, on: boolean) => {
    const next = on ? [...new Set([...v.wake_words, id])] : v.wake_words.filter((w) => w !== id);
    update("voice", { wake_words: next.length || v.wake_name.trim() ? next : ["hey_jarvis"] });
  };

  return (
    <Page title="Voice assistant" description="Wake word (OpenWakeWord), speech recognition (Faster Whisper) and the language model (Ollama).">
      <Group
        title="Wake word"
        footer="Detection runs on each device: the device agent's microphone, or the display itself (iPad, tablet, PC browser) while Lumi is open on screen. On iPad tap the screen once after opening Lumi so the browser lets it listen. Custom models (device agent only): put .onnx files from openWakeWord training on the device and list their paths."
      >
        <ToggleRow
          label="Listen on displays"
          hint="Displays without a device agent listen for the wake word with their own microphone. Detection runs in the browser; audio is only sent after the wake word."
          checked={v.display_wake_word}
          onChange={(on) => update("voice", { display_wake_word: on })}
        />
        <Row label="Wake name" hint="Any name or phrase you like (e.g. Lumi, Nova, Oye casa). Say it alone or with the request: “Lumi, pon música”. Checked by this server's own speech recognizer; nothing is sent to the cloud until it hears the name. Empty = only the wake words below.">
          <Input value={v.wake_name ?? ""} maxLength={40} placeholder="Lumi" onChange={(e) => update("voice", { wake_name: e.target.value })} aria-label="Wake name" />
        </Row>
        {WAKE_WORDS.map((w) => (
          <ToggleRow key={w.id} label={w.label} checked={v.wake_words.includes(w.id)} onChange={(on) => toggleWake(w.id, on)} />
        ))}
        <ToggleRow
          label="Confirm wake words"
          hint="Double-checks each detection with the speech recognizer (about half a second), so clicks, keyboards or the TV don't wake it."
          checked={v.wake_verify ?? true}
          onChange={(on) => update("voice", { wake_verify: on })}
        />
        <SliderRow label="Sensitivity" value={v.wake_sensitivity} min={0.05} max={0.95} step={0.05} format={(x) => `${Math.round(x * 100)}% (higher triggers more easily)`} onChange={(x) => update("voice", { wake_sensitivity: x })} />
        <Row label="Custom models" hint={v.custom_wake_word_models.join(", ") || "None"} stack>
          <form
            className="flex gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (customPath.trim()) update("voice", { custom_wake_word_models: [...v.custom_wake_word_models, customPath.trim()] });
              setCustomPath("");
            }}
          >
            <Input value={customPath} onChange={(e) => setCustomPath(e.target.value)} placeholder="/models/wakewords/hey_lumi.onnx" aria-label="Custom wake word model path" />
            <Button type="submit" variant="secondary">Add</Button>
            {v.custom_wake_word_models.length > 0 && (
              <Button type="button" variant="ghost" onClick={() => update("voice", { custom_wake_word_models: [] })}>
                Clear
              </Button>
            )}
          </form>
        </Row>
      </Group>

      <Group title="Conversation" footer="Talk to it like any voice assistant: after a reply it keeps listening a few seconds (longer when it asked you something), so you can answer or ask more without the wake word. Tap the microphone to end the conversation.">
        <SelectRow
          label="Conversation mode"
          hint="Live talks like a phone call with Gemini Live: it answers in about a second, you can interrupt it, and it hears when you finish. Needs the Gemini key (Integrations). Classic uses the brain, speech recognition and voice chosen separately."
          value={v.conversation_mode ?? "live"}
          options={[{ value: "live", label: "Live (Gemini Live, fastest)" }, { value: "classic", label: "Classic (step by step)" }]}
          onChange={(x) => update("voice", { conversation_mode: x })}
        />
        {(v.conversation_mode ?? "live") === "live" && (
          <SelectRow
            label="Live model"
            value={v.live_model || "auto"}
            options={[
              { value: "auto", label: "gemini-4-live (recommended)" },
              { value: "gemini-3.8-live", label: "gemini-3.8-live" },
              { value: "gemini-3.1-flash-live-preview", label: "gemini-3.1-flash-live-preview" },
              { value: "gemini-2.5-flash-native-audio-latest", label: "gemini-2.5-flash-native-audio (most natural voice, slower)" },
            ]}
            onChange={(x) => update("voice", { live_model: x === "auto" ? "" : x })}
          />
        )}
        <ToggleRow
          label="Keep listening after replies"
          hint="On: after a reply it keeps listening a few seconds, so you can go on without the wake word. Off: it only answers when you say its name (or answer a question it asked)."
          checked={v.follow_up}
          onChange={(on) => update("voice", { follow_up: on })}
        />
        <SliderRow
          label="Wait before answering"
          hint="Silence that means you finished talking. Raise it if it cuts you off mid-sentence; lower it for snappier replies."
          value={v.end_silence_ms ?? 1300}
          min={600}
          max={4000}
          step={100}
          format={(ms) => `${(ms / 1000).toFixed(1)} s`}
          onChange={(ms) => update("voice", { end_silence_ms: ms })}
        />
        <Row label="Call me" hint="How the assistant addresses you, e.g. señor. Empty = by no title.">
          <Input value={v.user_title} maxLength={40} placeholder="señor" onChange={(e) => update("voice", { user_title: e.target.value })} aria-label="How the assistant addresses you" />
        </Row>
      </Group>

      <Group title="Speech recognition" footer="Larger models are more accurate but slower. 'small' is a good balance on a modern CPU. Use 'base' on a Raspberry Pi-class server.">
        <SelectRow
          label="Whisper model"
          value={v.stt_model}
          options={["tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"].map((m) => ({ value: m, label: m }))}
          onChange={(x) => update("voice", { stt_model: x })}
        />
      </Group>

      <Group title="Language model" footer="Uses your existing Ollama install. The model must support tool calling (e.g. llama3.1, qwen2.5, mistral-nemo).">
        <Row label="Ollama URL" hint={`Empty = server default${ollama ? ` (${ollama.url})` : ""}`}>
          <Input value={v.ollama_url} placeholder="http://ollama:11434" onChange={(e) => update("voice", { ollama_url: e.target.value })} onBlur={loadModels} />
        </Row>
        <Row label="Model" hint={ollamaError ?? undefined}>
          {ollama?.models.length ? (
            <select className="h-11 w-full rounded-xl border bg-secondary/60 px-3 text-sm" value={v.ollama_model} onChange={(e) => update("voice", { ollama_model: e.target.value })} aria-label="Ollama model">
              <option value="">Server default</option>
              {ollama.models.map((m) => (
                <option key={m}>{m}</option>
              ))}
            </select>
          ) : (
            <Input value={v.ollama_model} placeholder="llama3.1:8b" onChange={(e) => update("voice", { ollama_model: e.target.value })} />
          )}
        </Row>
        <SelectRow label="Response style" value={v.response_style} options={[{ value: "brief", label: "Brief" }, { value: "normal", label: "Conversational" }]} onChange={(x) => update("voice", { response_style: x })} />
      </Group>
      <Group title="Personality" footer="This is the assistant's “soul” — it shapes tone and character only. The rules for using tools, answering in your language and keeping replies short are always applied on top, so editing this can't break how the assistant works. Leave it empty to use the built-in SOUL.md default.">
        <Row label="System prompt (soul)" hint="How the assistant talks and behaves." stack>
          <textarea
            value={v.system_prompt}
            maxLength={4000}
            rows={8}
            placeholder="Using the built-in SOUL.md personality. Write here to override it…"
            onChange={(e) => update("voice", { system_prompt: e.target.value })}
            className="w-full resize-y rounded-xl border bg-background px-3 py-2 text-sm leading-relaxed outline-none focus-visible:ring-2 focus-visible:ring-ring"
            aria-label="Assistant system prompt"
          />
        </Row>
        <Row label="Reset to default" hint="Clear your custom text and use the built-in SOUL.md persona.">
          <Button variant="outline" size="sm" disabled={!v.system_prompt} onClick={() => update("voice", { system_prompt: "" })}>
            Reset
          </Button>
        </Row>
      </Group>
      <Notice>The assistant's voice (ElevenLabs or Piper) is set under Integrations → Voice.</Notice>
    </Page>
  );
}
