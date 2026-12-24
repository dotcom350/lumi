/**
 * The front camera, read by MediaPipe's hand gesture model, all on the device (nothing leaves it:
 * the model and its runtime are served by Lumi itself, frames never go to the server).
 *
 * Runs at ~15 frames a second while hands are about, ~4 when none has been seen for a while.
 */
import wasmBinaryPath from "@mediapipe/tasks-vision/vision_wasm_internal.wasm?url";
import wasmLoaderPath from "@mediapipe/tasks-vision/vision_wasm_internal.js?url";

import type { Hand } from "./hands";

const MODEL_URL = new URL("./models/gesture_recognizer.task", import.meta.url).href;
const ACTIVE_MS = 66;
const IDLE_MS = 250;
const IDLE_AFTER_MS = 8000;

type Recognizer = import("@mediapipe/tasks-vision").GestureRecognizer;

/** How the tracker is doing, for the diagnostics the display sends to the server. */
export interface TrackerStats {
  delegate: "GPU" | "CPU" | "";
  frames: number; // frames read since the last report
  withHands: number; // of them, with a hand found
  errors: number; // frames the model failed on
  lastError: string;
  recoveries: number; // model rebuilt or camera reopened
  video: string; // the camera: ready state, track state, size
}

const REBUILD_AFTER_ERRORS = 20; // the model failing this many frames in a row is rebuilt

/** True when the device has a camera (labels stay hidden until it is allowed; the kind is enough). */
export async function hasCamera(): Promise<boolean> {
  try {
    return (await navigator.mediaDevices?.enumerateDevices())?.some((d) => d.kind === "videoinput") ?? false;
  } catch {
    return false;
  }
}

/** getUserMedia with a time limit; a stream that arrives too late is closed at once. */
function askCamera(constraints: MediaStreamConstraints, ms: number): Promise<MediaStream> {
  return new Promise((resolve, reject) => {
    let late = false;
    const timer = window.setTimeout(() => {
      late = true;
      const e = new Error(`no answer in ${ms / 1000} s`);
      e.name = "Timeout";
      reject(e);
    }, ms);
    navigator.mediaDevices.getUserMedia(constraints).then(
      (s) => {
        clearTimeout(timer);
        if (late) s.getTracks().forEach((t) => t.stop());
        else resolve(s);
      },
      (e) => {
        clearTimeout(timer);
        if (!late) reject(e);
      },
    );
  });
}

export class HandTracker {
  private stream: MediaStream | null = null;
  private video: HTMLVideoElement | null = null;
  private recognizer: Recognizer | null = null;
  private timer = 0;
  private stopped = false;
  private lastHands = 0;
  private lastTs = 0;
  private failing = 0;
  private rebuilding = false;
  private delegate: "GPU" | "CPU" | "" = "";
  stats: TrackerStats = { delegate: "", frames: 0, withHands: 0, errors: 0, lastError: "", recoveries: 0, video: "" };

  /** Where starting has got to (reported if it hangs). */
  stage = "idle";

  constructor(private readonly onFrame: (hands: Hand[], t: number) => void) {}

  async start(): Promise<void> {
    this.stopped = false;
    await this.openCamera();
    if (this.stopped) return this.stop();
    this.stage = "loading model";
    await this.buildModel(false);
    if (this.stopped) return;
    this.stage = "running";
    if (this.stopped) return this.stop();
    this.lastHands = performance.now();
    this.loop();
  }

  /** The camera; if its stream ends (Windows suspends it, another app takes it), it's opened again. */
  private async openCamera(): Promise<void> {
    // Asking for the camera can hang (a camera just released, a busy driver): give up after a while
    // and ask again, the last times with the plainest request.
    const tries: MediaStreamConstraints[] = [
      { video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 20, max: 30 } }, audio: false },
      { video: true, audio: false },
      { video: true, audio: false },
    ];
    let stream: MediaStream | null = null;
    let lastError: unknown = null;
    for (let i = 0; i < tries.length && !stream && !this.stopped; i++) {
      this.stage = `opening camera (try ${i + 1})`;
      try {
        stream = await askCamera(tries[i], 10_000);
      } catch (e) {
        lastError = e;
        this.stats.lastError = `camera: ${(e as Error).name} ${(e as Error).message}`.slice(0, 160);
        if ((e as Error).name === "NotAllowedError") throw e; // no permission: asking again won't help
        await new Promise((r) => setTimeout(r, 1500 * (i + 1)));
      }
    }
    if (!stream) throw lastError ?? new Error("camera unavailable");
    if (this.stopped) return stream.getTracks().forEach((t) => t.stop());
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = stream;
    const video = this.video ?? document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.setAttribute("playsinline", "");
    video.srcObject = stream;
    await video.play();
    this.video = video;
    stream.getVideoTracks()[0]?.addEventListener("ended", () => {
      if (this.stopped || this.stream !== stream) return;
      this.stats.lastError = "camera ended";
      this.stats.recoveries++;
      window.setTimeout(() => void this.openCamera().catch((e) => (this.stats.lastError = `camera reopen: ${(e as Error).name}`)), 1500);
    });
  }

  /** The model, on the GPU when it can be (CPU otherwise, or when the GPU keeps failing). */
  private async buildModel(cpuOnly: boolean): Promise<void> {
    const { GestureRecognizer } = await import("@mediapipe/tasks-vision");
    const options = (delegate: "GPU" | "CPU") => ({
      baseOptions: { modelAssetPath: MODEL_URL, delegate },
      runningMode: "VIDEO" as const,
      numHands: 2,
      minHandDetectionConfidence: 0.6,
      minHandPresenceConfidence: 0.6,
      minTrackingConfidence: 0.5,
    });
    const files = { wasmLoaderPath, wasmBinaryPath };
    const old = this.recognizer;
    this.recognizer = null;
    old?.close();
    if (!cpuOnly) {
      try {
        this.recognizer = await GestureRecognizer.createFromOptions(files, options("GPU"));
        this.delegate = "GPU";
      } catch (e) {
        this.stats.lastError = `GPU model: ${(e as Error).message?.slice(0, 120)}`;
      }
    }
    if (!this.recognizer) {
      this.recognizer = await GestureRecognizer.createFromOptions(files, options("CPU")); // no WebGL2 (some WebViews)
      this.delegate = "CPU";
    }
    this.stats.delegate = this.delegate;
  }

  /** The model keeps failing (a lost GPU context does that): build it again, on the CPU the second time. */
  private rebuild() {
    if (this.rebuilding) return;
    this.rebuilding = true;
    this.stats.recoveries++;
    const cpu = this.delegate === "GPU" && this.stats.recoveries > 1;
    void this.buildModel(cpu)
      .catch((e) => (this.stats.lastError = `rebuild: ${(e as Error).message?.slice(0, 120)}`))
      .finally(() => {
        this.rebuilding = false;
        this.failing = 0;
        this.lastTs = 0;
      });
  }

  stop(): void {
    this.stopped = true;
    clearTimeout(this.timer);
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    if (this.video) this.video.srcObject = null;
    this.video = null;
    this.recognizer?.close();
    this.recognizer = null;
  }

  private loop = () => {
    if (this.stopped) return;
    const now = performance.now();
    let hands: Hand[] = [];
    if (this.recognizer && this.video && !this.rebuilding && this.video.readyState >= 2 && !document.hidden) {
      // Timestamps must only grow.
      const ts = Math.max(this.lastTs + 1, Math.round(now));
      this.lastTs = ts;
      this.stats.frames++;
      try {
        const r = this.recognizer.recognizeForVideo(this.video, ts);
        hands = r.landmarks.map((landmarks, i) => ({
          landmarks,
          gesture: r.gestures[i]?.[0]?.categoryName ?? "None",
          score: r.gestures[i]?.[0]?.score ?? 0,
        }));
        this.failing = 0;
        if (hands.length) this.stats.withHands++;
      } catch (e) {
        // One dropped frame is nothing; failing every frame means the model is broken: rebuild it.
        this.stats.errors++;
        this.stats.lastError = String((e as Error)?.message ?? e).slice(0, 160);
        if (++this.failing >= REBUILD_AFTER_ERRORS) this.rebuild();
      }
    }
    const v = this.video;
    const track = this.stream?.getVideoTracks()[0];
    this.stats.video = v ? `ready=${v.readyState} track=${track?.readyState ?? "none"}${track?.muted ? " muted" : ""} ${v.videoWidth}x${v.videoHeight}${document.hidden ? " hidden" : ""}` : "none";
    if (hands.length) this.lastHands = now;
    // Whatever goes wrong handling one frame, the next one still comes (the hand never stops being followed).
    try {
      this.onFrame(hands, now);
    } catch (e) {
      this.stats.lastError = `frame handler: ${String((e as Error)?.message ?? e).slice(0, 140)}`;
      console.warn("gestures: frame skipped", e);
    }
    const idle = now - this.lastHands > IDLE_AFTER_MS;
    this.timer = window.setTimeout(this.loop, Math.max(0, (idle ? IDLE_MS : ACTIVE_MS) - (performance.now() - now)));
  };

  /** The stats since the last call (counters start again). */
  takeStats(): TrackerStats {
    const out = { ...this.stats };
    this.stats = { ...this.stats, frames: 0, withHands: 0, errors: 0 };
    return out;
  }
}
