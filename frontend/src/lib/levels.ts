/**
 * Real sound levels measured by the server (see backend services/levels.py), for when
 * the browser can't analyse the audio itself (iPad/iPhone, the official YouTube embed).
 * A level track is 8 octave bands × 20 frames per second, one byte per band.
 */

export interface LevelTrack {
  fps: number;
  bands: number;
  start: number; // frame index of data[0]
  data: Uint8Array;
}

export function decodeLevels(b64: string): Uint8Array {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

/** Add frames from `start` on. Live radio keeps the last ~2 minutes; tracks keep everything. */
export function appendLevels(track: LevelTrack, start: number, chunk: Uint8Array, keepSeconds = 120): LevelTrack {
  const have = track.start + track.data.length / track.bands;
  if (start > have) return { ...track, start, data: chunk }; // gap: keep the newest
  const skip = (have - start) * track.bands;
  if (skip >= chunk.length) return track;
  const merged = new Uint8Array(track.data.length + chunk.length - skip);
  merged.set(track.data);
  merged.set(chunk.subarray(skip), track.data.length);
  const max = track.fps * keepSeconds * track.bands;
  if (merged.length > max) {
    const drop = Math.ceil((merged.length - max) / track.bands) * track.bands;
    return { ...track, start: track.start + drop / track.bands, data: merged.subarray(drop) };
  }
  return { ...track, data: merged };
}

/** Fill `out` (any number of bands, low to high) with the levels at `seconds`. */
export function sampleLevels(track: LevelTrack | null, seconds: number, out: Float32Array): boolean {
  if (!track || !Number.isFinite(seconds)) return false;
  const pos = seconds * track.fps - track.start;
  const frames = track.data.length / track.bands;
  if (pos < 0 || pos >= frames - 1) return false;
  const f = Math.floor(pos);
  const k = pos - f;
  const B = track.bands;
  for (let i = 0; i < out.length; i++) {
    const b = (i / Math.max(1, out.length - 1)) * (B - 1);
    const lo = Math.floor(b);
    const hi = Math.min(B - 1, lo + 1);
    const w = b - lo;
    const at = (frame: number) => (track.data[frame * B + lo] * (1 - w) + track.data[frame * B + hi] * w) / 255;
    out[i] = at(f) * (1 - k) + at(f + 1) * k;
  }
  return true;
}

/** What the waves read for media played in this browser (set by BrowserPlayer). */
export const levelFeed: { read: ((out: Float32Array) => boolean) | null } = { read: null };
