/**
 * Real audio levels for media played in this browser (radio, library, YouTube direct).
 *
 * All of those are served same-origin by Lumi, so Web Audio can read them. Spotify
 * plays on the device and reports its own bands (store.levels.bands).
 *
 * Routing an element through Web Audio is permanent, and a suspended AudioContext
 * would silence it, so an element is only attached once the context is running.
 */

import { isWebKit } from "./platform";

let ctx: AudioContext | null = null;
let analyser: AnalyserNode | null = null;
let data: Uint8Array | null = null;
let active: HTMLMediaElement | null = null;
const sources = new WeakMap<HTMLMediaElement, MediaElementAudioSourceNode>();

const BAND_COUNT = 48;
const MIN_HZ = 40;
const MAX_HZ = 14000;

function context(): AudioContext | null {
  if (ctx) return ctx;
  const Ctor = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctor) return null;
  ctx = new Ctor();
  analyser = ctx.createAnalyser();
  analyser.fftSize = 2048;
  analyser.smoothingTimeConstant = 0.8;
  analyser.connect(ctx.destination);
  data = new Uint8Array(analyser.frequencyBinCount);
  // Resume on the first interaction (autoplay policy).
  const resume = () => void ctx?.resume().then(() => active && attachAnalyser(active));
  window.addEventListener("pointerdown", resume, { passive: true });
  window.addEventListener("keydown", resume);
  return ctx;
}

/** Route `el` through the analyser. Safe to call on every "playing" event. */
export async function attachAnalyser(el: HTMLMediaElement): Promise<boolean> {
  // WebKit can't analyse HLS and may silence a routed stream: the server measures instead.
  if (isWebKit) return false;
  try {
    const c = context();
    if (!c || !analyser) return false;
    active = el;
    if (c.state !== "running") {
      await Promise.race([c.resume(), new Promise((r) => setTimeout(r, 250))]).catch(() => undefined);
    }
    if (c.state !== "running") return false;
    let src = sources.get(el);
    if (!src) {
      src = c.createMediaElementSource(el);
      sources.set(el, src);
    }
    src.disconnect();
    src.connect(analyser);
    return true;
  } catch {
    return false; // unsupported or already owned elsewhere: playback continues without levels
  }
}

/** True when real levels are flowing for the active element. */
export function analyserLive() {
  return !!(ctx && ctx.state === "running" && active && sources.has(active) && !active.paused);
}

/** Log-spaced bands in 0..1, normalised for the element volume. Null when not live. */
export function readBands(out?: Float32Array): Float32Array | null {
  if (!analyserLive() || !analyser || !data || !ctx) return null;
  analyser.getByteFrequencyData(data);
  const bands = out ?? new Float32Array(BAND_COUNT);
  const nyquist = ctx.sampleRate / 2;
  const gain = 1 / Math.max(0.2, active?.volume ?? 1);
  for (let i = 0; i < bands.length; i++) {
    const lo = MIN_HZ * Math.pow(MAX_HZ / MIN_HZ, i / bands.length);
    const hi = MIN_HZ * Math.pow(MAX_HZ / MIN_HZ, (i + 1) / bands.length);
    const a = Math.max(1, Math.floor((lo / nyquist) * data.length));
    const b = Math.max(a + 1, Math.ceil((hi / nyquist) * data.length));
    let peak = 0;
    for (let j = a; j < b && j < data.length; j++) peak = Math.max(peak, data[j]);
    bands[i] = Math.min(1, Math.pow(peak / 255, 1.6) * gain);
  }
  return bands;
}

export const ANALYSER_BANDS = BAND_COUNT;
