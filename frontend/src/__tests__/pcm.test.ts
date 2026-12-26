import { describe, expect, it } from "vitest";

import { Downsampler, Endpointer, level, noiseFloor, wavBytes } from "@/display/wake/pcm";

function sine(freq: number, rate: number, seconds: number, amp = 0.5) {
  const out = new Float32Array(Math.round(rate * seconds));
  for (let i = 0; i < out.length; i++) out[i] = amp * Math.sin((2 * Math.PI * freq * i) / rate);
  return out;
}

function resample(input: Float32Array, rate: number) {
  const out: number[] = [];
  const d = new Downsampler(rate);
  // Feed in 128-sample render quanta like an AudioWorklet does.
  for (let i = 0; i < input.length; i += 128) d.push(input.subarray(i, i + 128), (s) => out.push(s));
  return out;
}

const rms = (x: number[]) => Math.sqrt(x.reduce((a, v) => a + v * v, 0) / x.length);

describe("Downsampler", () => {
  it.each([48000, 44100])("turns %i Hz into 16 kHz and keeps speech frequencies", (rate) => {
    const out = resample(sine(1000, rate, 1), rate);
    expect(Math.abs(out.length - 16000)).toBeLessThanOrEqual(2);
    const steady = out.slice(400);
    expect(rms(steady)).toBeCloseTo(0.5 / Math.SQRT2, 1);
    let crossings = 0;
    for (let i = 1; i < steady.length; i++) if (steady[i - 1] < 0 !== steady[i] < 0) crossings++;
    expect(crossings / (steady.length / 16000)).toBeCloseTo(2000, -2); // 1 kHz = 2000 crossings/s
  });

  it("removes what would alias (above 8 kHz)", () => {
    const out = resample(sine(12000, 48000, 0.5), 48000).slice(200);
    expect(rms(out)).toBeLessThan(0.02);
  });
});

describe("Endpointer", () => {
  const run = (ep: Endpointer, levels: number[]) => {
    for (let i = 0; i < levels.length; i++) {
      const s = ep.feed(levels[i], 80);
      if (s !== "listening") return { state: s, at: (i + 1) * 80 };
    }
    return { state: "listening", at: levels.length * 80 };
  };

  it("ends the command 1.3 s after speech stops", () => {
    const ep = new Endpointer({ floor: 0.2 });
    const r = run(ep, [...Array(5).fill(0.2), ...Array(20).fill(0.6), ...Array(30).fill(0.2)]);
    expect(r.state).toBe("done");
    expect(r.at).toBe((5 + 20 + 17) * 80);
  });

  it("waits through a thinking pause in the middle of a sentence", () => {
    // "pon la canción de..." 1.6 s, a 1 s pause to remember, "...Bad Bunny", then silence.
    const levels = [...Array(20).fill(0.6), ...Array(12).fill(0.2), ...Array(10).fill(0.6), ...Array(30).fill(0.2)];
    expect(run(new Endpointer({ floor: 0.2 }), levels)).toEqual({ state: "done", at: (20 + 12 + 10 + 17) * 80 });
  });

  it("counts a softer trailing word as speech, not silence", () => {
    const levels = [...Array(20).fill(0.6), ...Array(15).fill(0.29), ...Array(30).fill(0.2)];
    expect(run(new Endpointer({ floor: 0.2 }), levels).at).toBe((20 + 15 + 17) * 80);
  });

  it("is more patient after a single word (a hesitation)", () => {
    const levels = [...Array(6).fill(0.6), ...Array(40).fill(0.2)];
    expect(run(new Endpointer({ floor: 0.2 }), levels).at).toBe((6 + 23) * 80);
  });

  it("honours a custom end-of-speech silence", () => {
    const levels = [...Array(20).fill(0.6), ...Array(40).fill(0.2)];
    expect(run(new Endpointer({ floor: 0.2, endSilenceMs: 2000 }), levels).at).toBe((20 + 25) * 80);
  });

  it("detects speech that is already going when recording starts", () => {
    const ep = new Endpointer({ floor: 0.2 });
    ep.feed(0.6, 80);
    ep.feed(0.6, 80);
    expect(ep.speech).toBe(true);
  });

  it("waits for the command after the chime instead of ending on it (wake word)", () => {
    // 0.3 s chime / end of "Jarvis", 1.2 s pause while you take a breath, then the command.
    const levels = [...Array(4).fill(0.6), ...Array(15).fill(0.2), ...Array(20).fill(0.6), ...Array(30).fill(0.2)];
    const r = run(new Endpointer({ floor: 0.2, ignoreMs: 400 }), levels);
    expect(r).toEqual({ state: "done", at: (4 + 15 + 20 + 17) * 80 });
    // Without the ignore window the chime alone would have counted as the start of the command.
    const ep = new Endpointer({ floor: 0.2 });
    run(ep, levels.slice(0, 4));
    expect(ep.speech).toBe(true);
  });

  it("does not take a click or a beep for speech", () => {
    const ep = new Endpointer({ floor: 0.2 });
    ep.feed(0.9, 80);
    ep.feed(0.2, 80);
    expect(ep.speech).toBe(false);
  });

  it("gives up when nobody speaks", () => {
    expect(run(new Endpointer({ floor: 0.2 }), Array(100).fill(0.22))).toEqual({ state: "silent", at: 4560 });
  });
});

describe("levels and WAV", () => {
  it("maps loudness and estimates the background", () => {
    expect(level(new Int16Array(1280))).toBe(0);
    expect(level(new Int16Array(1280).fill(32767))).toBeCloseTo(1, 2);
    expect(noiseFloor([0.1, 0.1, 0.12, 0.11, 0.9, 0.95, 0.1, 0.1, 0.1, 0.1])).toBeCloseTo(0.1, 2);
  });

  it("writes a 16 kHz mono 16-bit WAV", () => {
    const v = new DataView(wavBytes([new Int16Array([1, -1, 2]), new Int16Array([3])]));
    const tag = (o: number) => String.fromCharCode(...[0, 1, 2, 3].map((i) => v.getUint8(o + i)));
    expect([tag(0), tag(8), tag(12), tag(36)]).toEqual(["RIFF", "WAVE", "fmt ", "data"]);
    expect(v.getUint32(24, true)).toBe(16000);
    expect(v.getUint16(22, true)).toBe(1);
    expect(v.getUint32(40, true)).toBe(8);
    expect([v.getInt16(44, true), v.getInt16(46, true), v.getInt16(48, true), v.getInt16(50, true)]).toEqual([1, -1, 2, 3]);
  });
});

describe("musicPeak", () => {
  it("is the music's loud level, so its own chorus does not count as a voice over it", async () => {
    const { musicPeak } = await import("@/display/wake/pcm");
    // A song: quiet gaps (0.3) and loud beats (0.55) over 3 s.
    const song = Array.from({ length: 38 }, (_, i) => (i % 3 === 0 ? 0.55 : 0.3));
    const peak = musicPeak(song);
    expect(peak).toBeCloseTo(0.55);
    expect(0.6 > peak + 0.1).toBe(false); // a louder beat: not a voice
    expect(0.7 > peak + 0.1).toBe(true); // a voice next to the display: yes
    expect(musicPeak([])).toBe(1);
  });
});
