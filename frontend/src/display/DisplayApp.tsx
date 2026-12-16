import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { LiquidFilter } from "@/components/glass/Glass";
import { api, tokens } from "@/lib/api";
import { applyAppearance, isLowPowerDevice, isNight, supportsRefraction } from "@/lib/appearance";
import { t } from "@/lib/i18n";
import { RealtimeSocket, wsUrl } from "@/lib/socket";
import { useDisplay } from "@/lib/store";
import { useNow } from "@/lib/time";
import type { Weather } from "@/lib/types";
import { cn } from "@/lib/utils";

import { Ambient } from "./Ambient";
import { AssistantOverlay, TalkButton, WakeWord } from "./Assistant";
import { Background } from "./Background";
import { BrowserPlayer, localPlayback, offerResume, playerBus, type PlayerCommand } from "./BrowserPlayer";
import { nowPlaying, useMediaControl } from "./media";
import { MusicPlayer } from "./MusicPlayer";
import { Pairing } from "./Pairing";
import { SearchScreen } from "./Search";
import { WeatherScreen } from "./WeatherScreen";

export function DisplayApp() {
  const [token, setToken] = useState(() => {
    const fromUrl = new URLSearchParams(location.search).get("token");
    if (fromUrl) {
      tokens.setDisplay(fromUrl);
      history.replaceState(null, "", location.pathname);
    }
    return tokens.display();
  });
  if (!token) return <Pairing onPaired={() => setToken(tokens.display())} />;
  return <Display onUnauthorized={() => (tokens.setDisplay(null), setToken(null))} />;
}

function Display({ onUnauthorized }: { onUnauthorized: () => void }) {
  const s = useDisplay();
  const socket = useRef<RealtimeSocket | null>(null);
  const reducedMotion = !!useReducedMotion();
  const [weather, setWeather] = useState<Weather | null>(null);
  const [luminance, setLuminance] = useState<number | null>(null);
  const [idle, setIdle] = useState(false);
  const now = useNow("minute");
  const control = useMediaControl();

  const send = useCallback((msg: unknown) => socket.current?.send(msg), []);

  // ---------------------------------------------------------------- realtime
  useEffect(() => {
    const { set, notify, navigate } = useDisplay.getState();
    const sock = new RealtimeSocket(
      () => wsUrl("/ws/display", tokens.display() ?? ""),
      (msg) => {
        switch (msg.type) {
          case "snapshot":
            set({ device: msg.device, settings: msg.settings, media: msg.media, assistant: msg.assistant, timers: msg.timers, micMuted: msg.mic_muted, playbackOwner: !!msg.playback_owner });
            // After a server restart displays reconnect in any order: the one with sound keeps playback.
            if (!msg.playback_owner && localPlayback.active) sock.send({ type: "claim_playback" });
            // After a reload/reboot: pick up what was playing.
            if (msg.playback_owner) offerResume(msg.resume);
            break;
          case "settings":
            set({ settings: msg.settings });
            break;
          case "device":
            set({ device: msg.device });
            break;
          case "media":
            set({ media: msg.media });
            break;
          case "assistant":
            set({ assistant: msg.assistant, sleeping: false });
            break;
          case "timers":
            set({ timers: msg.timers });
            break;
          case "timer_done":
            notify(`${t(useDisplay.getState().settings?.general.language, "timerDone")}${msg.timer.label ? `: ${msg.timer.label}` : ""}`);
            if (!useDisplay.getState().media?.agent_online) chime();
            set({ sleeping: false });
            break;
          case "levels": {
            const levels = { ...useDisplay.getState().levels };
            if (msg.source === "mic") levels.mic = msg.value ?? 0;
            else if (msg.source === "assistant") levels.assistant = msg.value ?? 0;
            else if (msg.source === "music") levels.bands = msg.bands ?? null;
            set({ levels });
            break;
          }
          case "mic":
            set({ micMuted: !!msg.muted });
            break;
          case "navigate":
            navigate(msg.screen === "music" ? "auto" : msg.screen);
            break;
          case "display":
            set({ sleeping: !!msg.sleep });
            break;
          case "player":
            playerBus.emit(msg as PlayerCommand);
            break;
          case "playback_owner":
            set({ playbackOwner: !!msg.owner });
            if (msg.owner) offerResume(msg.resume);
            break;
        }
      },
      (status) => {
        if (status === "unauthorized") onUnauthorized();
        useDisplay.getState().set({ status });
      },
    );
    socket.current = sock;
    sock.start();
    return () => sock.stop();
  }, [onUnauthorized]);

  // ---------------------------------------------------------------- weather
  const lat = s.settings?.general.weather_latitude;
  const unit = s.settings?.general.temperature_unit;
  const lang = s.settings?.general.language ?? "en";
  useEffect(() => {
    if (lat == null) return setWeather(null);
    const load = () => api.get<Weather>("/api/weather").then(setWeather).catch(() => undefined);
    load();
    const id = window.setInterval(load, 10 * 60_000);
    return () => clearInterval(id);
  }, [lat, unit, lang]);

  // ---------------------------------------------------------------- appearance
  const appearance = s.settings?.appearance;
  const autoLite = useMemo(isLowPowerDevice, []);
  useEffect(() => {
    if (!appearance) return;
    applyAppearance({ ...appearance, lite_mode: appearance.lite_mode || autoLite }, luminance);
  }, [appearance, luminance, autoLite]);
  const refraction = useMemo(supportsRefraction, []);
  const onLuminance = useCallback((l: number) => setLuminance(l), []);

  // ---------------------------------------------------------------- inactivity
  const timeout = (s.settings?.general.inactivity_timeout_s ?? 20) * 1000;
  useEffect(() => {
    let timer: number;
    const reset = () => {
      setIdle(false);
      clearTimeout(timer);
      timer = window.setTimeout(() => {
        setIdle(true);
        const st = useDisplay.getState();
        // Return to the automatic screen (the player while something plays); never stops playback.
        const np = nowPlaying(st.media);
        const playing = np?.status === "playing" || np?.status === "loading";
        if (st.screen === "search" || st.screen === "weather" || st.screen === "timers" || (st.screen === "home" && playing)) st.navigate("auto");
      }, timeout);
    };
    const events = ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"];
    events.forEach((e) => window.addEventListener(e, reset, { passive: true }));
    reset();
    return () => {
      clearTimeout(timer);
      events.forEach((e) => window.removeEventListener(e, reset));
    };
  }, [timeout]);

  // ---------------------------------------------------------------- keyboard / remote
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const st = useDisplay.getState();
      if (st.sleeping) return st.set({ sleeping: false });
      if ((e.target as HTMLElement)?.tagName === "INPUT") {
        if (e.key === "Escape") st.navigate("auto");
        return;
      }
      switch (e.key) {
        case "/":
          e.preventDefault();
          st.navigate("search");
          break;
        case "Escape":
        case "BrowserBack":
        case "GoBack":
          if (st.videoFull) st.set({ videoFull: false });
          else st.navigate(st.screen === "auto" ? "home" : "auto");
          break;
        case "MediaPlayPause":
        case " ":
          if (st.media?.active) {
            e.preventDefault();
            control("toggle");
          }
          break;
        case "MediaTrackNext":
          control("next");
          break;
        case "MediaTrackPrevious":
          control("previous");
          break;
        case "f":
          document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen?.().catch(() => undefined);
          break;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [control]);

  // Kiosk: ?kiosk=1 requests fullscreen at the first interaction and keeps the screen awake.
  useEffect(() => {
    if (!new URLSearchParams(location.search).has("kiosk")) return;
    const go = () => document.documentElement.requestFullscreen?.().catch(() => undefined);
    window.addEventListener("pointerdown", go, { once: true });
    let lock: any;
    (navigator as any).wakeLock?.request("screen").then((l: any) => (lock = l)).catch(() => undefined);
    return () => {
      window.removeEventListener("pointerdown", go);
      lock?.release?.();
    };
  }, []);

  if (!s.settings) {
    return (
      <div className="grid h-dvh place-items-center bg-black text-white/60">
        <motion.div className="h-10 w-10 rounded-full bg-white/20" animate={{ scale: [1, 1.2, 1], opacity: [0.4, 1, 0.4] }} transition={{ repeat: Infinity, duration: 1.6 }} />
      </div>
    );
  }

  const settings = s.settings;
  const np = nowPlaying(s.media);
  const night = isNight(settings.appearance, now);
  // The player stays up while something is loaded, including when a stream hiccups.
  const playingSomething = !!np && (np.status === "playing" || np.status === "loading" || np.status === "paused" || np.status === "error");
  const videoFull = s.videoFull && np?.engine === "browser" && np.isVideo;
  const nightRest = night && idle;

  // Screen selection: explicit screens first, then the player, else home.
  let view: "ambient" | "music" | "weather" | "search";
  if (s.screen === "search") view = "search";
  else if (s.screen === "weather") view = "weather";
  else if (s.screen === "home" || !playingSomething) view = "ambient";
  else view = "music";

  const wallpaper = s.device?.config.wallpaper || settings.appearance.wallpaper;
  const artwork = view === "music" && np && !night ? np.artwork : null;

  return (
    <div
      className={cn("relative h-dvh w-full select-none overflow-hidden text-white", refraction && "refraction", idle && "hide-cursor")}
      onPointerDown={() => s.sleeping && s.set({ sleeping: false })}
    >
      <LiquidFilter intensity={settings.appearance.glass_intensity} />
      <Background
        wallpaper={wallpaper}
        rotateMinutes={settings.appearance.wallpaper_rotate_minutes}
        artwork={artwork}
        night={nightRest && view === "ambient"}
        weather={weather}
        lang={lang}
        showCredit={view === "ambient" && !idle}
        reducedMotion={reducedMotion || settings.appearance.lite_mode}
        onLuminance={onLuminance}
      />

      <AnimatePresence mode="wait">
        {view === "ambient" && <Ambient key="ambient" settings={settings} weather={weather} night={nightRest} idle={idle} />}
        {view === "music" && np && <MusicPlayer key="music" np={np} lang={lang} />}
        {view === "weather" && <WeatherScreen key="weather" weather={weather} lang={lang} />}
        {view === "search" && <SearchScreen key="search" lang={lang} />}
      </AnimatePresence>

      <BrowserPlayer send={send} />

      {view !== "search" && !videoFull && !(nightRest && view === "ambient") && (
        <motion.div
          className="fixed bottom-[max(1rem,env(safe-area-inset-bottom))] right-[max(1rem,env(safe-area-inset-right))] z-30 flex gap-2"
          animate={{ opacity: idle && view !== "ambient" ? 0 : 1 }}
        >
          <TalkButton lang={lang} send={send} />
        </motion.div>
      )}

      <WakeWord lang={lang} send={send} />
      <AssistantOverlay lang={lang} />
      <Toast />

      {s.status !== "open" && s.status !== "connecting" && (
        <div className="glass-pill fixed left-1/2 top-[max(0.75rem,env(safe-area-inset-top))] z-50 -translate-x-1/2 px-4 py-2 text-sm text-white/85" role="status">
          {t(lang, "offline")}
        </div>
      )}

      <AnimatePresence>
        {s.sleeping && (
          <motion.button
            aria-label={t(lang, "tapToWake")}
            className="fixed inset-0 z-[60] cursor-none bg-black"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.8 }}
            onClick={() => s.set({ sleeping: false })}
          />
        )}
      </AnimatePresence>
    </div>
  );
}

function Toast() {
  const toast = useDisplay((s) => s.toast);
  const set = useDisplay((s) => s.set);
  useEffect(() => {
    if (!toast) return;
    const id = window.setTimeout(() => set({ toast: null }), 4000);
    return () => clearTimeout(id);
  }, [toast, set]);
  return (
    <AnimatePresence>
      {toast && (
        <motion.div
          key={toast.id}
          role={toast.tone === "error" ? "alert" : "status"}
          className="glass-pill fixed left-1/2 top-[max(1rem,env(safe-area-inset-top))] z-50 max-w-[calc(100vw-2rem)] -translate-x-1/2 px-5 py-2.5 text-sm font-medium text-white"
          initial={{ opacity: 0, y: -16, scale: 0.96 }}
          animate={{ opacity: 1, y: 0, scale: 1 }}
          exit={{ opacity: 0, y: -16 }}
        >
          <span className={cn("mr-2 inline-block h-2 w-2 rounded-full", toast.tone === "error" ? "bg-[#ff453a]" : "bg-[#30d158]")} />
          {toast.message}
        </motion.div>
      )}
    </AnimatePresence>
  );
}

/** Timer alarm for displays without an agent speaker. */
function chime() {
  try {
    const ctx = new AudioContext();
    [0, 0.45, 0.9].forEach((offset) => {
      const o = ctx.createOscillator();
      const g = ctx.createGain();
      o.frequency.value = 988;
      g.gain.setValueAtTime(0, ctx.currentTime + offset);
      g.gain.linearRampToValueAtTime(0.25, ctx.currentTime + offset + 0.02);
      g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + offset + 0.35);
      o.connect(g).connect(ctx.destination);
      o.start(ctx.currentTime + offset);
      o.stop(ctx.currentTime + offset + 0.4);
    });
    setTimeout(() => ctx.close(), 2000);
  } catch {
    /* audio not allowed yet */
  }
}
