/**
 * Plays a media element's sound through Web Audio instead of the element (iOS ignores an
 * element's volume and can't route HLS into Web Audio). The element keeps playing, muted:
 * it is the picture, the clock and the state machine; this follows it.
 *
 * - Synced sources (videos, library tracks) restart the PCM stream at the element's time
 *   after a seek or a reload and keep it within ~0.1 s of the element's clock.
 * - Live sources (radio) just play while the element plays.
 *
 * `active` turns true once the sound comes from here (the element must then stay muted) and
 * false again if a stream fails or stays silent, so the element's own sound takes over. Once
 * it has worked it stays on across new sources, so a new video doesn't blast at full volume
 * for the moment its stream takes to start.
 */

import { PcmStream } from "./stream";

export interface PcmSource {
  /** Identity: a new key restarts the stream (the element got a new src). */
  key: string;
  /** URL of the sound from absolute media time `t` (seconds) at `rate` Hz. */
  url: (t: number, rate: number) => string;
  live: boolean;
  /** Absolute media time on the element's timeline now (synced sources). */
  clock?: () => number;
}

const DRIFT_S = 0.12; // re-anchor beyond this (lip sync tolerance)
const REOPEN_COOLDOWN_MS = 3000;
const SILENT_LIMIT_MS = 8000; // the element plays but no sound came: give up on this source
const TICK_MS = 250;

export interface FollowerDeps {
  context: () => BaseAudioContext | null;
  stream?: (ctx: BaseAudioContext, out: AudioNode, url: string) => PcmStream;
  now?: () => number;
}

export class PcmFollower {
  private el: HTMLMediaElement | null = null;
  private source: PcmSource | null = null;
  private stream: PcmStream | null = null;
  private base = 0; // absolute media time of the stream's first sample
  private gain: GainNode | null = null;
  private gainCtx: BaseAudioContext | null = null;
  private volume = 1;
  private timer: ReturnType<typeof setInterval> | undefined;
  private failedKey = "";
  private openedAt = -Infinity;
  private playingSince: number | null = null; // the element plays and this stream hasn't sounded yet
  private proven = false; // a stream has sounded (and none failed since)
  /** Element timeline → sound: the sound heard at element time x is media time x - shift. */
  shift = 0;
  active = false;
  onActive?: (active: boolean) => void;
  onReport?: (detail: string) => void;

  constructor(private readonly deps: FollowerDeps) {}

  /** Follow `el` playing `source` (null: stop). Same key and element: nothing changes. */
  follow(el: HTMLMediaElement | null, source: PcmSource | null): void {
    if (el === this.el && source?.key === this.source?.key) return;
    this.closeStream();
    this.el = el;
    this.source = source;
    this.shift = 0;
    if (!source || !el) {
      clearInterval(this.timer);
      this.timer = undefined;
      return;
    }
    this.timer ??= setInterval(() => this.tick(), TICK_MS);
    this.tick();
  }

  setVolume(v: number): void {
    this.volume = Math.max(0, Math.min(1.5, v));
    if (this.gain && this.gainCtx) this.gain.gain.setTargetAtTime(this.volume, this.gainCtx.currentTime, 0.04);
  }

  stop(): void {
    this.follow(null, null);
  }

  /** One step (runs on a timer; public for tests). */
  tick(): void {
    const src = this.source;
    const el = this.el;
    const ctx = this.deps.context();
    if (!src || !el || !ctx || ctx.state !== "running" || src.key === this.failedKey) {
      this.closeStream();
      if (!ctx || ctx.state !== "running") this.proven = false;
      this.setActive(false);
      return;
    }
    const out = this.output(ctx);
    if (src.live) {
      if (el.paused || el.ended) {
        this.closeStream(); // a live stream resumes at the live edge
        return;
      }
      if (!this.stream) this.open(ctx, out, 0);
      const s = this.stream!;
      if (s.failed || this.silent(s, true)) return this.fail(s);
      if (!s.playing) {
        if (s.received - s.head >= 1 || (s.ended && s.received > s.head)) s.playAt(s.head);
      } else {
        s.pump();
        if (s.starved) s.pause(); // wait for a second of sound, then go on
      }
    } else {
      const playing = !el.paused && !el.ended && el.readyState >= 3;
      const now = (src.clock ? src.clock() : el.currentTime) - this.shift;
      let s = this.stream;
      const t = now - this.base;
      const jumped = !s || t < -0.05 || (!s.ended && t > s.received + 20); // a seek or a reload
      const ranOut = !!s && s.ended && t > s.received + 1; // e.g. the stream ended a bit early
      // Opened before the element plays, so the sound is ready when the picture starts.
      if (jumped || (ranOut && this.clock() - this.openedAt > REOPEN_COOLDOWN_MS)) {
        this.open(ctx, out, Math.max(0, now));
        s = this.stream;
      }
      if (!s) return;
      if (s.failed || this.silent(s, playing)) return this.fail(s);
      if (!playing) {
        s.pause();
        this.setActive(this.proven || s.sounding);
        return;
      }
      const want = now - this.base;
      const pos = s.position();
      if (pos === null || Math.abs(pos - want) > DRIFT_S) s.playAt(Math.max(0, want));
      else s.pump();
    }
    if (this.stream?.sounding) this.proven = true;
    this.setActive(this.proven || !!this.stream?.sounding);
  }

  /** The element has been playing a while and this stream hasn't made a sound. */
  private silent(s: PcmStream, playing: boolean): boolean {
    if (s.sounding || !playing) {
      if (s.sounding) this.playingSince = null;
      return false;
    }
    this.playingSince ??= this.clock();
    return this.clock() - this.playingSince > SILENT_LIMIT_MS;
  }

  private open(ctx: BaseAudioContext, out: AudioNode, t: number): void {
    this.closeStream();
    const src = this.source!;
    const url = src.url(t, ctx.sampleRate);
    this.stream = this.deps.stream ? this.deps.stream(ctx, out, url) : new PcmStream(ctx, out, url);
    this.base = src.live ? 0 : t;
    this.openedAt = this.clock();
    this.playingSince = null;
  }

  private fail(s: PcmStream): void {
    this.onReport?.(s.failed ? `stream failed after ${s.received.toFixed(1)} s: the element plays its own sound` : "no sound from the stream: the element plays its own sound");
    this.failedKey = this.source?.key ?? "";
    this.proven = false;
    this.closeStream();
    this.setActive(false);
  }

  private output(ctx: BaseAudioContext): AudioNode {
    if (!this.gain || this.gainCtx !== ctx) {
      this.gain?.disconnect();
      this.gain = ctx.createGain();
      this.gain.gain.value = this.volume;
      this.gain.connect(ctx.destination);
      this.gainCtx = ctx;
    }
    return this.gain;
  }

  private closeStream(): void {
    this.stream?.close();
    this.stream = null;
  }

  private setActive(on: boolean): void {
    if (on === this.active) return;
    this.active = on;
    this.onReport?.(on ? `sound through Web Audio (shift ${this.shift.toFixed(2)} s)` : "sound from the element");
    this.onActive?.(on);
  }

  private clock(): number {
    return this.deps.now ? this.deps.now() : performance.now();
  }
}
