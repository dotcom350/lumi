/**
 * Always-on browser microphone for displays without a device agent (iPad, tablets, PCs).
 *
 * One getUserMedia stream feeds an AudioWorklet that resamples to 16 kHz frames. Frames go
 * to the wake word worker (openWakeWord) and, during a command, to the recorder. The same
 * stream serves tap-to-talk, so the browser never opens a second capture (on iOS a second
 * getUserMedia silences the first).
 */
import { supportedWakeWords, type WakeWordId } from "./detector";
import { Endpointer, encodeWav, level, musicPeak, noiseFloor, type EndpointOptions } from "./pcm";
import type { WorkerIn, WorkerOut } from "./wake.worker";
import workletUrl from "./capture.worklet.ts?worker&url";

export type WakeStatus = "off" | "starting" | "listening" | "needs-tap" | "denied" | "unsupported" | "error";

export interface WakeConfig {
  words: WakeWordId[];
  /** Score needed to trigger (1 - sensitivity). */
  threshold: number;
}

export interface Recording {
  done: Promise<{ wav: Blob | null; ms: number }>;
  stop: () => void;
}

const FRAME_MS = 80;
const RECENT_FRAMES = 60; // ~4.8 s kept for pre-roll (a request said with the name, confirming a wake word)
const LOUD_OVER_MUSIC = 0.1; // ~6 dB over the music's loud moments
const LOUD_MS = 480; // a voice holds; the music's peaks (a beat, a hit) are shorter
const FLOOR_FRAMES = 38; // ~3 s of levels for the background noise estimate
const GESTURES = ["pointerdown", "touchend", "keydown"] as const;
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export function wakeSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    !!navigator.mediaDevices?.getUserMedia &&
    typeof AudioContext !== "undefined" &&
    "audioWorklet" in AudioContext.prototype &&
    typeof AudioWorkletNode !== "undefined" &&
    typeof Worker !== "undefined" &&
    typeof WebAssembly === "object"
  );
}

export class VoiceListener {
  status: WakeStatus = "off";
  detail = "";
  onWake: ((word: WakeWordId, score: number) => void) | null = null;
  /** Wake by name: a short burst of speech (≤3.5 s) to check for the name, as WAV. */
  onPhrase: ((wav: Blob, ms: number) => void) | null = null;
  /** With music playing: someone spoke up well over it (lower the music so they're heard). */
  onLoud: (() => void) | null = null;
  private music = false;
  private loudMs = 0;
  private lastLoud = 0;
  /** Diagnostics for the server log (status changes, detections, near misses, speed). */
  onReport: ((event: Record<string, unknown>) => void) | null = null;

  private cfg: WakeConfig | null = null;
  private loaded: string = "";
  private wanted = false;
  private stream: MediaStream | null = null;
  private ctx: AudioContext | null = null;
  private node: AudioWorkletNode | null = null;
  private worker: Worker | null = null;
  private workerReady = false;
  private detecting = true;
  /** Night mode: the name and wake words are ignored; the microphone stays ready for a tap. */
  private asleep = false;
  private recent: Int16Array[] = [];
  private levels: number[] = [];
  private sink: ((pcm: Int16Array, lvl: number) => void) | null = null;
  private endRecording: (() => void) | null = null;
  private gesture: (() => void) | null = null;
  private subscribers = new Set<(s: WakeStatus) => void>();
  private opening: Promise<void> | null = null;
  private spotting = false;
  private spot: { frames: Int16Array[]; loudRun: number; speechMs: number; silentMs: number; active: boolean } = {
    frames: [], loudRun: 0, speechMs: 0, silentMs: 0, active: false,
  };

  constructor() {
    if (typeof document !== "undefined") document.addEventListener("visibilitychange", () => this.onVisible());
  }

  subscribe(fn: (s: WakeStatus) => void): () => void {
    this.subscribers.add(fn);
    fn(this.status);
    return () => this.subscribers.delete(fn);
  }

  /** The microphone is open and delivering audio (recording can use it). */
  get live(): boolean {
    return !!this.stream && this.ctx?.state === "running";
  }

  /** The listener holds (or is opening) the microphone, even if paused for a tap. */
  get owned(): boolean {
    return this.wanted && (!!this.stream || !!this.opening);
  }

  async start(cfg: WakeConfig): Promise<void> {
    this.wanted = true;
    this.configure(cfg);
    if (this.stream || this.opening) return;
    if (!wakeSupported()) return this.setStatus("unsupported");
    this.setStatus("starting");
    this.opening = this.open()
      .then(() => this.ensureRunning())
      .catch((e: Error) => {
        this.teardown();
        if (e?.name === "NotAllowedError" || e?.name === "SecurityError") {
          this.setStatus("denied", e.message);
          this.armGesture(); // a tap retries (iOS asks again)
        } else {
          this.setStatus("error", e?.message || String(e));
        }
      })
      .finally(() => (this.opening = null));
    return this.opening;
  }

  stop(): void {
    this.wanted = false;
    this.disarmGesture();
    this.teardown();
    this.setStatus("off");
  }

  configure(cfg: WakeConfig): void {
    this.cfg = { words: supportedWakeWords(cfg.words), threshold: cfg.threshold };
    if (!this.cfg.words.length && this.worker) {
      // Only a wake name: no wake word models needed.
      this.worker.terminate();
      this.worker = null;
      this.workerReady = false;
      this.loaded = "";
    }
    if (!this.worker) {
      if (this.stream && this.cfg.words.length) this.initWorker();
      return;
    }
    const key = this.cfg.words.join(",");
    if (key !== this.loaded) this.initWorker();
    else this.post({ type: "threshold", threshold: this.cfg.threshold });
  }

  /** Pause wake word detection (while the assistant listens, thinks or talks). */
  setAsleep(on: boolean): void {
    if (!on && this.asleep && this.detecting) this.post({ type: "reset" });
    this.asleep = on;
  }

  setDetecting(on: boolean): void {
    if (on && !this.detecting) this.post({ type: "reset" });
    this.detecting = on;
  }

  /** Music or a video is playing in the room: watch for a voice rising over it. */
  setMusic(on: boolean): void {
    this.music = on;
    this.loudMs = 0;
  }

  /** Spot short phrases for wake-by-name (works without the wake word models, too). */
  setPhraseSpotting(on: boolean): void {
    this.spotting = on;
    this.spot = { frames: [], loudRun: 0, speechMs: 0, silentMs: 0, active: false };
  }

  /** The last `ms` of microphone audio as WAV (to confirm a wake word). */
  recentWav(ms: number): Blob {
    return encodeWav(this.recent.slice(-Math.round(ms / FRAME_MS)));
  }

  /**
   * Must run inside a user gesture: resumes the audio context (iOS starts it suspended)
   * or retries the microphone after a denial.
   */
  unlock(): void {
    if (!this.wanted) return;
    if (this.ctx && this.ctx.state !== "running") {
      this.ctx.resume().then(() => this.ensureRunning(), () => undefined);
    } else if (!this.stream && !this.opening && this.cfg) {
      void this.start(this.cfg);
    }
  }

  /** Waits briefly for the microphone to be usable (after unlock()). */
  async ready(timeoutMs = 1500): Promise<boolean> {
    const until = performance.now() + timeoutMs;
    while (performance.now() < until) {
      if (this.live) return true;
      if (!this.owned) return false;
      await sleep(50);
    }
    return this.live;
  }

  /** Record one command from the open microphone until the speaker stops. */
  record(opts: { prerollMs?: number; onLevel?: (v: number) => void; endpoint?: EndpointOptions } = {}): Recording {
    const frames = opts.prerollMs ? this.recent.slice(-Math.round(opts.prerollMs / FRAME_MS)) : [];
    const ep = new Endpointer({ floor: this.levels.length > 5 ? noiseFloor(this.levels) : undefined, ...opts.endpoint });
    let resolve!: (r: { wav: Blob | null; ms: number }) => void;
    const done = new Promise<{ wav: Blob | null; ms: number }>((r) => (resolve = r));
    let finished = false;
    let fresh = 0;
    const finish = () => {
      if (finished) return;
      finished = true;
      if (this.sink === sink) {
        this.sink = null;
        this.endRecording = null;
      }
      clearTimeout(watchdog);
      opts.onLevel?.(0);
      this.post({ type: "reset" });
      resolve({ wav: ep.speech ? encodeWav(frames) : null, ms: fresh * FRAME_MS });
    };
    const sink = (pcm: Int16Array, lvl: number) => {
      frames.push(pcm);
      fresh++;
      opts.onLevel?.(lvl);
      if (ep.feed(lvl, FRAME_MS) !== "listening") finish();
    };
    this.endRecording?.();
    this.sink = sink;
    this.endRecording = finish;
    // If audio stops arriving (context interrupted), do not hang the assistant.
    const watchdog = setTimeout(finish, (opts.endpoint?.maxMs ?? 20000) + 3000);
    return { done, stop: finish };
  }

  /**
   * Hand every microphone frame (16 kHz, 80 ms) to `onFrame` until the returned function is
   * called: for a live conversation, where the far end decides when you stopped talking.
   * `prerollMs` sends the last moments before the call too (the command right after the wake word).
   */
  tap(onFrame: (pcm: Int16Array, lvl: number) => void, prerollMs = 0): () => void {
    for (const pcm of prerollMs ? this.recent.slice(-Math.round(prerollMs / FRAME_MS)) : []) onFrame(pcm, level(pcm));
    let stopped = false;
    const stop = () => {
      if (stopped) return;
      stopped = true;
      if (this.sink === sink) {
        this.sink = null;
        this.endRecording = null;
      }
      this.post({ type: "reset" });
    };
    const sink = (pcm: Int16Array, lvl: number) => onFrame(pcm, lvl);
    this.endRecording?.();
    this.sink = sink;
    this.endRecording = stop;
    return stop;
  }

  /** The running audio context, for streamed playback (null when the microphone isn't open). */
  /** The running audio context, resuming it first if the browser paused it (iOS does, e.g. after a reload). */
  async resume(): Promise<AudioContext | null> {
    const ctx = this.ctx;
    if (ctx && ctx.state !== "running" && ctx.state !== "closed") {
      try {
        await Promise.race([ctx.resume(), sleep(700)]);
      } catch {
        /* needs a gesture */
      }
    }
    return this.audioContext;
  }

  /** Why there is no running audio context (for diagnostics). */
  get audioState(): string {
    return this.ctx ? this.ctx.state : "none";
  }

  get audioContext(): AudioContext | null {
    return this.ctx && this.ctx.state === "running" ? this.ctx : null;
  }

  /**
   * Play a reply through the running audio context. iOS refuses to start a new <audio> without a
   * tap ("The request is not allowed by the user agent…"), but a context unlocked once keeps
   * playing, so replies to the wake word are heard. Returns false when the context isn't running.
   */
  async playClip(
    url: string,
    onLevel?: (v: number) => void,
    onProgress?: (fraction: number, paused: boolean) => void,
    onControl?: (ctl: { pause: () => void; resume: () => void; stop: () => void; seek: (fraction: number) => void } | null) => void,
  ): Promise<boolean> {
    const ctx = this.ctx;
    if (!ctx || ctx.state !== "running") return false;
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(`Reply audio unavailable (HTTP ${resp.status})`);
    const buffer = await ctx.decodeAudioData(await resp.arrayBuffer());
    if (this.ctx !== ctx || ctx.state !== "running") return false;
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 512;
    analyser.connect(ctx.destination);
    const data = new Float32Array(analyser.fftSize);
    let src: AudioBufferSourceNode | null = null;
    let startedAt = 0; // context time at which offset 0 would have played
    let offset = 0; // seconds heard when paused
    let paused = false;
    let finish = () => {};
    const done = new Promise<void>((resolve) => (finish = resolve));
    // A context interrupted mid-reply (call, Siri) never fires "ended": give up a little after the end.
    let guard = 0;
    const arm = (left: number) => {
      clearTimeout(guard);
      guard = window.setTimeout(finish, left * 1000 + 1500);
    };
    const play = (from: number) => {
      src = ctx.createBufferSource();
      src.buffer = buffer;
      src.connect(analyser);
      src.onended = () => !paused && finish();
      startedAt = ctx.currentTime - from;
      src.start(0, from);
      arm(buffer.duration - from);
    };
    const halt = () => {
      if (!src) return;
      src.onended = null;
      try {
        src.stop();
      } catch {
        /* not started */
      }
      src.disconnect();
      src = null;
    };
    const position = () => (paused ? offset : Math.min(buffer.duration, ctx.currentTime - startedAt));
    const timer = window.setInterval(() => {
      if (paused) return onLevel?.(0);
      analyser.getFloatTimeDomainData(data);
      let sum = 0;
      for (const v of data) sum += v * v;
      onLevel?.(Math.max(0, Math.min(1, (20 * Math.log10(Math.sqrt(sum / data.length) + 1e-9) + 60) / 60)));
      onProgress?.(position() / buffer.duration, false);
    }, 60);
    onControl?.({
      pause: () => {
        if (paused) return;
        offset = position();
        paused = true;
        clearTimeout(guard);
        halt();
        onProgress?.(offset / buffer.duration, true);
      },
      resume: () => {
        if (!paused) return;
        paused = false;
        play(offset);
      },
      stop: () => {
        paused = false;
        halt();
        finish();
      },
      seek: (fraction: number) => {
        const at = Math.max(0, Math.min(buffer.duration - 0.05, fraction * buffer.duration));
        if (paused) {
          offset = at;
          onProgress?.(at / buffer.duration, true);
          return;
        }
        halt();
        play(at);
      },
    });
    try {
      play(0);
      await done;
    } finally {
      clearInterval(timer);
      clearTimeout(guard);
      halt();
      analyser.disconnect();
      onLevel?.(0);
      onProgress?.(1, false);
      onControl?.(null);
    }
    return true;
  }

  /** Short rising two-tone, played when the wake word is heard. */
  chime(): void {
    const ctx = this.ctx;
    if (!ctx || ctx.state !== "running") return;
    const t = ctx.currentTime;
    [660, 990].forEach((f, i) => {
      const o = ctx.createOscillator();
      const g = ctx.createGain();
      o.frequency.value = f;
      const at = t + i * 0.09;
      g.gain.setValueAtTime(0, at);
      g.gain.linearRampToValueAtTime(0.12, at + 0.015);
      g.gain.exponentialRampToValueAtTime(0.001, at + 0.16);
      o.connect(g).connect(ctx.destination);
      o.start(at);
      o.stop(at + 0.18);
    });
  }

  // ------------------------------------------------------------------ internals
  private async open(): Promise<void> {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
    if (!this.wanted) {
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    const ctx = new AudioContext();
    try {
      await ctx.audioWorklet.addModule(workletUrl);
      const node = new AudioWorkletNode(ctx, "lumi-capture", { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] });
      const mute = ctx.createGain();
      mute.gain.value = 0;
      // Safari only pulls audio through nodes connected to the destination.
      ctx.createMediaStreamSource(stream).connect(node).connect(mute).connect(ctx.destination);
      node.port.onmessage = (e: MessageEvent<Int16Array>) => this.onFrame(e.data);
      this.node = node;
    } catch (e) {
      stream.getTracks().forEach((t) => t.stop());
      void ctx.close();
      throw e;
    }
    stream.getAudioTracks().forEach((t) => (t.onended = () => this.lost("microphone ended")));
    ctx.onstatechange = () => {
      if (this.ctx === ctx && ctx.state !== "running" && ctx.state !== "closed") void this.ensureRunning();
    };
    this.stream = stream;
    this.ctx = ctx;
    this.initWorker();
  }

  private initWorker(): void {
    if (!this.cfg?.words.length) return;
    if (!this.worker) {
      this.worker = new Worker(new URL("./wake.worker.ts", import.meta.url), { type: "module" });
      this.worker.onmessage = (e: MessageEvent<WorkerOut>) => this.onWorker(e.data);
      this.worker.onerror = (e) => this.setStatus("error", e.message || "Wake word engine failed to start");
    }
    this.workerReady = false;
    this.loaded = this.cfg.words.join(",");
    this.post({ type: "init", words: this.cfg.words, threshold: this.cfg.threshold });
  }

  private onWorker(msg: WorkerOut): void {
    switch (msg.type) {
      case "ready":
        this.workerReady = true;
        this.report({ event: "ready", words: msg.words, load_ms: msg.loadMs, rate: this.ctx?.sampleRate });
        if (this.ctx?.state === "running") this.setStatus("listening");
        break;
      case "wake":
        this.report({ event: "detected", word: msg.word, score: msg.score });
        if (this.detecting && !this.asleep && !this.sink) this.onWake?.(msg.word, msg.score);
        break;
      case "near":
        this.report({ event: "near_miss", word: msg.word, score: msg.score, threshold: this.cfg?.threshold });
        break;
      case "stats":
        this.report({ event: "speed", frame_ms: msg.frameMs });
        break;
      case "error":
        this.setStatus("error", msg.message);
        break;
    }
  }

  private onFrame(pcm: Int16Array): void {
    const lvl = level(pcm);
    this.recent.push(pcm);
    if (this.recent.length > RECENT_FRAMES) this.recent.shift();
    if (!this.sink) {
      this.levels.push(lvl);
      if (this.levels.length > FLOOR_FRAMES) this.levels.shift();
    }
    if (this.sink) this.sink(pcm, lvl);
    else {
      const listening = this.detecting && !this.asleep;
      if (listening && this.workerReady) this.post({ type: "frame", pcm });
      if (listening && this.spotting) this.spotPhrase(pcm, lvl);
      if (listening && this.music) this.spotLoud(lvl);
    }
  }

  /** A voice well over the music for about half a second (a beat or a hit is shorter). */
  private spotLoud(lvl: number): void {
    // Against the music's loud moments, not its quiet ones: a song's own chorus must not lower it.
    const peak = this.levels.length > 10 ? musicPeak(this.levels) : 1;
    this.loudMs = lvl > peak + LOUD_OVER_MUSIC ? this.loudMs + FRAME_MS : 0;
    const now = performance.now();
    if (this.loudMs >= LOUD_MS && now - this.lastLoud > 5000) {
      this.lastLoud = now;
      this.loudMs = 0;
      this.onLoud?.();
    }
  }

  /** Energy VAD: a burst of speech, then 0.4 s of quiet (or 3.5 s at most) -> onPhrase. */
  private spotPhrase(pcm: Int16Array, lvl: number): void {
    const sp = this.spot;
    const floor = this.levels.length > 5 ? noiseFloor(this.levels) : 0.2;
    if (!sp.active) {
      sp.loudRun = lvl > floor + 0.12 ? sp.loudRun + FRAME_MS : 0;
      if (sp.loudRun >= 160) {
        sp.active = true;
        sp.frames = this.recent.slice(-6); // the start of the word, before it was loud enough
        sp.speechMs = sp.loudRun;
        sp.silentMs = 0;
      }
      return;
    }
    sp.frames.push(pcm);
    if (lvl > floor + 0.07) {
      sp.speechMs += FRAME_MS;
      sp.silentMs = 0;
    } else sp.silentMs += FRAME_MS;
    const ms = sp.frames.length * FRAME_MS;
    if (sp.silentMs >= 400 || ms >= 3500) {
      const frames = sp.frames;
      const speech = sp.speechMs;
      this.spot = { frames: [], loudRun: 0, speechMs: 0, silentMs: 0, active: false };
      // A click or a key is shorter than any name; a long stretch is talk, TV or music.
      if (speech >= 240) this.onPhrase?.(encodeWav(frames), frames.length * FRAME_MS);
    }
  }

  private async ensureRunning(): Promise<void> {
    const ctx = this.ctx;
    if (!ctx || !this.wanted) return;
    if (ctx.state !== "running") {
      try {
        await Promise.race([ctx.resume(), sleep(700)]);
      } catch {
        /* needs a gesture */
      }
    }
    if (this.ctx !== ctx) return;
    if (ctx.state === "running") {
      this.disarmGesture();
      this.setStatus(this.workerReady || !this.cfg?.words.length ? "listening" : "starting");
    } else {
      this.setStatus("needs-tap");
      this.armGesture();
    }
  }

  private armGesture(): void {
    if (this.gesture) return;
    const go = () => {
      this.disarmGesture();
      this.unlock();
    };
    this.gesture = go;
    GESTURES.forEach((g) => window.addEventListener(g, go, { capture: true, passive: true }));
  }

  private disarmGesture(): void {
    if (!this.gesture) return;
    const go = this.gesture;
    GESTURES.forEach((g) => window.removeEventListener(g, go, { capture: true }));
    this.gesture = null;
  }

  private lost(reason: string): void {
    if (!this.stream) return;
    this.report({ event: "lost", reason });
    this.teardown();
    if (!this.wanted || !this.cfg) return;
    const cfg = this.cfg;
    // The OS took the microphone (call, Siri, screen lock): reopen when we are visible again.
    if (document.visibilityState === "visible") setTimeout(() => this.wanted && void this.start(cfg), 1000);
    else this.setStatus("starting");
  }

  private onVisible(): void {
    if (document.visibilityState !== "visible" || !this.wanted || !this.cfg) return;
    const track = this.stream?.getAudioTracks()[0];
    if (!this.stream || !track || track.readyState === "ended") {
      this.teardown();
      void this.start(this.cfg);
    } else {
      void this.ensureRunning();
    }
  }

  private teardown(): void {
    this.endRecording?.();
    this.sink = null;
    this.endRecording = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    if (this.node) this.node.port.onmessage = null;
    this.node = null;
    if (this.ctx && this.ctx.state !== "closed") void this.ctx.close().catch(() => undefined);
    this.ctx = null;
    this.worker?.terminate();
    this.worker = null;
    this.workerReady = false;
    this.loaded = "";
    this.recent = [];
    this.levels = [];
  }

  private post(msg: WorkerIn): void {
    this.worker?.postMessage(msg);
  }

  private report(event: Record<string, unknown>): void {
    try {
      this.onReport?.(event);
    } catch {
      /* diagnostics only */
    }
  }

  private setStatus(status: WakeStatus, detail = ""): void {
    if (status === this.status && detail === this.detail) return;
    this.status = status;
    this.detail = detail;
    if (status !== "starting") this.report({ event: "status", status, ...(detail ? { detail } : {}) });
    this.subscribers.forEach((fn) => fn(status));
  }
}

export const voiceListener = new VoiceListener();
