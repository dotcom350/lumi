// @vitest-environment node
import { describe, expect, it } from "vitest";

import { PcmFollower, type PcmSource } from "@/display/pcm/follower";
import { PcmStream } from "@/display/pcm/stream";

class FakeBuffer {
  data: Float32Array[];
  constructor(
    public numberOfChannels: number,
    public length: number,
    public sampleRate: number,
  ) {
    this.data = Array.from({ length: numberOfChannels }, () => new Float32Array(length));
  }
  get duration() {
    return this.length / this.sampleRate;
  }
  getChannelData(c: number) {
    return this.data[c];
  }
}

class FakeSource {
  buffer: FakeBuffer | null = null;
  started: [number, number] | null = null;
  stopped = false;
  onended: (() => void) | null = null;
  connect() {
    return this;
  }
  disconnect() {}
  start(when: number, offset = 0) {
    this.started = [when, offset];
  }
  stop() {
    this.stopped = true;
  }
}

class FakeCtx {
  sampleRate = 48000;
  currentTime = 0;
  state = "running";
  destination = {};
  sources: FakeSource[] = [];
  createBuffer(ch: number, n: number, r: number) {
    return new FakeBuffer(ch, n, r);
  }
  createBufferSource() {
    const s = new FakeSource();
    this.sources.push(s);
    return s;
  }
  createGain() {
    return { gain: { value: 1, setTargetAtTime() {} }, connect() {}, disconnect() {} };
  }
  live() {
    return this.sources.filter((s) => s.started && !s.stopped);
  }
}

/** Interleaved 16-bit stereo: left = sample index % 1000, right = -left. */
function pcm(seconds: number, rate = 48000, from = 0) {
  const n = Math.round(seconds * rate);
  const s = new Int16Array(n * 2);
  for (let i = 0; i < n; i++) {
    s[2 * i] = (from + i) % 1000;
    s[2 * i + 1] = -((from + i) % 1000);
  }
  return new Uint8Array(s.buffer);
}

const asCtx = (c: FakeCtx) => c as unknown as BaseAudioContext;
const out = {} as AudioNode;

describe("PCM stream (iOS media sound through Web Audio)", () => {
  it("reassembles samples split at any byte", () => {
    const ctx = new FakeCtx();
    const s = new PcmStream(asCtx(ctx), out, null);
    const bytes = pcm(1.25);
    let at = 0;
    for (const size of [1, 3, 5, 4096, 7, 65537, 2, 1000003]) {
      s.ingest(bytes.subarray(at, Math.min(bytes.length, at + size)));
      at = Math.min(bytes.length, at + size);
    }
    s.ingest(bytes.subarray(at));
    s.finish();
    expect(s.received).toBeCloseTo(1.25, 6);
    s.playAt(0.5);
    const src = ctx.sources[0];
    expect(src.buffer!.getChannelData(0)[10]).toBeCloseTo(((24000 + 10) % 1000) / 32768, 6);
    expect(src.buffer!.getChannelData(1)[10]).toBeCloseTo(-((24000 + 10) % 1000) / 32768, 6);
  });

  it("schedules buffers back to back, a second ahead", () => {
    const ctx = new FakeCtx();
    const s = new PcmStream(asCtx(ctx), out, null);
    s.ingest(pcm(5));
    s.playAt(0);
    // 0 sounds "now": the first buffer starts 50 ms later, 50 ms in; the next ones join exactly.
    expect(ctx.sources.map((x) => x.started)).toEqual([
      [expect.closeTo(0.05, 9), expect.closeTo(0.05, 9)],
      [expect.closeTo(0.5, 9), 0],
      [expect.closeTo(1, 9), 0],
    ]);
    ctx.currentTime = 0.6;
    s.pump();
    const starts = ctx.sources.map((x) => x.started![0]);
    expect(starts).toHaveLength(4);
    starts.slice(1).forEach((w, k) => expect(w).toBeCloseTo((k + 1) * 0.5, 9));
    expect(s.position()).toBeCloseTo(0.6, 9);
  });

  it("starts inside a buffer and moves without overlapping sound", () => {
    const ctx = new FakeCtx();
    const s = new PcmStream(asCtx(ctx), out, null);
    s.ingest(pcm(5));
    ctx.currentTime = 2;
    s.playAt(0.7);
    expect(ctx.sources[0].started![0]).toBeCloseTo(2.05, 9);
    expect(ctx.sources[0].started![1]).toBeCloseTo(0.25, 9);
    expect(ctx.sources[1].started![0]).toBeCloseTo(2.3, 9);
    expect(s.position()).toBeCloseTo(0.7, 9);
    s.playAt(3.1);
    expect(ctx.sources.slice(0, 2).every((x) => x.stopped)).toBe(true);
    expect(ctx.live()[0].started![1]).toBeCloseTo(0.15, 9);
  });

  it("knows when it waits for sound and when it is finished", () => {
    const ctx = new FakeCtx();
    const s = new PcmStream(asCtx(ctx), out, null);
    s.ingest(pcm(0.5));
    s.playAt(0);
    expect(s.starved).toBe(true);
    s.finish();
    ctx.currentTime = 0.3;
    s.pump();
    expect(s.starved).toBe(false);
  });

  it("forgets sound well behind the play head", () => {
    const ctx = new FakeCtx();
    const s = new PcmStream(asCtx(ctx), out, null);
    s.ingest(pcm(20));
    s.playAt(0);
    for (let t = 0.25; t < 15; t += 0.25) {
      ctx.currentTime = t;
      s.pump();
    }
    s.playAt(1); // too far back: nothing left to play there
    expect(ctx.live()).toHaveLength(0);
    s.playAt(12);
    expect(ctx.live().length).toBeGreaterThan(0);
  });
});

function element(over: Partial<HTMLMediaElement> = {}) {
  return { paused: false, ended: false, readyState: 4, currentTime: 0, ...over } as HTMLMediaElement;
}

function harness(live = false) {
  const ctx = new FakeCtx();
  const urls: string[] = [];
  const streams: PcmStream[] = [];
  let now = 0;
  const f = new PcmFollower({
    context: () => asCtx(ctx),
    stream: (c, o, url) => {
      urls.push(url);
      const s = new PcmStream(c, o, null);
      streams.push(s);
      return s;
    },
    now: () => now,
  });
  const actives: boolean[] = [];
  f.onActive = (on) => actives.push(on);
  const el = element();
  let clock = 0;
  const source: PcmSource = live
    ? { key: "radio", live: true, url: () => "radio?pcm" }
    : { key: "video", live: false, clock: () => 100 + clock, url: (t, rate) => `pcm?t=${t.toFixed(2)}&rate=${rate}` };
  return {
    ctx,
    f,
    el,
    urls,
    streams,
    actives,
    source,
    setClock: (c: number) => (clock = c),
    advance: (ms: number) => {
      now += ms;
      ctx.currentTime += ms / 1000;
    },
  };
}

describe("PCM follower", () => {
  it("follows a video's clock and takes over its sound once audio flows", () => {
    const h = harness();
    h.f.follow(h.el, h.source);
    expect(h.urls).toEqual(["pcm?t=100.00&rate=48000"]);
    expect(h.f.active).toBe(false); // nothing received yet: the element keeps its sound
    h.streams[0].ingest(pcm(10));
    h.setClock(0.25);
    h.advance(250);
    h.f.tick();
    expect(h.f.active).toBe(true);
    expect(h.actives).toEqual([true]);
    // In sync with the element (within the drift tolerance).
    for (let i = 0; i < 8; i++) {
      h.setClock(0.25 + (i + 1) * 0.25);
      h.advance(250);
      h.f.tick();
      expect(h.streams[0].position()).toBeCloseTo(0.25 + (i + 1) * 0.25, 6);
    }
  });

  it("restarts the stream where the element jumps to, and corrects drift", () => {
    const h = harness();
    h.f.follow(h.el, h.source);
    h.streams[0].ingest(pcm(10));
    h.advance(3000);
    h.setClock(3);
    h.f.tick();
    h.setClock(3.4); // the element got ahead (stall on our side): re-anchor
    h.advance(100);
    h.f.tick();
    expect(h.streams[0].position()).toBeCloseTo(3.4, 6);
    h.setClock(65); // seek far ahead: a new stream from there
    h.advance(3000);
    h.f.tick();
    expect(h.urls.at(-1)).toBe("pcm?t=165.00&rate=48000");
  });

  it("pauses with the element and gives the sound back when the stream fails", () => {
    const h = harness();
    h.f.follow(h.el, h.source);
    h.streams[0].ingest(pcm(5));
    h.advance(250);
    h.setClock(0.25);
    h.f.tick();
    expect(h.f.active).toBe(true);
    (h.el as { paused: boolean }).paused = true;
    h.f.tick();
    expect(h.streams[0].playing).toBe(false);
    (h.el as { paused: boolean }).paused = false;
    h.streams[0].failed = true;
    h.f.tick();
    expect(h.f.active).toBe(false);
    expect(h.actives).toEqual([true, false]);
    h.advance(10_000);
    h.f.tick();
    expect(h.urls).toHaveLength(1); // that source isn't tried again
  });

  it("plays radio while it plays and waits out gaps", () => {
    const h = harness(true);
    h.f.follow(h.el, h.source);
    expect(h.urls).toEqual(["radio?pcm"]);
    const s = h.streams[0];
    h.f.tick();
    expect(s.playing).toBe(false); // less than a second buffered
    s.ingest(pcm(1.5));
    h.f.tick();
    expect(s.playing).toBe(true);
    h.advance(1500);
    h.f.tick();
    expect(s.playing).toBe(false); // ran dry: wait for more
    s.ingest(pcm(1.2));
    h.f.tick();
    expect(s.playing).toBe(true);
    (h.el as { paused: boolean }).paused = true;
    h.f.tick();
    expect(h.f.active).toBe(true); // the element stays muted
    (h.el as { paused: boolean }).paused = false;
    h.f.tick();
    expect(h.urls).toEqual(["radio?pcm", "radio?pcm"]); // back at the live edge
  });

  it("keeps the element muted for the next video once it has worked, unless a stream stays silent", () => {
    const h = harness();
    h.f.follow(h.el, h.source);
    h.streams[0].ingest(pcm(5));
    h.advance(250);
    h.setClock(0.25);
    h.f.tick();
    expect(h.f.active).toBe(true);
    h.f.stop();
    h.f.follow(h.el, { ...h.source, key: "next video" });
    expect(h.f.active).toBe(true); // no full-volume blip while the new stream starts
    expect(h.actives).toEqual([true]);
    for (let i = 0; i < 40; i++) {
      h.advance(250);
      h.f.tick();
    }
    expect(h.f.active).toBe(false); // 8 s of picture without sound: the element speaks again
  });

  it("opens the sound before the picture starts and follows a seek right away", () => {
    const h = harness();
    (h.el as { readyState: number }).readyState = 1;
    h.f.follow(h.el, h.source);
    expect(h.urls).toEqual(["pcm?t=100.00&rate=48000"]);
    h.setClock(30); // the element jumps to where it resumes, before playing
    h.f.tick();
    expect(h.urls.at(-1)).toBe("pcm?t=130.00&rate=48000");
  });

  it("does nothing until the audio context runs", () => {
    const h = harness();
    h.ctx.state = "suspended";
    h.f.follow(h.el, h.source);
    expect(h.urls).toHaveLength(0);
    h.ctx.state = "running";
    h.f.tick();
    expect(h.urls).toHaveLength(1);
  });
});
