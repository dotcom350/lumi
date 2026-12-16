import { useEffect, useRef } from "react";

import { levelFeed } from "@/lib/levels";
import { useDisplay } from "@/lib/store";
import { cn } from "@/lib/utils";

import type { NowPlaying } from "./media";

const N = 48; // bands read per frame
const BAR = 2; // bar width, CSS px
const GAP = 3; // space between bars, CSS px
const MAX_BARS = 400;

const clamp01 = (x: number) => Math.min(1, Math.max(0, x));
/** Quiet passages stay small, loud hits reach the top. */
const curve = (x: number) => Math.pow(clamp01((x - 0.22) / 0.78), 1.5);

/** Fixed per-bar variety (same every time), so neighbours differ like a real waveform. */
function jitter(i: number) {
  const x = Math.sin(i * 12.9898 + 78.233) * 43758.5453;
  return x - Math.floor(x);
}

/**
 * Sound waves as a strip of thin glowing bars that rise and fall with what is really
 * playing (they stay in place: no scrolling):
 *   * radio / library / YouTube in this browser -> the browser's audio analysis, or the
 *     levels the server measures from the same audio (iPad, YouTube embed);
 *   * Spotify on the device -> bands reported by the spotify engine.
 * Bass sits in the middle and highs toward the ends, which fade out on both sides. With
 * no sound — paused, loading, nothing to measure — the bars settle into a dotted line.
 */
export function Waves({ np, className }: { np: NowPlaying | null; className?: string }) {
  const canvas = useRef<HTMLCanvasElement | null>(null);
  const state = useRef({ np, playing: false });
  const lite = useDisplay((s) => !!s.settings?.appearance.lite_mode);
  state.current.np = np;
  state.current.playing = !!np && np.status === "playing";

  useEffect(() => {
    const el = canvas.current;
    if (!el) return;
    const ctx = el.getContext("2d");
    if (!ctx) return;
    const raw = new Float32Array(N);
    const rel = new Float32Array(N); // each band within its own recent range
    const hi = new Float32Array(N).fill(0.85); // loudest / quietest of the last seconds per band:
    const lo = new Float32Array(N).fill(0.45); // beats stand tall even in compressed music
    const shown = new Float32Array(MAX_BARS); // displayed bar heights (eased)
    let frame = 0;
    let last = 0;

    const resize = () => {
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      el.width = Math.max(1, Math.round(el.clientWidth * dpr));
      el.height = Math.max(1, Math.round(el.clientHeight * dpr));
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(el);

    const read = (): boolean => {
      const { np: cur, playing } = state.current;
      if (!playing || !cur) return false;
      if (cur.engine === "spotify") {
        const bands = useDisplay.getState().levels.bands;
        if (!bands?.length) return false;
        for (let i = 0; i < N; i++) raw[i] = bands[Math.min(bands.length - 1, Math.floor((i / N) * bands.length))] ?? 0;
        return true;
      }
      if (cur.engine === "browser") return levelFeed.read?.(raw) ?? false;
      return false;
    };

    const draw = (time: number) => {
      frame = requestAnimationFrame(draw);
      if (document.hidden) {
        last = time;
        return;
      }
      if (lite && time - last < 33) return; // ~30 fps on low-power devices
      const dt = Math.min(250, last ? time - last : 16) / 1000;
      last = time;

      const sound = read();
      if (sound) {
        for (let b = 0; b < N; b++) {
          const v = clamp01(raw[b]);
          hi[b] = Math.max(v, hi[b] - 0.22 * dt);
          lo[b] = Math.min(v, lo[b] + 0.22 * dt);
          const r = clamp01((v - lo[b]) / Math.max(0.16, hi[b] - lo[b]));
          rel[b] = clamp01(0.06 + 0.94 * Math.pow(r, 1.3)) * (0.45 + 0.55 * curve(v));
        }
      }

      const w = el.width;
      const h = el.height;
      const dpr = w / Math.max(1, el.clientWidth);
      const bw = BAR * dpr;
      const step = (BAR + GAP) * dpr;
      const count = Math.min(MAX_BARS, Math.max(1, Math.floor(w / step)));
      const pad = (w - count * step) / 2;
      const mid = h / 2;
      const dot = 1.6 * dpr;
      const max = h - 6 * dpr; // room for the glow
      const up = 1 - Math.pow(0.0005, dt); // fast rise
      const down = 1 - Math.pow(0.02, dt); // softer fall
      ctx.clearRect(0, 0, w, h);

      ctx.beginPath();
      for (let j = 0; j < count; j++) {
        const p = count > 1 ? j / (count - 1) : 0.5;
        // Bass in the middle, highs toward the ends; each bar leans on a nearby band.
        const f = Math.abs(p - 0.5) * 2;
        const band = Math.min(N - 1, Math.max(0, Math.round(f * (N - 1) + (jitter(j) - 0.5) * 6)));
        const taper = Math.pow(Math.sin(Math.PI * p), 0.6); // shorter toward the ends
        const target = sound ? rel[band] * (0.55 + 0.45 * jitter(j + 101)) * taper : 0;
        shown[j] += (target - shown[j]) * (target > shown[j] ? up : down);
        const bh = Math.max(dot, shown[j] * max);
        const x = pad + j * step + (step - bw) / 2;
        if (typeof ctx.roundRect === "function") ctx.roundRect(x, mid - bh / 2, bw, bh, bw / 2);
        else ctx.rect(x, mid - bh / 2, bw, bh);
      }
      // Both ends fade out softly.
      const grad = ctx.createLinearGradient(0, 0, w, 0);
      grad.addColorStop(0, "rgba(255,255,255,0)");
      grad.addColorStop(0.2, "rgba(255,255,255,0.7)");
      grad.addColorStop(0.38, "rgba(255,255,255,1)");
      grad.addColorStop(0.62, "rgba(255,255,255,1)");
      grad.addColorStop(0.8, "rgba(255,255,255,0.7)");
      grad.addColorStop(1, "rgba(255,255,255,0)");
      ctx.fillStyle = grad;
      ctx.shadowColor = "rgba(255,255,255,0.75)";
      ctx.shadowBlur = 5 * dpr;
      ctx.fill();
      ctx.shadowBlur = 0;
    };
    frame = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(frame);
      ro.disconnect();
    };
  }, [lite]);

  return <canvas ref={canvas} aria-hidden className={cn("block w-full", className)} />;
}
