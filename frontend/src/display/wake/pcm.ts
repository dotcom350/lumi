/** Audio helpers for the browser voice pipeline: 16 kHz resampling, levels, end of speech, WAV. */

export const RATE = 16000;

/**
 * Streaming low-pass + resampler from the AudioContext rate (44.1/48 kHz) to 16 kHz.
 * A Hann-windowed sinc FIR (cutoff 7 kHz) removes what would alias, then outputs are
 * linearly interpolated at exact 16 kHz instants, so non-integer ratios work too.
 */
export class Downsampler {
  private readonly ratio: number;
  private readonly taps: Float32Array;
  private readonly hist: Float32Array;
  private pos = 0;
  private n = -1; // index of the last input sample
  private prev = 0; // filtered value at n - 1
  private next = 0; // input-time position of the next output sample

  constructor(inRate: number, outRate = RATE) {
    this.ratio = inRate / outRate;
    const len = this.ratio <= 1 ? 1 : (Math.round(this.ratio * 24) | 1);
    const fc = Math.min(0.5, 7000 / inRate);
    const taps = new Float32Array(len);
    let sum = 0;
    for (let i = 0; i < len; i++) {
      const x = i - (len - 1) / 2;
      const sinc = x === 0 ? 2 * fc : Math.sin(2 * Math.PI * fc * x) / (Math.PI * x);
      const w = len === 1 ? 1 : 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / (len - 1));
      taps[i] = sinc * w;
      sum += taps[i];
    }
    for (let i = 0; i < len; i++) taps[i] /= sum;
    this.taps = taps;
    this.hist = new Float32Array(len);
  }

  /** Push input samples (-1..1); calls `emit` with every 16 kHz output sample. */
  push(input: Float32Array, emit: (sample: number) => void): void {
    const { taps, hist } = this;
    const len = taps.length;
    for (let k = 0; k < input.length; k++) {
      hist[this.pos] = input[k];
      this.pos = (this.pos + 1) % len;
      let y = 0;
      for (let j = 0, p = this.pos; j < len; j++, p = p + 1 === len ? 0 : p + 1) y += taps[j] * hist[p];
      this.n++;
      while (this.next <= this.n) {
        const frac = this.next - (this.n - 1);
        emit(frac >= 1 ? y : this.prev + (y - this.prev) * frac);
        this.next += this.ratio;
      }
      this.prev = y;
    }
  }
}

/** Loudness of a 16-bit frame mapped to 0..1 (-60 dBFS .. 0 dBFS), as the orb and VAD use it. */
export function level(frame: Int16Array): number {
  let sum = 0;
  for (let i = 0; i < frame.length; i++) sum += (frame[i] / 32768) ** 2;
  const rms = Math.sqrt(sum / Math.max(1, frame.length));
  return Math.max(0, Math.min(1, (20 * Math.log10(rms + 1e-9) + 60) / 60));
}

/** Background level: a low percentile of recent frame levels (ignores speech bursts). */
export function noiseFloor(levels: readonly number[]): number {
  if (!levels.length) return 0;
  const sorted = [...levels].sort((a, b) => a - b);
  return sorted[Math.floor(sorted.length * 0.2)];
}

/**
 * The music's loud moments: a high percentile of recent frame levels. A voice that should lower the
 * music must rise over these (the music's own chorus or drum hits reach them, but not past them).
 */
export function musicPeak(levels: readonly number[]): number {
  if (!levels.length) return 1;
  const sorted = [...levels].sort((a, b) => a - b);
  return sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.8))];
}

export interface EndpointOptions {
  /**
   * Silence after speech that ends the command. Pauses inside a sentence are 0.3–0.6 s, but
   * people thinking mid-sentence ("pon… la de…") pause longer, so this is generous; after only a
   * word or two (likely a hesitation, not a finished command) it waits 40% longer.
   */
  endSilenceMs?: number;
  maxMs?: number;
  /** Give up when nobody speaks for this long. */
  noSpeechMs?: number;
  /** Background level measured before recording started; the first frame otherwise. */
  floor?: number;
  /**
   * Sound at the very start that must not count as the command: the activation chime and
   * the tail of the wake word. Audio is still recorded; only the start of speech waits.
   */
  ignoreMs?: number;
  /** Loud for at least this long before it counts as speech (a click or a beep does not). */
  minSpeechMs?: number;
}

export type EndpointState = "listening" | "done" | "silent";

/** Energy end-of-speech detector with an adaptive noise floor. */
export class Endpointer {
  speech = false;
  private floor: number;
  private elapsed = 0;
  private loudFor = 0;
  private silentFor = 0;
  private spokenFor = 0;
  private readonly o: Required<Omit<EndpointOptions, "floor">>;

  constructor(options: EndpointOptions = {}) {
    const { floor, ...rest } = options;
    this.o = { endSilenceMs: 1300, maxMs: 20000, noSpeechMs: 4500, ignoreMs: 0, minSpeechMs: 160, ...rest };
    this.floor = floor ?? -1;
  }

  /** Feed the level of the next `ms` of audio. */
  feed(lvl: number, ms: number): EndpointState {
    if (this.floor < 0) this.floor = lvl;
    this.elapsed += ms;
    const loud = lvl > this.floor + 0.12;
    if (this.speech) {
      // Hysteresis: a softer level still counts as talking (trailing syllables, a quieter word).
      const talking = lvl > this.floor + 0.07;
      this.silentFor = talking ? 0 : this.silentFor + ms;
      if (talking) this.spokenFor += ms;
    } else if (this.elapsed > this.o.ignoreMs) {
      this.floor = this.floor * 0.9 + Math.min(lvl, this.floor + 0.08) * 0.1;
      this.loudFor = loud ? this.loudFor + ms : 0;
      if (this.loudFor >= this.o.minSpeechMs) {
        this.speech = true;
        this.silentFor = 0;
        this.spokenFor = this.loudFor;
      }
    }
    const patience = this.spokenFor < 1200 ? this.o.endSilenceMs * 1.4 : this.o.endSilenceMs;
    if (this.speech && this.silentFor >= patience) return "done";
    if (this.elapsed >= this.o.maxMs) return this.speech ? "done" : "silent";
    if (!this.speech && this.elapsed >= this.o.noSpeechMs) return "silent";
    return "listening";
  }
}

/** 16-bit mono PCM frames -> WAV file. */
export function encodeWav(frames: readonly Int16Array[], rate = RATE): Blob {
  return new Blob([wavBytes(frames, rate)], { type: "audio/wav" });
}

export function wavBytes(frames: readonly Int16Array[], rate = RATE): ArrayBuffer {
  const samples = frames.reduce((n, f) => n + f.length, 0);
  const buf = new ArrayBuffer(44 + samples * 2);
  const v = new DataView(buf);
  const text = (o: number, s: string) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  text(0, "RIFF");
  v.setUint32(4, 36 + samples * 2, true);
  text(8, "WAVE");
  text(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  text(36, "data");
  v.setUint32(40, samples * 2, true);
  let o = 44;
  for (const f of frames) {
    new Int16Array(buf, o, f.length).set(f);
    o += f.length * 2;
  }
  return buf;
}
