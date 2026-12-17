import { useCallback } from "react";

import { api } from "@/lib/api";
import { useDisplay } from "@/lib/store";
import type { MediaSnapshot } from "@/lib/types";

export interface NowPlaying {
  provider: "spotify" | "youtube" | "radio" | "local";
  engine: "spotify" | "mpv" | "browser";
  status: "loading" | "playing" | "paused" | "idle" | "ended" | "error";
  /** The item's uri, when the active engine reports one (Spotify, browser; mpv does not). */
  uri?: string;
  kind?: string;
  title: string;
  subtitle: string;
  album?: string;
  artwork: string | null;
  position_ms: number;
  position_ts: number;
  duration_ms: number;
  volume: number;
  shuffle?: boolean;
  repeat?: "off" | "context" | "track";
  live?: boolean;
  isVideo: boolean;
  source?: string | null;
  error?: string | null;
}

/** Normalise the active provider's real state into one view model. */
export function nowPlaying(media: MediaSnapshot | null): NowPlaying | null {
  if (!media) return null;
  const active = media.active;
  const sp = media.spotify;
  if ((active === "spotify" || (!active && sp?.track)) && sp?.track) {
    return {
      provider: "spotify",
      engine: "spotify",
      status: sp.status === "playing" || sp.status === "loading" || sp.status === "paused" ? sp.status : "idle",
      uri: sp.track.uri,
      kind: sp.track.kind,
      title: sp.track.name,
      subtitle: sp.track.artists.join(", "),
      album: sp.track.album,
      artwork: sp.track.artwork,
      position_ms: sp.position_ms ?? 0,
      position_ts: sp.position_ts ?? Date.now(),
      duration_ms: sp.track.duration_ms,
      volume: sp.volume ?? 50,
      shuffle: sp.shuffle,
      repeat: sp.repeat,
      isVideo: false,
      source: sp.client_name,
      error: sp.error,
    };
  }
  if (active === "mpv" && media.mpv) {
    const m = media.mpv;
    return {
      provider: "youtube",
      engine: "mpv",
      status: m.status,
      title: m.title ?? "",
      subtitle: m.channel ?? "",
      artwork: m.artwork ?? null,
      position_ms: m.position_ms,
      position_ts: m.position_ts,
      duration_ms: m.duration_ms,
      volume: m.volume,
      isVideo: true,
    };
  }
  if (media.browser) {
    const b = media.browser;
    return {
      provider: b.provider,
      engine: "browser",
      status: b.status === "ended" ? "idle" : b.status,
      uri: b.uri,
      kind: b.provider === "radio" ? "station" : b.provider === "youtube" ? "video" : "track",
      title: b.title ?? "",
      subtitle: b.subtitle ?? "",
      artwork: b.artwork ?? null,
      position_ms: b.position_ms ?? 0,
      position_ts: b.position_ts ?? Date.now(),
      duration_ms: b.duration_ms ?? 0,
      volume: b.volume ?? 70,
      live: b.provider === "radio",
      isVideo: b.provider === "youtube",
      error: b.error,
    };
  }
  return null;
}

export function useMediaControl() {
  const deviceId = useDisplay((s) => s.device?.id);
  const notify = useDisplay((s) => s.notify);
  return useCallback(
    async (action: string, value?: unknown) => {
      if (!deviceId) return;
      try {
        await api.post(`/api/media/${deviceId}/control`, { action, value });
      } catch (e) {
        notify((e as Error).message, "error");
      }
    },
    [deviceId, notify],
  );
}

export function usePlay() {
  const deviceId = useDisplay((s) => s.device?.id);
  const notify = useDisplay((s) => s.notify);
  return useCallback(
    async (item: { provider: string; uri?: string; title?: string; subtitle?: string; artwork?: string | null; query?: string }) => {
      if (!deviceId) return false;
      try {
        await api.post(`/api/media/${deviceId}/play`, {
          provider: item.provider,
          uri: item.uri,
          title: item.title,
          subtitle: item.subtitle,
          artwork: item.artwork ?? undefined,
          query: item.query,
        });
        return true;
      } catch (e) {
        notify((e as Error).message, "error");
        return false;
      }
    },
    [deviceId, notify],
  );
}
