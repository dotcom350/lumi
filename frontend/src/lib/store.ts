import { create } from "zustand";

import type { WakeStatus } from "@/display/wake/listener";

import type { SocketStatus } from "./socket";
import type { AssistantState, Device, MediaSnapshot, Settings, Timer } from "./types";

export type Talk = "off" | "listening" | "thinking" | "speaking";
export type Screen = "auto" | "home" | "weather" | "search" | "timers" | "queue";
export type SearchTab = "all" | "spotify" | "youtube" | "radio" | "local";
export interface Rect {
  top: number;
  left: number;
  width: number;
  height: number;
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
  /** Tab the search screen opens on (home tiles). */
  searchTab: SearchTab | null;
  toast: { id: number; message: string; tone: "info" | "error" } | null;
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
  searchTab: null,
  toast: null,
  set: (patch) => set(patch),
  navigate: (screen) => set({ screen, sleeping: false }),
  notify: (message, tone = "info") => set({ toast: { id: Date.now(), message, tone } }),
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
