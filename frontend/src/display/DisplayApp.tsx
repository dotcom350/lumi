import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { LiquidFilter } from "@/components/glass/Glass";
import { api, authedUrl, tokens } from "@/lib/api";
import { applyAppearance, isLowPowerDevice, isNight, supportsRefraction } from "@/lib/appearance";
import { t } from "@/lib/i18n";
import { RealtimeSocket, wsUrl } from "@/lib/socket";
import { useDisplay, voiceActive } from "@/lib/store";
import { setHouseZone, useNow } from "@/lib/time";
import type { Weather } from "@/lib/types";
import { cn } from "@/lib/utils";

import { Ambient } from "./Ambient";
import { AssistantOverlay, TalkButton, WakeWord } from "./Assistant";
import { useAutoUpdate } from "./autoUpdate";
import { Background } from "./Background";
import { BrowserPlayer, localPlayback, offerResume, playerBus, type PlayerCommand } from "./BrowserPlayer";
import { nowPlaying, useMediaControl } from "./media";
import { MusicPlayer } from "./MusicPlayer";
import { Pairing } from "./Pairing";
import { SearchScreen } from "./Search";
import { MarketView } from "./panels/MarketView";
import { ReadingView } from "./panels/ReadingView";
import { GestureBadge, HandControl } from "./gestures/HandControl";
import { LIGHTS_EVENT, LightsButton } from "./LightsControl";
import { CameraAlertCard, CameraView, CamerasButton } from "./panels/CameraView";
import { NightButton } from "./NightControl";
import { TimersOverlay } from "./TimersOverlay";
import { voiceListener } from "./wake/listener";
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
  // Stable: the realtime socket reconnects whenever this changes.
  const onUnauthorized = useCallback(() => (tokens.setDisplay(null), setToken(null)), []);
  if (!token) return <Pairing onPaired={() => setToken(tokens.display())} />;
  return <Display onUnauthorized={onUnauthorized} />;
}

function Display({ onUnauthorized }: { onUnauthorized: () => void }) {
  useAutoUpdate();
  const s = useDisplay();
  const socket = useRef<RealtimeSocket | null>(null);
  const reducedMotion = !!useReducedMotion();
  const [weather, setWeather] = useState<Weather | null>(null);
  const [luminance, setLuminance] = useState<number | null>(null);
  const [idle, setIdle] = useState(false);
  const now = useNow("minute");
  const control = useMediaControl();

  const send = useCallback((msg: unknown) => socket.current?.send(msg), []);
  const closePanel = useCallback(() => useDisplay.getState().set({ panel: null }), []);

  // ---------------------------------------------------------------- realtime
  useEffect(() => {
    const { set, navigate } = useDisplay.getState();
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
            set({ timers: msg.timers, ...(msg.added ? { timerAdded: msg.added } : {}) });
            break;
          case "timer_done":
            // Rings on screen (TimersOverlay) until stopped by a tap, by voice or after two minutes.
            set({ sleeping: false, ringing: msg.timer });
            break;
          case "timer_screen":
            set({ timerFull: !!msg.full, ...(msg.full ? { sleeping: false } : {}) });
            break;
          case "alarm_stop":
            set({ ringing: null });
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
          case "navigate": {
            const st = useDisplay.getState();
            // Asked by voice ("¿cómo está el clima?"): go back to this screen once the conversation is over.
            if (msg.by_voice && msg.screen === "weather" && st.screen !== "weather") set({ returnTo: st.screen });
            else if (msg.screen !== "weather") set({ returnTo: null });
            if (msg.screen === "home") set({ panel: null });
            if (msg.screen === "timers") set({ timerFull: true, sleeping: false });
            else navigate(msg.screen === "music" ? "auto" : msg.screen);
            break;
          }
          case "video_full":
            set({ videoFull: !!msg.full, sleeping: false, ...(msg.full ? { panel: null } : {}) });
            break;
          case "say":
            // A notice from the server ("that station isn't working, playing … instead"): shown and said.
            useDisplay.getState().notify(msg.text, msg.tone === "error" ? "error" : "info");
            if (msg.audio_url) {
              const url = authedUrl(msg.audio_url);
              void voiceListener
                .playClip(url)
                .then((ok) => (ok ? undefined : new Audio(url).play()))
                .catch(() => undefined);
            }
            break;
          case "panel":
            set({ panel: msg.panel, sleeping: false });
            break;
          case "lights":
            window.dispatchEvent(new CustomEvent(LIGHTS_EVENT, { detail: msg.state }));
            break;
          case "camera_alert":
            set({ sleeping: false });
            window.dispatchEvent(new CustomEvent("lumi:camera-alert", { detail: msg.alert }));
            break;
          case "night_rest":
            window.dispatchEvent(new Event("lumi:rest"));
            break;
          case "close_panel":
            // "Cierra la gráfica": whatever covers the screen goes away (playback continues).
            set({ panel: null, timerFull: false, videoFull: false, returnTo: null });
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
  // Night mode and every clock use the house's time zone, whatever this device is set to.
  setHouseZone(s.settings?.general.timezone);
  const autoLite = useMemo(isLowPowerDevice, []);
  useEffect(() => {
    if (!appearance) return;
    applyAppearance({ ...appearance, lite_mode: appearance.lite_mode || autoLite }, luminance);
  }, [appearance, luminance, autoLite]);
  const refraction = useMemo(supportsRefraction, []);
  const onLuminance = useCallback((l: number) => setLuminance(l), []);

  // ---------------------------------------------------------------- inactivity
  const timeout = (s.settings?.general.inactivity_timeout_s ?? 20) * 1000;
  // At night, resting: a touch, click, key or a hand shown to the camera wakes the screen (not a
  // mouse moving).
  const restingRef = useRef(false);
  useEffect(() => {
    let timer: number;
    const reset = (e?: Event) => {
      if (restingRef.current && e && (e.type === "pointermove" || e.type === "wheel")) return;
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
    // Night mode just turned on (button, gesture, voice): everything goes, a moment after the tap,
    // and the screen is black with the clock.
    const rest = () => {
      clearTimeout(timer);
      timer = window.setTimeout(() => {
        restingRef.current = true;
        setIdle(true);
        const st = useDisplay.getState();
        st.set({ panel: null, timerFull: false, videoFull: false, returnTo: null });
        st.navigate("auto");
      }, 1200);
    };
    window.addEventListener("lumi:rest", rest);
    const wake = () => reset();
    window.addEventListener("lumi:wake", wake);
    reset();
    return () => {
      clearTimeout(timer);
      events.forEach((e) => window.removeEventListener(e, reset));
      window.removeEventListener("lumi:rest", rest);
      window.removeEventListener("lumi:wake", wake);
    };
  }, [timeout]);

  // ---------------------------------------------------------------- after a conversation
  // A panel (reading, Market View) and a screen opened by voice (weather) stay while the
  // conversation goes on, then close by themselves a little after it ends.
  const busy = s.talk !== "off" || ["listening", "processing", "speaking"].includes(s.assistant.state) || voiceActive(s);
  // Cameras have no id: they stay until closed (CameraView closes them by itself after a while).
  const panelId = s.panel && "id" in s.panel ? s.panel.id : undefined;
  const panelKind = s.panel?.kind;
  useEffect(() => {
    if (!panelId || busy) return;
    // A good while after the voice ends; touching it (or a hand in front of it) starts the wait again.
    const wait = panelKind === "reading" ? 4 * 60_000 : 90_000;
    let id = window.setTimeout(() => useDisplay.getState().set({ panel: null }), wait);
    let last = 0;
    const touched = () => {
      const now = Date.now();
      if (now - last < 1000) return;
      last = now;
      clearTimeout(id);
      id = window.setTimeout(() => useDisplay.getState().set({ panel: null }), wait);
    };
    const events = ["pointerdown", "pointermove", "wheel", "keydown"];
    events.forEach((e) => window.addEventListener(e, touched, { passive: true }));
    return () => {
      clearTimeout(id);
      events.forEach((e) => window.removeEventListener(e, touched));
    };
  }, [panelId, panelKind, busy]);
  const returnTo = s.returnTo;
  useEffect(() => {
    if (!returnTo || busy) return;
    const id = window.setTimeout(() => {
      const st = useDisplay.getState();
      if (st.screen === "weather") st.navigate(returnTo);
      st.set({ returnTo: null });
    }, 6000);
    return () => clearTimeout(id);
  }, [returnTo, busy]);
  // Touching the screen means you are looking at it yourself: no automatic going back.
  useEffect(() => {
    if (!returnTo) return;
    const cancel = () => useDisplay.getState().set({ returnTo: null });
    window.addEventListener("pointerdown", cancel, { once: true });
    return () => window.removeEventListener("pointerdown", cancel);
  }, [returnTo]);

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
          if (st.panel) st.set({ panel: null });
          else if (st.videoFull) st.set({ videoFull: false });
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
  restingRef.current = nightRest;

  // Screen selection: explicit screens first, then the player, else home.
  let view: "ambient" | "music" | "weather" | "search";
  if (s.screen === "search") view = "search";
  else if (s.screen === "weather") view = "weather";
  else if (s.screen === "home" || !playingSomething) view = "ambient";
  // Night, nobody touching it: the dim night clock, even with music playing (it keeps playing).
  else if (nightRest && !(np?.isVideo && np.status === "playing")) view = "ambient";
  else view = "music";

  const resting = nightRest && view === "ambient";
  if (s.nightRest !== resting) queueMicrotask(() => useDisplay.getState().set({ nightRest: resting }));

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
          <GestureBadge />
          <CamerasButton />
          <LightsButton />
          <NightButton />
          <TalkButton lang={lang} send={send} />
        </motion.div>
      )}

      <AnimatePresence>
        {s.panel?.kind === "reading" && <ReadingView key="reading" panel={s.panel} onClose={() => s.set({ panel: null })} />}
        {s.panel?.kind === "camera" && (
          <CameraView key="camera" panel={s.panel} onClose={closePanel} onChange={(panel) => s.set({ panel })} />
        )}
        {s.panel?.kind === "market" && (
          <MarketView key="market" panel={s.panel} onClose={() => s.set({ panel: null })} onChange={(panel) => s.set({ panel })} />
        )}
      </AnimatePresence>

      <TimersOverlay lang={lang} corner={view !== "ambient" && !s.panel} />
      <HandControl send={send} />
      <WakeWord lang={lang} send={send} />
      <AssistantOverlay lang={lang} />
      <Toast />
      <CameraAlertCard />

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
          className="glass-pill fixed left-1/2 top-[max(1rem,env(safe-area-inset-top))] z-[58] max-w-[calc(100vw-2rem)] -translate-x-1/2 px-5 py-2.5 text-sm font-medium text-white"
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
