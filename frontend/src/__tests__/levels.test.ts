import { describe, expect, it } from "vitest";

import { appendLevels, decodeLevels, sampleLevels, type LevelTrack } from "@/lib/levels";

const track = (start: number, frames: number[][]): LevelTrack => ({ fps: 20, bands: 2, start, data: Uint8Array.from(frames.flat()) });

describe("server sound levels", () => {
  it("samples by playback position, interpolating frames and bands", () => {
    const t = track(0, [
      [0, 255],
      [255, 0],
      [0, 0],
    ]);
    const out = new Float32Array(3);
    expect(sampleLevels(t, 0, out)).toBe(true);
    expect(Array.from(out)).toEqual([0, 0.5, 1]);
    expect(sampleLevels(t, 0.025, out)).toBe(true); // halfway between frame 0 and 1
    expect(Array.from(out).map((x) => +x.toFixed(2))).toEqual([0.5, 0.5, 0.5]);
    expect(sampleLevels(t, 5, out)).toBe(false); // past the end: no data, no motion
    expect(sampleLevels(null, 0, out)).toBe(false);
  });

  it("appends live chunks without duplicating overlap and jumps over gaps", () => {
    let t = track(10, [[1, 1], [2, 2]]);
    t = appendLevels(t, 11, Uint8Array.from([2, 2, 3, 3]));
    expect(t.start).toBe(10);
    expect(Array.from(t.data)).toEqual([1, 1, 2, 2, 3, 3]);
    t = appendLevels(t, 50, Uint8Array.from([9, 9]));
    expect(t.start).toBe(50);
    expect(Array.from(t.data)).toEqual([9, 9]);
  });

  it("decodes base64 payloads", () => {
    expect(Array.from(decodeLevels(btoa(String.fromCharCode(0, 128, 255))))).toEqual([0, 128, 255]);
  });
});
