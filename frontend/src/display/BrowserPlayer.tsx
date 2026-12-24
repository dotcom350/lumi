import { Maximize2, Minimize2, Pause, Play, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { type PointerEvent as ReactPointerEvent, type SyntheticEvent, useCallback, useEffect, useRef, useState } from "react";

import { Glass, IconButton } from "@/components/glass/Glass";
import { attachAnalyser, readBands } from "@/lib/analyser";
import { api, artUrl, authedUrl } from "@/lib/api";
import { outputContext } from "@/lib/audioOut";
import { appendLevels, decodeLevels, type LevelTrack, levelFeed, sampleLevels } from "@/lib/levels";
import { canSetVolume, prefersHls } from "@/lib/platform";
import { t } from "@/lib/i18n";
import { type Rect, useDisplay } from "@/lib/store";
import type { BrowserPlayerState, MediaItem } from "@/lib/types";

import { Progress, VolumeControl } from "./Controls";
import { nowPlaying } from "./media";
import { PcmFollower, type PcmSource } from "./pcm/follower";

type Provider = "youtube" | "radio" | "local";

export interface PlayerCommand {
  type: "player";
  action: string;
  provider?: Provider;
  uri?: string;
  /** YouTube: official embed, or streamed through Lumi ("direct"). */
  mode?: "embed" | "direct" | null;
  value?: unknown;
  /** Resume: start at this position. */
  start_ms?: number;
  resume?: boolean;
  meta?: { title?: string; subtitle?: string; channel?: string; artwork?: string | null; queue?: MediaItem[]; live?: boolean; id?: string };
}

type Listener = (cmd: PlayerCommand) => void;
const listeners = new Set<Listener>();
export const playerBus = {
  emit: (cmd: PlayerCommand) => listeners.forEach((l) => l(cmd)),
  on: (l: Listener) => {
    listeners.add(l);
    return () => {
      listeners.delete(l);
    };
  },
};

/** True while this display has something loaded (read when reconnecting, to claim playback back). */
export const localPlayback = { active: false };

/** What the server offers to pick back up after a reload/reboot; applied once the player is ready. */
let offered: PlayerCommand | null = null;
const offerListeners = new Set<() => void>();
export function offerResume(cmd: PlayerCommand | null | undefined) {
  if (!cmd || cmd.action !== "load") return;
  offered = { ...cmd, type: "player" };
  offerListeners.forEach((l) => l());
}

/** Videos the official player refused on this address: they go straight to "direct" next time. */
const embedRefused = new Set<string>();

/** The load command for a queued playlist item, built from its own provider so a queue can
 * mix YouTube, radio and local and still advance. The queue is carried along in meta. */
function queueLoad(item: MediaItem, baseMeta: PlayerCommand["meta"]): PlayerCommand {
  const meta = { ...baseMeta, title: item.title, subtitle: item.subtitle, artwork: item.artwork ?? null, id: item.uri };
  if (item.provider === "youtube")
    return { type: "player", action: "load", provider: "youtube", uri: item.uri, mode: embedRefused.has(item.uri) ? "direct" : "embed", meta };
  if (item.provider === "local")
    return { type: "player", action: "load", provider: "local", uri: `/api/local/stream/${item.uri}`, meta };
  // radio (spotify never reaches a browser queue — it is filtered out server-side).
  return { type: "player", action: "load", provider: "radio", uri: item.uri, meta };
}

let ytReady: Promise<void> | null = null;
function loadYouTubeApi(): Promise<void> {
  if (ytReady) return ytReady;
  ytReady = new Promise((resolve, reject) => {
    if (window.YT?.Player) return resolve();
    (window as any).onYouTubeIframeAPIReady = () => resolve();
    const s = document.createElement("script");
    s.src = "https://www.youtube.com/iframe_api";
    s.async = true;
    s.onerror = () => {
      ytReady = null;
      reject(new Error("Could not load the YouTube player"));
    };
    document.head.appendChild(s);
  });
  return ytReady;
}

interface Current {
  provider: Provider;
  uri: string;
  mode: "embed" | "direct" | "audio";
  meta: PlayerCommand["meta"];
}

// Reconnect after a dropped stream (e.g. the server restarting): 1, 2, 4, 8, 15, 15… s, ~2.5 min in all.
const RETRY_LIMIT = 13;
const STALL_MS = 12_000;

function useViewport() {
  const [size, setSize] = useState(() => ({ w: window.innerWidth, h: window.innerHeight }));
  useEffect(() => {
    const on = () => setSize({ w: window.innerWidth, h: window.innerHeight });
    window.addEventListener("resize", on);
    return () => window.removeEventListener("resize", on);
  }, []);
  return size;
}

type Quiet = "none" | "duck" | "mute";

/**
 * iOS ignores element volume: there the sound goes through Web Audio (pcm/follower.ts) and the
 * element plays muted. `localStorage["lumi.pcm"] = "1"` turns it on elsewhere (testing).
 */
const pcmWanted = () => {
  try {
    return !canSetVolume() || localStorage.getItem("lumi.pcm") === "1";
  } catch {
    return !canSetVolume();
  }
};

/**
 * Where the sound sits on an HLS video's timeline. The remux starts the sound at the start
 * time and the picture at the next keyframe, `lead` seconds later (the server measures it).
 * WebKit's timeline may begin with either; the time of the first frame shown tells which.
 */
function calibrate(v: HTMLVideoElement, id: string, from: number, f: PcmFollower) {
  const frames = v as HTMLVideoElement & { requestVideoFrameCallback?: (cb: (now: number, meta: { mediaTime: number }) => void) => number };
  if (!frames.requestVideoFrameCallback) return;
  const src = v.src;
  let first: number | null = null;
  let lead: number | null = null;
  const decide = () => {
    if (first === null || lead === null || v.src !== src) return;
    const shift = Math.abs(first - lead) <= Math.abs(first) ? 0 : -lead;
    f.shift = shift;
    f.onReport?.(`video timeline: first frame at ${first.toFixed(2)} s, picture ${lead.toFixed(2)} s after the sound, shift ${shift.toFixed(2)} s`);
  };
  frames.requestVideoFrameCallback((_now, meta) => {
    first = meta.mediaTime;
    decide();
  });
  let tries = 0;
  const ask = () =>
    api
      .get<{ lead: number | null }>(`/api/youtube/hls/${encodeURIComponent(id)}/lead?t=${from}`)
      .then((r) => {
        if (r.lead === null) throw new Error("not yet");
        lead = r.lead;
        decide();
      })
      .catch(() => {
        if (++tries < 8 && v.src === src) window.setTimeout(ask, 1500);
      });
  ask();
}

/** Same URL plus query parameters. */
const withParams = (url: string, params: Record<string, string>) => `${url}${url.includes("?") ? "&" : "?"}${new URLSearchParams(params)}`;

/**
 * Plays browser-side media (YouTube, radio, local library) on the display that owns
 * playback for this device, and reports the real element/player state upstream.
 *
 * Streams that drop (server restart, network blip) reconnect by themselves at the same
 * position, and what was playing is picked back up after a reload (server-side resume).
 */
export function BrowserPlayer({ send }: { send: (msg: unknown) => void }) {
  const owner = useDisplay((s) => s.playbackOwner);
  const notify = useDisplay((s) => s.notify);
  const assistant = useDisplay((s) => s.assistant.state);
  const talk = useDisplay((s) => s.talk);
  const hush = useDisplay((s) => s.hush);
  const audioSettings = useDisplay((s) => s.settings?.audio);
  const lang = useDisplay((s) => s.settings?.general.language);
  const screen = useDisplay((s) => s.screen);
  const navigate = useDisplay((s) => s.navigate);
  const slot = useDisplay((s) => s.videoSlot);
  const full = useDisplay((s) => s.videoFull);
  const viewport = useViewport();

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const ytHost = useRef<HTMLDivElement | null>(null);
  const yt = useRef<YT.Player | null>(null);
  const [current, setCurrentState] = useState<Current | null>(null);
  const cur = useRef<Current | null>(null);
  const ownerRef = useRef(owner);
  ownerRef.current = owner;
  const queueIndex = useRef(0);
  const volume = useRef(70);
  const quiet = useRef<Quiet>("none");
  const want = useRef(false); // the user wants sound (not paused/stopped)
  const offset = useRef(0); // direct video: the stream started at this second
  const directDuration = useRef(0);
  const lastPos = useRef(0); // ms, survives a dropped stream
  const retry = useRef({ count: 0, timer: 0 as number | undefined, active: false });
  const stall = useRef<number>();
  const played = useRef(false); // this load has produced sound at least once
  const levels = useRef<LevelTrack | null>(null); // real levels measured by the server
  const levelsFor = useRef<string>("");
  const livePoll = useRef<number>();
  const [needsTap, setNeedsTap] = useState(false);
  const [frameShown, setFrameShown] = useState(false); // the video has shown its first frame (this load)
  const [buffering, setBuffering] = useState(false);
  const [gaveUp, setGaveUp] = useState(false); // the stream failed for good: no endless loader
  const pcm = useRef<PcmFollower | null>(null);
  const [pcmActive, setPcmActive] = useState(false);
  const applyRef = useRef<(v: number) => void>(() => undefined);

  const setCurrent = useCallback((c: Current | null) => {
    cur.current = c;
    localPlayback.active = !!c;
    setCurrentState(c);
  }, []);

  const element = useCallback((): HTMLMediaElement | null => {
    const c = cur.current;
    if (!c) return null;
    if (c.mode === "audio") return audioRef.current;
    if (c.mode === "direct") return videoRef.current;
    return null;
  }, []);

  const report = useCallback(
    (state: Partial<BrowserPlayerState> | null) => {
      if (ownerRef.current) send({ type: "player_state", state });
    },
    [send],
  );

  const snapshot = useCallback((): BrowserPlayerState | null => {
    const c = cur.current;
    if (!c) return null;
    const base = {
      provider: c.provider,
      uri: c.uri,
      mode: c.mode === "audio" ? undefined : c.mode,
      item_id: c.meta?.id,
      title: c.meta?.title,
      subtitle: c.meta?.subtitle ?? c.meta?.channel,
      artwork: c.meta?.artwork ?? null,
      queue: c.meta?.queue,
      volume: volume.current,
      position_ts: Date.now(),
    };
    if (c.mode === "embed") {
      const p = yt.current;
      if (!p || typeof p.getPlayerState !== "function") return { ...base, status: "loading" };
      const st = p.getPlayerState();
      const status = st === YT.PlayerState.PLAYING ? "playing" : st === YT.PlayerState.ENDED ? "ended" : st === YT.PlayerState.BUFFERING || st === -1 ? "loading" : "paused";
      return { ...base, status, position_ms: Math.round(p.getCurrentTime() * 1000), duration_ms: Math.round(p.getDuration() * 1000) };
    }
    const el = element();
    if (!el) return { ...base, status: "loading" };
    const position = c.mode === "direct" ? offset.current * 1000 + el.currentTime * 1000 : el.currentTime * 1000;
    const duration = c.mode === "direct" ? directDuration.current : Number.isFinite(el.duration) ? el.duration * 1000 : 0;
    const reconnecting = retry.current.active;
    const status = reconnecting
      ? "loading"
      : el.error
        ? "error"
        : el.ended
          ? "ended"
          : el.paused
            ? want.current ? "loading" : "paused" // waiting for data, or for a tap (autoplay)
            : el.readyState < 3
              ? "loading"
              : "playing";
    return {
      ...base,
      status,
      position_ms: Math.round(reconnecting ? lastPos.current : position),
      duration_ms: Math.round(duration),
      error: status === "error" ? "Stream unavailable" : undefined,
    };
  }, [element]);

  const pushState = useCallback(() => {
    const s = snapshot();
    if (s) report(s);
  }, [snapshot, report]);

  // Periodic real-state reports while something is loaded.
  useEffect(() => {
    if (!owner || !current) return;
    const id = window.setInterval(pushState, 2000);
    return () => clearInterval(id);
  }, [owner, current, pushState]);

  const applyVolume = useCallback(
    (v: number) => {
      const effective = quiet.current === "duck" ? Math.round((v * (audioSettings?.ducking_level ?? 20)) / 100) : v;
      const mute = quiet.current === "mute";
      // While Web Audio plays the sound, the elements stay muted (they only show and keep time).
      const viaPcm = !!pcm.current?.active;
      for (const el of [audioRef.current, videoRef.current]) {
        if (!el) continue;
        el.volume = effective / 100;
        if (el.muted !== (mute || viaPcm)) el.muted = mute || viaPcm;
      }
      pcm.current?.setVolume(mute ? 0 : effective / 100);
      const p = yt.current;
      p?.setVolume?.(effective);
      if (mute) p?.mute?.();
      else if (p?.isMuted?.()) p.unMute?.();
    },
    [audioSettings?.ducking_level],
  );
  applyRef.current = applyVolume;

  // The Web Audio path (iOS): created once, told what to follow by playAudio/playDirect.
  useEffect(() => {
    if (!pcmWanted()) return;
    outputContext(); // now, so the first tap on the page (the one the microphone asks for) starts it
    const f = new PcmFollower({ context: outputContext });
    f.onActive = (on) => {
      setPcmActive(on);
      applyRef.current(volume.current);
    };
    f.onReport = (detail) => send({ type: "wake", event: "media_audio", detail });
    pcm.current = f;
    return () => {
      f.stop();
      pcm.current = null;
    };
  }, [send]);

  /** play(), turning an autoplay refusal into a "tap to keep listening" prompt. */
  const start = useCallback((el: HTMLMediaElement) => {
    el.play()
      .then(() => setNeedsTap(false))
      .catch((e: DOMException) => {
        if (e.name === "NotAllowedError") setNeedsTap(true);
        // Other failures surface as the element's "error" event, which reconnects.
      });
  }, []);

  const clearRetry = useCallback(() => {
    clearTimeout(retry.current.timer);
    clearTimeout(stall.current);
    retry.current = { count: 0, timer: undefined, active: false };
  }, []);

  const silenceAll = useCallback(() => {
    pcm.current?.stop();
    for (const el of [audioRef.current, videoRef.current]) {
      if (!el) continue;
      el.pause();
      if (el.getAttribute("src")) {
        el.removeAttribute("src");
        el.load(); // abort the download
      }
    }
    yt.current?.destroy();
    yt.current = null;
    ytHost.current?.replaceChildren();
  }, []);

  /** Radio: the server measures the very bytes it relays to us (stream id `rid`). */
  const pollLive = useCallback((rid: string) => {
    clearInterval(livePoll.current);
    levels.current = null;
    levelsFor.current = rid;
    const tick = async () => {
      try {
        const have = levels.current ? levels.current.start + levels.current.data.length / levels.current.bands : 0;
        const r = await api.get<{ fps: number; bands: number; start: number; data: string }>(`/api/levels/live/${rid}?from=${have}`);
        if (levelsFor.current !== rid) return;
        const chunk = decodeLevels(r.data);
        levels.current = levels.current ? appendLevels(levels.current, r.start, chunk) : { fps: r.fps, bands: r.bands, start: r.start, data: chunk };
      } catch {
        /* not started yet / gone */
      }
    };
    livePoll.current = window.setInterval(tick, 1000);
  }, []);

  const playAudio = useCallback(
    (provider: "radio" | "local", uri: string, startMs = 0) => {
      const a = audioRef.current!;
      // Radio goes through Lumi: http-only stations work on https, and the waves can be measured.
      let src = uri.startsWith("/") ? authedUrl(uri) : uri;
      if (provider === "radio") {
        const rid = Math.random().toString(36).slice(2, 12) + Date.now().toString(36);
        src = authedUrl(`/api/radio/stream?url=${encodeURIComponent(uri)}&rid=${rid}`);
        pollLive(rid);
      }
      a.src = src;
      lastPos.current = startMs;
      if (startMs > 0) a.addEventListener("loadedmetadata", () => (a.currentTime = startMs / 1000), { once: true });
      const source: PcmSource =
        provider === "radio"
          ? { key: src, live: true, url: (_t, rate) => authedUrl(`/api/radio/stream?url=${encodeURIComponent(uri)}&pcm=${rate}`) }
          : { key: src, live: false, url: (t, rate) => authedUrl(withParams(uri, { pcm: String(rate), t: t.toFixed(2) })) };
      pcm.current?.follow(uri.startsWith("/") || provider === "radio" ? a : null, source);
      applyVolume(volume.current);
      start(a);
    },
    [applyVolume, start, pollLive],
  );

  const playDirect = useCallback(
    (id: string, startMs = 0) => {
      const v = videoRef.current!;
      offset.current = Math.max(0, Math.floor(startMs / 1000));
      lastPos.current = offset.current * 1000;
      if (!directDuration.current) {
        api
          .get<{ duration: number | null }>(`/api/youtube/info/${id}`)
          .then((i) => {
            if (cur.current?.uri === id && i.duration) directDuration.current = i.duration * 1000;
          })
          .catch(() => undefined);
      }
      // WebKit (iPad, iPhone, Safari) needs HLS; everything else gets one fragmented MP4.
      v.src = prefersHls
        ? authedUrl(`/api/youtube/hls/${encodeURIComponent(id)}/index.m3u8?t=${offset.current}`)
        : authedUrl(`/api/youtube/stream/${encodeURIComponent(id)}?t=${offset.current}`);
      const f = pcm.current;
      if (f) {
        const from = offset.current;
        f.follow(v, {
          key: v.src,
          live: false,
          clock: () => from + v.currentTime,
          url: (t, rate) => authedUrl(`/api/youtube/pcm/${encodeURIComponent(id)}?t=${t.toFixed(2)}&rate=${rate}`),
        });
        if (prefersHls) calibrate(v, id, from, f);
      }
      applyVolume(volume.current);
      start(v);
    },
    [applyVolume, start],
  );

  const playEmbed = useCallback(
    async (id: string, startMs = 0) => {
      await loadYouTubeApi();
      if (cur.current?.uri !== id) return;
      yt.current?.destroy();
      const host = document.createElement("div");
      ytHost.current!.replaceChildren(host);
      yt.current = new YT.Player(host, {
        host: "https://www.youtube-nocookie.com",
        videoId: id,
        width: "100%",
        height: "100%",
        playerVars: { autoplay: 1, controls: 0, rel: 0, modestbranding: 1, playsinline: 1, iv_load_policy: 3, disablekb: 1, start: Math.floor(startMs / 1000) },
        events: {
          onReady: (e) => {
            e.target.setVolume(volume.current);
            e.target.playVideo();
            // Autoplay refused (no tap yet): the player just sits there.
            // A slow load looks the same at first: try once more before asking for a tap.
            const stuck = () => {
              const st = yt.current?.getPlayerState?.();
              return cur.current?.uri === id && want.current && (st === -1 || st === YT.PlayerState.CUED);
            };
            window.setTimeout(() => {
              if (!stuck()) return;
              yt.current?.playVideo();
              window.setTimeout(() => stuck() && setNeedsTap(true), 2500);
            }, 2500);
          },
          onStateChange: (e) => {
            if (e.data === YT.PlayerState.PLAYING) {
              setNeedsTap(false);
              setFrameShown(true);
            }
            setBuffering(e.data === YT.PlayerState.BUFFERING);
            // End of a queued video: advance to the next item (the embed fires no media "ended").
            if (e.data === YT.PlayerState.ENDED && (cur.current?.meta?.queue?.length ?? 0) > 1) {
              playerBus.emit({ type: "player", action: "next" });
              return;
            }
            pushState();
          },
          onError: () => {
            const c = cur.current;
            if (!c || c.uri !== id) return;
            // YouTube blocks most embeds on local addresses (error 150/153): stream it through Lumi instead.
            embedRefused.add(id);
            const position = Math.round((yt.current?.getCurrentTime?.() ?? 0) * 1000) || startMs;
            yt.current?.destroy();
            yt.current = null;
            ytHost.current?.replaceChildren();
            setCurrent({ ...c, mode: "direct" });
            playDirect(id, position);
          },
        },
      });
    },
    [playDirect, pushState, setCurrent],
  );

  /** Reconnect a dropped stream at the position it reached. */
  const scheduleRetry = useCallback(() => {
    const c = cur.current;
    if (!c || c.mode === "embed" || !want.current) return;
    const r = retry.current;
    clearTimeout(stall.current);
    // A stream that never started is just unavailable: don't keep the user waiting.
    if (r.count >= (played.current ? RETRY_LIMIT : 2)) {
      r.active = false;
      setGaveUp(true);
      pushState();
      // YouTube and radio: the server says it isn't working and puts on another result.
      if ((c.provider === "youtube" || c.provider === "radio") && ownerRef.current) {
        send({ type: "stream_failed", provider: c.provider, uri: c.uri, title: c.meta?.title ?? "" });
      } else {
        notify(c.provider === "radio" ? "This station isn't responding" : "Playback stopped: the stream isn't responding", "error");
      }
      return;
    }
    r.active = true;
    setGaveUp(false);
    const delay = Math.min(15_000, 1000 * 2 ** r.count);
    r.count += 1;
    clearTimeout(r.timer);
    r.timer = window.setTimeout(() => {
      if (cur.current !== c || !want.current) return;
      if (c.mode === "direct") playDirect(c.uri, lastPos.current);
      else playAudio(c.provider as "radio" | "local", c.uri, c.provider === "radio" ? 0 : lastPos.current);
    }, delay);
    pushState();
  }, [notify, playAudio, playDirect, pushState]);

  const stop = useCallback(
    (tell = true) => {
      want.current = false;
      clearRetry();
      silenceAll();
      clearInterval(livePoll.current);
      levels.current = null;
      levelsFor.current = "";
      directDuration.current = 0;
      setNeedsTap(false);
      setCurrent(null);
      useDisplay.getState().set({ videoFull: false });
      if (tell) report(null);
    },
    [clearRetry, silenceAll, setCurrent, report],
  );

  const load = useCallback(
    (cmd: PlayerCommand) => {
      if (!cmd.provider || !cmd.uri) return;
      silenceAll();
      clearRetry();
      want.current = true;
      played.current = false;
      directDuration.current = 0;
      setNeedsTap(false);
      setFrameShown(false);
      setBuffering(false);
      setGaveUp(false);
      const startMs = Math.max(0, Number(cmd.start_ms ?? 0));
      clearInterval(livePoll.current);
      levels.current = null;
      levelsFor.current = "";
      const trackLevels = cmd.provider === "youtube" ? `/api/levels/youtube/${encodeURIComponent(cmd.uri)}` : cmd.provider === "local" ? `/api/levels/local/${encodeURIComponent(cmd.uri.split("/").pop() ?? "")}` : null;
      if (trackLevels) {
        const key = cmd.uri;
        levelsFor.current = key;
        // The server measures the song progressively (far faster than it plays): read on
        // until it's complete, and try again if it couldn't measure yet.
        const fetchLevels = (failures: number) => {
          if (levelsFor.current !== key) return;
          const have = levels.current ? levels.current.start + levels.current.data.length / levels.current.bands : 0;
          api
            .get<{ fps: number; bands: number; start: number; data: string; done: boolean }>(`${trackLevels}?from=${have}`)
            .then((r) => {
              if (levelsFor.current !== key) return;
              const chunk = decodeLevels(r.data);
              levels.current = levels.current ? appendLevels(levels.current, r.start, chunk, Infinity) : { fps: r.fps, bands: r.bands, start: r.start, data: chunk };
              if (!r.done) window.setTimeout(() => fetchLevels(0), 1500);
            })
            .catch(() => {
              if (failures < 4) window.setTimeout(() => fetchLevels(failures + 1), 3000 * (failures + 1));
            });
        };
        fetchLevels(0);
      }
      // Remember where we are in a playlist queue, whatever the provider.
      const qi = (cmd.meta?.queue ?? []).findIndex((q) => q.id === cmd.meta?.id);
      if (qi >= 0) queueIndex.current = qi;
      if (cmd.provider === "youtube") {
        const mode = cmd.mode === "direct" || embedRefused.has(cmd.uri) ? "direct" : "embed";
        setCurrent({ provider: "youtube", uri: cmd.uri, mode, meta: cmd.meta });
        if (!cmd.resume) {
          useDisplay.getState().set({ videoFull: false });
          navigate("auto");
        }
        if (mode === "direct") playDirect(cmd.uri, startMs);
        else playEmbed(cmd.uri, startMs).catch((e) => notify((e as Error).message, "error"));
      } else {
        setCurrent({ provider: cmd.provider, uri: cmd.uri, mode: "audio", meta: cmd.meta });
        playAudio(cmd.provider, cmd.uri, startMs);
      }
      setTimeout(pushState, 300);
    },
    [silenceAll, clearRetry, setCurrent, navigate, playDirect, playEmbed, playAudio, notify, pushState],
  );

  // Commands from the server.
  const handle = useCallback(
    async (cmd: PlayerCommand) => {
      const c = cur.current;
      const el = element();
      try {
        if (cmd.action === "load") return load(cmd);
        if (!c && cmd.action !== "volume") return;
        switch (cmd.action) {
          case "play":
            want.current = true;
            if (c?.mode === "embed") yt.current?.playVideo();
            else if (c?.provider === "radio") playAudio("radio", c.uri); // back to the live edge
            else if (el && (el.error || !el.getAttribute("src") || retry.current.active)) {
              clearRetry();
              c?.mode === "direct" ? playDirect(c.uri, lastPos.current) : playAudio("local", c!.uri, lastPos.current);
            } else if (el) start(el);
            break;
          case "pause":
            want.current = false;
            clearRetry();
            c?.mode === "embed" ? yt.current?.pauseVideo() : el?.pause();
            break;
          case "toggle":
            playerBus.emit({ type: "player", action: want.current ? "pause" : "play" });
            return;
          case "stop":
            stop();
            return;
          case "seek": {
            const ms = Math.max(0, Number(cmd.value ?? 0));
            if (c?.mode === "embed") yt.current?.seekTo(ms / 1000, true);
            else if (c?.mode === "direct") {
              want.current = true;
              clearRetry();
              playDirect(c.uri, ms); // the stream restarts at the new position
            } else if (el) el.currentTime = ms / 1000;
            break;
          }
          case "volume":
            volume.current = Math.max(0, Math.min(100, Number(cmd.value ?? volume.current)));
            applyVolume(volume.current);
            break;
          case "next":
          case "previous": {
            const queue = c?.meta?.queue ?? [];
            if (!c || queue.length < 2) {
              notify("Skipping isn't available for this source");
              return;
            }
            queueIndex.current = (queueIndex.current + (cmd.action === "next" ? 1 : -1) + queue.length) % queue.length;
            load(queueLoad(queue[queueIndex.current], c.meta));
            return;
          }
          default:
            notify(`${cmd.action} isn't supported for this source`);
            return;
        }
        setTimeout(pushState, 300);
      } catch (e) {
        notify((e as Error).message, "error");
      }
    },
    [element, load, playAudio, playDirect, clearRetry, start, stop, applyVolume, notify, pushState],
  );

  useEffect(() => {
    if (!owner) return;
    return playerBus.on((cmd) => void handle(cmd));
  }, [owner, handle]);

  // Pick up what was playing before a reload/reboot (offered by the server on connect).
  useEffect(() => {
    if (!owner) return;
    const take = () => {
      const cmd = offered;
      offered = null;
      if (cmd && !cur.current) load(cmd);
    };
    take();
    offerListeners.add(take);
    return () => {
      offerListeners.delete(take);
    };
  }, [owner, load]);

  // Lost ownership (another display took over): go quiet unless it comes back right away
  // (after a server restart this display claims it back when it is the one playing).
  useEffect(() => {
    if (owner || !cur.current) return;
    const id = window.setTimeout(() => stop(false), 5000);
    return () => clearTimeout(id);
  }, [owner, stop]);

  // What the waves read: the browser's own analysis when it can, else the server's measurements.
  useEffect(() => {
    levelFeed.read = (out) => {
      const c = cur.current;
      if (!c || !want.current) return false;
      const el = element();
      if (el && !el.paused && readBands(out)) return true;
      let t: number;
      if (c.mode === "embed") {
        const p = yt.current;
        if (!p || typeof p.getPlayerState !== "function" || p.getPlayerState() !== YT.PlayerState.PLAYING) return false;
        t = p.getCurrentTime();
      } else {
        if (!el || el.paused || el.readyState < 3) return false;
        t = (c.mode === "direct" ? offset.current : 0) + el.currentTime;
      }
      return sampleLevels(levels.current, t, out);
    };
    return () => {
      levelFeed.read = null;
    };
  }, [element]);

  // Lock screen / control center (iPad) and hardware media keys.
  useEffect(() => {
    const ms = typeof navigator !== "undefined" ? navigator.mediaSession : undefined;
    if (!ms || !owner) return;
    if (!current) {
      ms.metadata = null;
      ms.playbackState = "none";
      return;
    }
    const art = artUrl(current.meta?.artwork ?? null);
    try {
      ms.metadata = new MediaMetadata({
        title: current.meta?.title ?? "",
        artist: current.meta?.subtitle ?? current.meta?.channel ?? "",
        artwork: art ? [{ src: new URL(art, location.href).href, sizes: "512x512" }] : [],
      });
    } catch {
      /* MediaMetadata unsupported */
    }
    const on = (action: MediaSessionAction, fn: (() => void) | null) => {
      try {
        ms.setActionHandler(action, fn);
      } catch {
        /* action unsupported */
      }
    };
    on("play", () => playerBus.emit({ type: "player", action: "play" }));
    on("pause", () => playerBus.emit({ type: "player", action: "pause" }));
    const skip = (current.meta?.queue?.length ?? 0) > 1;
    on("nexttrack", skip ? () => playerBus.emit({ type: "player", action: "next" }) : null);
    on("previoustrack", skip ? () => playerBus.emit({ type: "player", action: "previous" }) : null);
    return () => {
      for (const a of ["play", "pause", "nexttrack", "previoustrack"] as MediaSessionAction[]) on(a, null);
    };
  }, [owner, current]);

  // Ducking. This display's own conversation is known here at once (no server round trip) and lasts
  // until it ends: silent while the microphone records, lowered while Lumi thinks and answers.
  // iOS can't lower an element's volume, so there the music stays muted until the conversation ends.
  useEffect(() => {
    let next: Quiet = "none";
    if (audioSettings?.ducking_enabled) {
      if (talk === "listening") next = "mute";
      else if (talk !== "off") next = canSetVolume() || pcmActive ? "duck" : "mute";
      else if (assistant === "listening" || assistant === "speaking") next = "duck"; // another source (device agent)
      else if (hush && canSetVolume()) next = "duck"; // someone spoke up over the music
    }
    if (next === quiet.current) return;
    const unmuted = quiet.current === "mute";
    quiet.current = next;
    applyVolume(volume.current);
    if (!unmuted) return;
    // WebKit may pause an element unmuted without a tap: pick it back up (or ask for a tap).
    const id = window.setTimeout(() => {
      const el = element();
      if (el && want.current && el.paused && !el.ended) start(el);
    }, 400);
    return () => clearTimeout(id);
  }, [talk, assistant, hush, audioSettings?.ducking_enabled, applyVolume, element, start, pcmActive]);

  // ------------------------------------------------------------------ element events
  const onPlaying = (e: SyntheticEvent<HTMLMediaElement>) => {
    clearTimeout(stall.current);
    setBuffering(false);
    if (e.currentTarget === videoRef.current) setFrameShown(true);
    played.current = true;
    retry.current.count = 0;
    retry.current.active = false;
    setNeedsTap(false);
    void attachAnalyser(e.currentTarget);
    pushState();
  };
  const onTimeUpdate = (e: SyntheticEvent<HTMLMediaElement>) => {
    const el = e.currentTarget;
    if (el.currentTime > 0) lastPos.current = (cur.current?.mode === "direct" ? offset.current * 1000 : 0) + el.currentTime * 1000;
    if (!el.paused && el.readyState >= 3) {
      // Time moves on: it isn't stuck, whatever "stalled"/"waiting" said before.
      clearTimeout(stall.current);
      setBuffering(false);
    }
  };
  // "stalled" only means the network paused (playback may go on from the buffer); "waiting" means it stopped.
  const onStalled = () => {
    clearTimeout(stall.current);
    stall.current = window.setTimeout(() => want.current && scheduleRetry(), STALL_MS);
  };
  const onWaiting = () => {
    setBuffering(true);
    clearTimeout(stall.current);
    stall.current = window.setTimeout(() => want.current && scheduleRetry(), STALL_MS);
  };
  const onError = () => {
    if (cur.current && want.current) scheduleRetry();
    else pushState();
  };
  const onEnded = () => {
    const c = cur.current;
    if (!c) return;
    const el = element();
    // A live station never ends, and a video/track that stops early lost its connection.
    const duration = c.mode === "direct" ? directDuration.current : el && Number.isFinite(el.duration) ? el.duration * 1000 : 0;
    const early = c.provider === "radio" || (duration > 0 && lastPos.current < duration - 4000);
    if (early && want.current) return scheduleRetry();
    if ((c.meta?.queue?.length ?? 0) > 1) return void handle({ type: "player", action: "next" });
    want.current = false;
    pushState();
  };
  const sessionState = (state: MediaSessionPlaybackState) => {
    if (typeof navigator !== "undefined" && navigator.mediaSession) navigator.mediaSession.playbackState = state;
  };
  const mediaEvents = {
    onPlaying,
    onTimeUpdate,
    onWaiting,
    onStalled,
    onError,
    onEnded,
    onPause: () => (setBuffering(false), sessionState("paused"), pushState()),
    onPlay: () => (sessionState("playing"), pushState()),
  };

  const resumeTap = () => {
    setNeedsTap(false);
    const c = cur.current;
    if (!c) return;
    want.current = true;
    if (c.mode === "embed") yt.current?.playVideo();
    else {
      const el = element();
      if (el) start(el);
    }
  };

  // ------------------------------------------------------------------ video placement
  const isVideo = current?.provider === "youtube";
  let place: "hidden" | "pip" | "slot" | "full" = "hidden";
  // Home shows the video like any other media, in its now-playing card (the sound keeps going);
  // other screens (search, weather…) keep it in a small corner window.
  if (isVideo) place = screen === "home" ? "hidden" : screen !== "auto" ? "pip" : full ? "full" : slot ? "slot" : "hidden";
  const pipW = Math.min(viewport.w * 0.36, 448);
  const pipH = pipW * 0.5625;
  const rect: Rect & { radius: number } =
    place === "full"
      ? { top: 0, left: 0, width: viewport.w, height: viewport.h, radius: 0 }
      : place === "slot" && slot
        ? { ...slot, radius: 24 }
        : place === "pip"
          ? { top: viewport.h - pipH - 16, left: viewport.w - pipW - 16, width: pipW, height: pipH, radius: 20 }
          : { top: viewport.h / 2, left: viewport.w / 2, width: 1, height: 1, radius: 0 };

  return (
    <>
      <audio ref={audioRef} preload="none" {...mediaEvents} hidden />
      <motion.div
        aria-hidden={place === "hidden"}
        className="fixed z-20 overflow-hidden bg-black"
        initial={false}
        animate={{ top: rect.top, left: rect.left, width: rect.width, height: rect.height, borderRadius: rect.radius, opacity: place === "hidden" ? 0 : 1 }}
        style={{
          pointerEvents: place === "hidden" ? "none" : "auto",
          boxShadow: place === "pip" || place === "slot" ? "0 30px 80px -20px rgb(0 0 0 / .7)" : undefined,
        }}
        transition={{ type: "spring", stiffness: 220, damping: 30 }}
      >
        <div ref={ytHost} className={`pointer-events-none h-full w-full [&>iframe]:h-full [&>iframe]:w-full ${current?.mode === "embed" ? "" : "hidden"}`} />
        <video
          ref={videoRef}
          playsInline
          preload="none"
          poster={current?.mode === "direct" ? artUrl(current.meta?.artwork ?? null) ?? undefined : undefined}
          className={`pointer-events-none h-full w-full object-contain ${current?.mode === "direct" ? "" : "hidden"}`}
          {...mediaEvents}
        />
        {isVideo && place !== "hidden" && current && (
          <VideoCover
            artwork={current.meta?.artwork ?? `https://i.ytimg.com/vi/${current.uri}/hqdefault.jpg`}
            cover={!frameShown}
            spinning={(!frameShown || buffering) && !needsTap && !gaveUp}
            label={t(lang, "loading")}
          />
        )}
        {isVideo && place === "full" && <VideoControls lang={lang} onClose={() => stop()} />}
        {isVideo && place === "pip" && <PipControls lang={lang} onExpand={() => navigate("auto")} onClose={() => stop()} />}
        {isVideo && place === "slot" && <SlotControls lang={lang} />}
      </motion.div>

      <AnimatePresence>
        {needsTap && current && owner && (
          <motion.button
            type="button"
            className="fixed inset-0 z-[45] flex items-end justify-center pb-[max(2rem,env(safe-area-inset-bottom))]"
            onClick={resumeTap}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
          >
            <Glass strong className="flex items-center gap-4 rounded-full py-3 pl-3 pr-6 text-white">
              <span className="grid h-12 w-12 place-items-center rounded-full bg-white text-black">
                <Play className="h-6 w-6 translate-x-0.5 fill-current" />
              </span>
              <span className="min-w-0 text-left">
                <span className="block text-base font-semibold">{t(lang, "tapToResume")}</span>
                <span className="block max-w-[60vw] truncate text-sm text-white/70">{current.meta?.title}</span>
              </span>
            </Glass>
          </motion.button>
        )}
      </AnimatePresence>
    </>
  );
}

/**
 * Until the video shows its first frame: the thumbnail fills the frame with a loader.
 * Afterwards, a loader only while it waits for data (shown after a short delay).
 */
function VideoCover({ artwork, cover, spinning, label }: { artwork: string; cover: boolean; spinning: boolean; label: string }) {
  const src = artUrl(artwork);
  return (
    <AnimatePresence>
      {(cover || spinning) && (
        <motion.div
          key="cover"
          className="pointer-events-none absolute inset-0 grid place-items-center"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1, transition: { duration: 0.25, delay: cover ? 0 : 0.6 } }}
          exit={{ opacity: 0, transition: { duration: 0.45 } }}
        >
          {cover && src && (
            <>
              <img src={src} alt="" aria-hidden className="absolute inset-0 h-full w-full scale-110 object-cover opacity-60 blur-2xl" />
              <img src={src} alt="" aria-hidden className="absolute inset-0 h-full w-full object-contain" />
              <div className="absolute inset-0 bg-black/35" />
            </>
          )}
          {!cover && <div className="absolute inset-0 bg-black/25" />}
          <div role="status" aria-label={label} className="relative flex flex-col items-center gap-3">
            <span className="relative grid h-16 w-16 place-items-center rounded-full bg-black/45 shadow-2xl ring-1 ring-white/15 backdrop-blur-md">
              <span className="absolute inset-1.5 animate-spin rounded-full border-[3px] border-white/20 border-t-white" />
            </span>
            {cover && <span className="text-sm font-medium text-white/90 [text-shadow:0_1px_8px_rgb(0_0_0/.6)]">{label}</span>}
          </div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

/** Floating glass controls over the full-screen video; they hide after inactivity. */
function VideoControls({ lang, onClose }: { lang: Parameters<typeof t>[0]; onClose: () => void }) {
  const media = useDisplay((s) => s.media);
  const set = useDisplay((s) => s.set);
  const np = nowPlaying(media);
  const [visible, setVisible] = useState(true);
  const timer = useRef<number>();
  const poke = useCallback(() => {
    setVisible(true);
    clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setVisible(false), 3500);
  }, []);
  useEffect(() => {
    poke();
    return () => clearTimeout(timer.current);
  }, [poke]);

  const playing = np?.status === "playing" || np?.status === "loading";
  return (
    <div className="absolute inset-0" onPointerMove={poke} onPointerDown={poke} onKeyDown={poke} role="presentation">
      <AnimatePresence>
        {visible && np && (
          <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.3 }} className="absolute inset-0 bg-gradient-to-t from-black/60 via-transparent to-black/30">
            <div className="absolute left-[max(1rem,env(safe-area-inset-left))] right-[max(1rem,env(safe-area-inset-right))] top-[max(1rem,env(safe-area-inset-top))] flex items-center justify-between gap-3">
              <p className="min-w-0 truncate text-[clamp(1rem,2.4vmin,1.5rem)] font-semibold text-white drop-shadow">
                {np.title} <span className="font-normal text-white/60">· {np.subtitle}</span>
              </p>
              <div className="flex gap-2">
                <IconButton label={t(lang, "exitFullscreen")} size="sm" className="glass" onClick={() => set({ videoFull: false })}>
                  <Minimize2 className="h-5 w-5" />
                </IconButton>
                <IconButton label={t(lang, "closeVideo")} size="sm" className="glass" onClick={onClose}>
                  <X className="h-5 w-5" />
                </IconButton>
              </div>
            </div>
            <Glass className="absolute bottom-[max(1rem,env(safe-area-inset-bottom))] left-1/2 flex w-[min(52rem,calc(100vw-2rem))] -translate-x-1/2 items-center gap-3 rounded-full px-4 py-1 text-white">
              <IconButton label={playing ? "Pause" : "Play"} size="sm" onClick={() => playerBus.emit({ type: "player", action: playing ? "pause" : "play" })}>
                {playing ? <Pause className="h-6 w-6 fill-current" /> : <Play className="h-6 w-6 fill-current" />}
              </IconButton>
              <Progress np={np} className="flex-1" />
              <VolumeControl np={np} className="hidden w-44 sm:flex" />
            </Glass>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

const REVEAL_MS = 3000;

/**
 * Controls over the video stay out of the picture until it is touched or clicked (or a mouse moves
 * over it); then they show for a few seconds. While hidden they don't take taps, so the first tap
 * only shows them. A keyboard focus shows them too.
 */
function useReveal() {
  const [shown, setShown] = useState(false);
  const timer = useRef<number>();
  const reveal = useCallback(() => {
    setShown(true);
    clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setShown(false), REVEAL_MS);
  }, []);
  useEffect(() => () => clearTimeout(timer.current), []);
  const handlers = { onPointerDown: reveal, onPointerMove: (e: ReactPointerEvent) => e.pointerType === "mouse" && reveal(), onFocus: reveal };
  const fade = `transition-opacity duration-300 focus-within:opacity-100 ${shown ? "opacity-100" : "pointer-events-none opacity-0"}`;
  return { shown, handlers, fade };
}

/** Video card inside the player screen: tap the video to show the full-screen button. */
function SlotControls({ lang }: { lang: Parameters<typeof t>[0] }) {
  const set = useDisplay((s) => s.set);
  const { handlers, fade } = useReveal();
  return (
    <div className="absolute inset-0" role="presentation" {...handlers}>
      <div className={`absolute bottom-3 right-3 ${fade}`}>
        <IconButton label={t(lang, "fullscreen")} size="sm" className="glass" onClick={() => set({ videoFull: true })}>
          <Maximize2 className="h-5 w-5" />
        </IconButton>
      </div>
    </div>
  );
}

/** Small video window over other screens: tap it to show its full-screen and close buttons. */
function PipControls({ lang, onExpand, onClose }: { lang: Parameters<typeof t>[0]; onExpand: () => void; onClose: () => void }) {
  const { handlers, fade } = useReveal();
  return (
    <div className="absolute inset-0" role="presentation" {...handlers}>
      <div className={`absolute right-2 top-2 flex gap-1 ${fade}`}>
        <IconButton label={t(lang, "fullscreen")} size="sm" className="glass" onClick={onExpand}>
          <Maximize2 className="h-4 w-4" />
        </IconButton>
        <IconButton label={t(lang, "closeVideo")} size="sm" className="glass" onClick={onClose}>
          <X className="h-4 w-4" />
        </IconButton>
      </div>
    </div>
  );
}
