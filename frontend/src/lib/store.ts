import { create } from "zustand";

import type { WakeStatus } from "@/display/wake/listener";

import type { SocketStatus } from "./socket";
import type { AssistantState, Device, MediaSnapshot, Panel, Settings, Timer } from "./types";
import { noEmoji } from "./utils";

export type Talk = "off" | "listening" | "thinking" | "speaking";
export type Screen = "auto" | "home" | "weather" | "search" | "timers" | "queue";
export type SearchTab = "all" | "spotify" | "youtube" | "radio" | "local";
export interface Rect {
  top: number;
  left: number;
  width: number;
  height: number;
}

export interface Speech {
  /** Words heard so far, synced with playback. */
  text: string;
  /** Reply number: a new reply starts again from its first word. */
  turn: number;
  /** 0–1 of the reply played (when its length is known), else null. */
  progress: number | null;
  paused: boolean;
}

export interface SpeechControl {
  pause: () => void;
  resume: () => void;
  stop: () => void;
  /** Jump to this point of the reply (0 = from the start), when it can. */
  seek?: (fraction: number) => void;
}

/** The voice is reading (or holding, paused) a reply that has controls. */
export function voiceActive(s: { talk: string; speechCtl: SpeechControl | null; speech: Speech }) {
  return s.talk === "speaking" || (s.speechCtl !== null && (s.speech.paused || s.speech.progress == null || s.speech.progress < 0.999));
}

interface DisplayState {
  status: SocketStatus;
  device: Device | null;
  settings: Settings | null;
  media: MediaSnapshot | null;
  assistant: AssistantState;
  timers: Timer[];
  /** A timer just set by voice: shown big for a moment. */
  timerAdded: string | null;
  /** A timer or alarm that went off and is ringing now. */
  ringing: Timer | null;
  /** Timers and alarms shown full screen (asked by voice or a tap on one); stays until closed. */
  timerFull: boolean;
  micMuted: boolean;
  playbackOwner: boolean;
  screen: Screen;
  sleeping: boolean;
  levels: { mic: number; assistant: number; bands: number[] | null };
  /** Browser wake word ("Hey Jarvis") listening state on this display. */
  wake: WakeStatus;
  /** This display's own voice conversation, set locally (media goes quiet while it lasts). */
  talk: Talk;
  /** Music lowered for a moment because someone spoke up over it (so the wake word is heard). */
  hush: boolean;
  /** Where the player screen wants the video card (the video itself lives in BrowserPlayer). */
  videoSlot: Rect | null;
  videoFull: boolean;
  /** Night mode resting: a black screen with only the clock (nothing else drawn over it). */
  nightRest: boolean;
  /** Tab the search screen opens on (home tiles). */
  searchTab: SearchTab | null;
  toast: { id: number; message: string; tone: "info" | "error" } | null;
  /** A full-screen panel the assistant opened (a skill being read, Market View). */
  panel: Panel | null;
  /** What the assistant has said so far of its current reply, in step with the audio (captions, word lighting). */
  speech: Speech;
  /** Pause / resume / stop the reply being spoken (set by whoever plays it). */
  speechCtl: SpeechControl | null;
  /** Hand gestures: off, on (camera running) or a hand in view. */
  gestures: "off" | "on" | "hand";
  /** The screen to go back to once a conversation that opened another one (weather) is over. */
  returnTo: Screen | null;
  set: (patch: Partial<DisplayState>) => void;
  navigate: (screen: Screen) => void;
  notify: (message: string, tone?: "info" | "error") => void;
}

export const useDisplay = create<DisplayState>((set) => ({
  status: "connecting",
  device: null,
  settings: null,
  media: null,
  assistant: { state: "idle" },
  timers: [],
  timerAdded: null,
  ringing: null,
  timerFull: false,
  micMuted: false,
  playbackOwner: false,
  screen: "auto",
  sleeping: false,
  levels: { mic: 0, assistant: 0, bands: null },
  wake: "off",
  talk: "off",
  hush: false,
  videoSlot: null,
  videoFull: false,
  nightRest: false,
  searchTab: null,
  toast: null,
  panel: null,
  gestures: "off",
  speech: { text: "", turn: 0, progress: null, paused: false },
  speechCtl: null,
  returnTo: null,
  set: (patch) => set(patch),
  navigate: (screen) => set({ screen, sleeping: false }),
  notify: (message, tone = "info") => set({ toast: { id: Date.now(), message: noEmoji(message), tone } }),
}));

/** Current playback position from a (position, timestamp) anchor reported by the real player. */
export function livePosition(state: { position_ms?: number; position_ts?: number; status?: string } | null | undefined, now = Date.now()) {
  if (!state || state.position_ms == null) return 0;
  if (state.status !== "playing" || state.position_ts == null) return state.position_ms;
  return state.position_ms + Math.max(0, now - state.position_ts);
}

/** Something is playing for this device (browser player, Spotify or the device agent's player). */
export function mediaPlaying(media: MediaSnapshot | null | undefined) {
  return media?.browser?.status === "playing" || media?.spotify?.status === "playing" || media?.mpv?.status === "playing";
}

/** Tools that keep an open panel up (they belong to it, or don't change the screen); any other closes it. */
const PANEL_TOOLS = new Set(["get_market", "run_skill", "get_time", "set_volume", "media_control", "now_playing", "list_timers", "end_conversation", "video_fullscreen", "night_mode", "set_timer", "set_alarm", "save_favorite", "stop_alarm", "lights", "cameras"]);

/** The assistant did something else (music, weather, a screen): the panel gives way. */
// A reading stays until it is closed on purpose: only these (another screen, a video) take its place.
const SCREEN_TOOLS = new Set(["show_screen", "get_weather", "play_youtube", "show_timers", "close_panel"]);

export function panelGivesWayTo(tool: string) {
  const { panel, set } = useDisplay.getState();
  if (panel?.kind === "reading" ? SCREEN_TOOLS.has(tool) : panel && !PANEL_TOOLS.has(tool)) set({ panel: null });
}
