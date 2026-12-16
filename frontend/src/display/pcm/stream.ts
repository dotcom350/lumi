/**
 * Raw PCM from Lumi (16-bit little-endian stereo at the AudioContext's rate) played through
 * Web Audio in 0.5 s buffers, scheduled back to back so they join without gaps.
 *
 * Positions are stream seconds (0 = the first sample the server sent). `playAt(t)` makes
 * stream time `t` sound now; the owner keeps it on a media clock (see follower.ts).
 * The read side stops pulling when it is far enough ahead, so the server waits too.
 */

export const CHUNK_S = 0.5;
const AHEAD_S = 1; // buffers scheduled ahead of the play head
const KEEP_S = 3; // kept behind it, for small corrections backwards
const READ_AHEAD_S = 30; // received ahead of the play head before reading pauses
const START_DELAY_S = 0.05; // the first buffer of a (re)start is scheduled this far ahead

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export class PcmStream {
  readonly rate: number;
  private readonly frames: number;
  private readonly chunks = new Map<number, AudioBuffer>();
  private readonly fill: [Float32Array, Float32Array];
  private filled = 0;
  private total = 0; // frames received
  private nextChunk = 0;
  private carry: Uint8Array | null = null;
  private readonly sources = new Set<AudioBufferSourceNode>();
  private anchor: { ctx: number; t: number } | null = null;
  private scheduled = -1;
  private readonly abort = new AbortController();
  /** Last known play head (stream seconds), also while paused. */
  head = 0;
  /** The server sent everything. */
  ended = false;
  /** The stream couldn't be read (HTTP error, network). */
  failed = false;
  /** Sound has been scheduled at least once. */
  sounding = false;
  /** The play head reached the end of what has been received. */
  starved = false;

  constructor(
    private readonly ctx: BaseAudioContext,
    private readonly out: AudioNode,
    url: string | null,
  ) {
    this.rate = ctx.sampleRate;
    this.frames = Math.round(this.rate * CHUNK_S);
    this.fill = [new Float32Array(this.frames), new Float32Array(this.frames)];
    if (url) void this.read(url);
  }

  /** Seconds of sound received. */
  get received(): number {
    return this.total / this.rate;
  }

  get playing(): boolean {
    return this.anchor !== null;
  }

  /** Where the play head is now (stream seconds), or null when paused. */
  position(): number | null {
    return this.anchor ? this.anchor.t + (this.ctx.currentTime - this.anchor.ctx) : null;
  }

  /** Make stream time `t` sound now (starting or moving playback). The first buffer can
   * only start a moment later, so it starts that much further in. */
  playAt(t: number): void {
    this.stopSources();
    const r = this.rate;
    const ctxAt = Math.ceil((this.ctx.currentTime + START_DELAY_S) * r) / r;
    this.anchor = { ctx: ctxAt, t: Math.max(0, Math.round((t + (ctxAt - this.ctx.currentTime)) * r) / r) };
    this.head = Math.max(0, t);
    this.scheduled = Math.floor(this.anchor.t / CHUNK_S + 1e-9) - 1;
    this.pump();
  }

  pause(): void {
    this.head = this.position() ?? this.head;
    this.stopSources();
    this.anchor = null;
  }

  /** Schedule what is due in the next second; drop what is well behind. Call often (~4×/s). */
  pump(): void {
    const a = this.anchor;
    if (!a) return;
    const now = this.ctx.currentTime;
    const head = a.t + (now - a.ctx);
    this.head = head;
    this.starved = false;
    for (;;) {
      const k = this.scheduled + 1;
      const start = (k * this.frames) / this.rate;
      if (start > head + AHEAD_S) break;
      const buf = this.chunks.get(k);
      if (!buf) {
        this.starved = !(this.ended && start >= this.received - 1e-6); // past the end isn't waiting
        break;
      }
      this.scheduled = k;
      let when = a.ctx + (start - a.t);
      let offset = 0;
      if (when < a.ctx) {
        offset = a.ctx - when;
        when = a.ctx;
      }
      if (when < now + 0.01) {
        offset += now + 0.02 - when;
        when = now + 0.02;
      }
      if (offset >= buf.duration) continue; // already past: skip it
      const src = this.ctx.createBufferSource();
      src.buffer = buf;
      src.connect(this.out);
      src.onended = () => {
        this.sources.delete(src);
        src.disconnect();
      };
      src.start(when, offset);
      this.sources.add(src);
      this.sounding = true;
    }
    const keepFrom = Math.floor((head - KEEP_S) / CHUNK_S);
    for (const k of this.chunks.keys()) if (k < keepFrom) this.chunks.delete(k);
  }

  close(): void {
    this.abort.abort();
    this.stopSources();
    this.anchor = null;
    this.chunks.clear();
  }

  /** Feed raw bytes (exposed for tests; the stream reads its URL by itself). */
  ingest(value: Uint8Array): void {
    let bytes = value;
    if (this.carry) {
      const joined = new Uint8Array(this.carry.length + value.length);
      joined.set(this.carry);
      joined.set(value, this.carry.length);
      bytes = joined;
      this.carry = null;
    } else if (bytes.byteOffset % 2) {
      bytes = bytes.slice();
    }
    const usable = bytes.length - (bytes.length % 4);
    if (usable < bytes.length) this.carry = bytes.slice(usable);
    const s = new Int16Array(bytes.buffer, bytes.byteOffset, usable / 2);
    const [left, right] = this.fill;
    for (let i = 0; i < s.length; i += 2) {
      left[this.filled] = s[i] / 32768;
      right[this.filled] = s[i + 1] / 32768;
      if (++this.filled === this.frames) this.commit(this.frames);
    }
    this.total += s.length / 2;
  }

  /** The server finished (exposed for tests). */
  finish(): void {
    if (this.filled > 0) this.commit(this.filled);
    this.ended = true;
  }

  private commit(n: number): void {
    const buf = this.ctx.createBuffer(2, n, this.rate);
    buf.getChannelData(0).set(this.fill[0].subarray(0, n));
    buf.getChannelData(1).set(this.fill[1].subarray(0, n));
    this.chunks.set(this.nextChunk++, buf);
    this.filled = 0;
  }

  private async read(url: string): Promise<void> {
    try {
      const resp = await fetch(url, { signal: this.abort.signal, cache: "no-store" });
      if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);
      const reader = resp.body.getReader();
      for (;;) {
        while (this.received - (this.position() ?? this.head) > READ_AHEAD_S) {
          await sleep(400);
          if (this.abort.signal.aborted) return;
        }
        const { done, value } = await reader.read();
        if (done) break;
        if (value?.length) this.ingest(value);
      }
      this.finish();
    } catch {
      if (!this.abort.signal.aborted) this.failed = true;
    }
  }

  private stopSources(): void {
    for (const src of this.sources) {
      src.onended = null;
      try {
        src.stop();
      } catch {
        /* never started */
      }
      src.disconnect();
    }
    this.sources.clear();
  }
}
