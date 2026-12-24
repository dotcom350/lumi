/**
 * Streams 16-bit mono PCM chunks (Gemini Live: 24 kHz) through an AudioContext, gap-free,
 * as they arrive. `flush()` cuts playback at once (the user interrupted); `pause()` holds what
 * is queued (and what keeps arriving) until `resume()`.
 *
 * `pushedSeconds` / `playedSeconds` say how much audio has arrived and how much has been heard,
 * so text that arrived with the audio can be shown in step with the voice.
 */
interface Entry {
  src: AudioBufferSourceNode;
  buf: AudioBuffer;
  at: number;
}

export class PcmPlayer {
  /** The current reply's audio, kept so it can be played again from any point. */
  private history: { buf: AudioBuffer; start: number }[] = [];
  private replyStart = 0;
  private next = 0;
  private entries = new Set<Entry>();
  private held: { buf: AudioBuffer; offset: number }[] = [];
  private paused = false;
  private total = 0; // seconds of audio pushed and not flushed
  private readonly out: GainNode;
  private readonly analyser: AnalyserNode;
  private readonly data: Float32Array<ArrayBuffer>;
  private idleWaiters: (() => void)[] = [];

  constructor(private readonly ctx: AudioContext, private readonly rate = 24000) {
    this.out = ctx.createGain();
    this.analyser = ctx.createAnalyser();
    this.analyser.fftSize = 512;
    this.data = new Float32Array(this.analyser.fftSize);
    this.out.connect(this.analyser);
    this.out.connect(ctx.destination);
  }

  /** Audio queued or playing (a paused reply counts: it isn't over). */
  get playing(): boolean {
    return this.entries.size > 0 || this.held.length > 0;
  }

  get isPaused(): boolean {
    return this.paused;
  }

  /** Seconds of the current reply's audio received so far. */
  get pushedSeconds(): number {
    return this.total;
  }

  /** Seconds of it heard so far. */
  get playedSeconds(): number {
    return Math.max(0, this.total - this.remaining());
  }

  /** Where the current reply began (in pushed seconds), and how long it is so far. */
  get replyStartSeconds(): number {
    return this.replyStart;
  }

  get replySeconds(): number {
    return this.total - this.replyStart;
  }

  /** A new reply starts: earlier audio can't be replayed any more. */
  newReply(): void {
    this.history = [];
    this.replyStart = this.total;
  }

  /** Play the current reply from `t` seconds into it (back to the start with 0). Keeps pause. */
  seek(t: number): void {
    if (!this.history.length) return;
    const at = this.replyStart + Math.max(0, Math.min(this.replySeconds - 0.05, t));
    for (const e of this.entries) this.stopEntry(e);
    this.entries.clear();
    this.held = [];
    this.next = 0;
    const parts = this.history
      .filter((h) => h.start + h.buf.duration > at)
      .map((h) => ({ buf: h.buf, offset: Math.max(0, at - h.start) }));
    if (this.paused) this.held = parts;
    else parts.forEach((p) => this.schedule(p.buf, p.offset));
  }

  push(bytes: ArrayBuffer): void {
    const n = Math.floor(bytes.byteLength / 2);
    if (!n) return;
    const pcm = new Int16Array(bytes, 0, n);
    const buf = this.ctx.createBuffer(1, n, this.rate);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < n; i++) ch[i] = pcm[i] / 32768;
    this.history.push({ buf, start: this.total });
    this.total += buf.duration;
    if (this.paused) {
      this.held.push({ buf, offset: 0 });
      return;
    }
    this.schedule(buf, 0);
  }

  /** Hold playback where it is; what is queued, and what still arrives, waits for resume(). */
  pause(): void {
    if (this.paused) return;
    this.paused = true;
    const now = this.ctx.currentTime;
    const rest: { buf: AudioBuffer; offset: number }[] = [];
    for (const e of [...this.entries].sort((a, b) => a.at - b.at)) {
      const end = e.at + e.buf.duration;
      if (end > now) rest.push({ buf: e.buf, offset: Math.max(0, now - e.at) });
      this.stopEntry(e);
    }
    this.entries.clear();
    this.held = [...rest, ...this.held];
    this.next = 0;
  }

  resume(): void {
    if (!this.paused) return;
    this.paused = false;
    const held = this.held;
    this.held = [];
    for (const h of held) this.schedule(h.buf, h.offset);
    if (!this.playing) this.settle();
  }

  /** Stop everything queued (barge-in). */
  flush(): void {
    this.total -= this.remaining();
    this.history = this.history.filter((h) => h.start < this.total);
    for (const e of this.entries) this.stopEntry(e);
    this.entries.clear();
    this.held = [];
    this.paused = false;
    this.next = 0;
    this.settle();
  }

  /** Resolves when everything queued has been played. */
  idle(): Promise<void> {
    return this.playing ? new Promise((r) => this.idleWaiters.push(r)) : Promise.resolve();
  }

  level(): number {
    if (!this.entries.size) return 0;
    this.analyser.getFloatTimeDomainData(this.data);
    let sum = 0;
    for (const v of this.data) sum += v * v;
    return Math.max(0, Math.min(1, (20 * Math.log10(Math.sqrt(sum / this.data.length) + 1e-9) + 60) / 60));
  }

  close(): void {
    this.flush();
    this.out.disconnect();
  }

  private schedule(buf: AudioBuffer, offset: number): void {
    const src = this.ctx.createBufferSource();
    src.buffer = buf;
    src.connect(this.out);
    // A little lead on the first chunk absorbs network jitter without adding noticeable delay.
    const at = Math.max(this.next, this.ctx.currentTime + (this.entries.size ? 0 : 0.06));
    src.start(at, offset);
    const entry: Entry = { src, buf, at: at - offset };
    this.next = at + buf.duration - offset;
    this.entries.add(entry);
    src.onended = () => {
      this.entries.delete(entry);
      if (!this.playing) this.settle();
    };
  }

  private stopEntry(e: Entry): void {
    e.src.onended = null;
    try {
      e.src.stop();
    } catch {
      /* not started */
    }
  }

  /** Seconds queued and not heard yet. */
  private remaining(): number {
    if (this.paused) return this.held.reduce((s, h) => s + h.buf.duration - h.offset, 0);
    return Math.max(0, this.next - this.ctx.currentTime);
  }

  private settle(): void {
    const w = this.idleWaiters;
    this.idleWaiters = [];
    w.forEach((r) => r());
  }
}
