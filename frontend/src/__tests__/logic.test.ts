import { describe, expect, it } from "vitest";

import { nowPlaying } from "@/display/media";
import { isNight } from "@/lib/appearance";
import { livePosition } from "@/lib/store";
import { formatClock } from "@/lib/time";
import type { MediaSnapshot, Settings } from "@/lib/types";

describe("livePosition", () => {
  it("extrapolates only while playing", () => {
    expect(livePosition({ position_ms: 1000, position_ts: 0, status: "playing" }, 500)).toBe(1500);
    expect(livePosition({ position_ms: 1000, position_ts: 0, status: "paused" }, 500)).toBe(1000);
  });
});

describe("isNight", () => {
  const base = { night_mode: "auto", night_start: "22:30", night_end: "06:30" } as Settings["appearance"];
  it("handles windows crossing midnight", () => {
    expect(isNight(base, new Date(2026, 0, 1, 23, 0))).toBe(true);
    expect(isNight(base, new Date(2026, 0, 1, 5, 0))).toBe(true);
    expect(isNight(base, new Date(2026, 0, 1, 12, 0))).toBe(false);
  });
  it("respects forced modes", () => {
    expect(isNight({ ...base, night_mode: "on" }, new Date(2026, 0, 1, 12))).toBe(true);
    expect(isNight({ ...base, night_mode: "off" }, new Date(2026, 0, 1, 23))).toBe(false);
  });
});

describe("formatClock", () => {
  it("formats 24h and 12h", () => {
    const d = new Date(2026, 0, 1, 20, 5);
    expect(formatClock(d, "24h")).toMatchObject({ hour: "20", minute: "05" });
    expect(formatClock(d, "12h")).toMatchObject({ hour: "8", minute: "05", period: "PM" });
  });
});

describe("nowPlaying", () => {
  it("maps real Spotify engine state", () => {
    const media: MediaSnapshot = {
      active: "spotify",
      agent_online: true,
      capabilities: {},
      browser: null,
      mpv: null,
      spotify: {
        status: "playing",
        connected: true,
        position_ms: 22000,
        position_ts: 1,
        volume: 40,
        track: { uri: "spotify:track:x", name: "Old Scratch Blues", artists: ["Jack White"], album: "Boarding House Reach", duration_ms: 173000, artwork: null, kind: "track" },
      },
    };
    const np = nowPlaying(media)!;
    expect(np.title).toBe("Old Scratch Blues");
    expect(np.subtitle).toBe("Jack White");
    expect(np.engine).toBe("spotify");
  });
  it("returns null when nothing is loaded", () => {
    expect(nowPlaying({ active: null, agent_online: false, capabilities: {}, browser: null, mpv: null, spotify: { status: "disconnected", connected: false } })).toBeNull();
  });
});
