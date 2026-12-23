/**
 * Streams 16-bit mono PCM chunks (Gemini Live: 24 kHz) through an AudioContext, gap-free,
 * as they arrive. `flush()` cuts playback at once (the user interrupted).
 */
export class PcmPlayer {
  private next = 0;
  private sources = new Set<AudioBufferSourceNode>();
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

  get playing(): boolean {
    return this.sources.size > 0;
  }

  push(bytes: ArrayBuffer): void {
    const n = Math.floor(bytes.byteLength / 2);
    if (!n) return;
    const pcm = new Int16Array(bytes, 0, n);
    const buf = this.ctx.createBuffer(1, n, this.rate);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < n; i++) ch[i] = pcm[i] / 32768;
    const src = this.ctx.createBufferSource();
    src.buffer = buf;
    src.connect(this.out);
    // A little lead on the first chunk absorbs network jitter without adding noticeable delay.
    const at = Math.max(this.next, this.ctx.currentTime + (this.sources.size ? 0 : 0.06));
    src.start(at);
    this.next = at + buf.duration;
    this.sources.add(src);
    src.onended = () => {
      this.sources.delete(src);
      if (!this.sources.size) this.settle();
    };
  }

  /** Stop everything queued (barge-in). */
  flush(): void {
    for (const s of this.sources) {
      s.onended = null;
      try {
        s.stop();
      } catch {
        /* not started */
      }
    }
    this.sources.clear();
    this.next = 0;
    this.settle();
  }

  /** Resolves when everything queued has been played. */
  idle(): Promise<void> {
    return this.playing ? new Promise((r) => this.idleWaiters.push(r)) : Promise.resolve();
  }

  level(): number {
    if (!this.playing) return 0;
    this.analyser.getFloatTimeDomainData(this.data);
    let sum = 0;
    for (const v of this.data) sum += v * v;
    return Math.max(0, Math.min(1, (20 * Math.log10(Math.sqrt(sum / this.data.length) + 1e-9) + 60) / 60));
  }

  close(): void {
    this.flush();
    this.out.disconnect();
  }

  private settle(): void {
    const w = this.idleWaiters;
    this.idleWaiters = [];
    w.forEach((r) => r());
  }
}
