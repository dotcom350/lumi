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
  camera?: string; // the camera in use and its size
  tried?: string; // cameras tried that gave nothing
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

/** Whether the video shows a picture within the time (a camera can open and send nothing). */
function firstFrame(video: HTMLVideoElement, ms: number): Promise<boolean> {
  return new Promise((resolve) => {
    const start = performance.now();
    const check = () => {
      if (video.readyState >= 2 && video.videoWidth > 2) return resolve(true);
      if (performance.now() - start > ms) return resolve(false);
      window.setTimeout(check, 150);
    };
    check();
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

  /**
   * The camera: the first one that actually gives pictures. A PC can list several (a virtual one
   * from OBS or Phone Link, one with its shutter closed) and the default may send nothing, so each
   * is tried in turn. If its stream ends later (Windows suspends it, another app takes it), it's
   * opened again.
   */
  private async openCamera(): Promise<void> {
    const size = { width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 20, max: 30 } };
    const tried: string[] = [];
    let lastError: unknown = null;
    const attempt = async (what: string, constraints: MediaStreamConstraints): Promise<boolean> => {
      if (this.stopped) return false;
      this.stage = `opening camera: ${what}`;
      let stream: MediaStream;
      try {
        stream = await askCamera(constraints, 10_000);
      } catch (e) {
        lastError = e;
        tried.push(`${what}: ${(e as Error).name}`);
        if ((e as Error).name === "NotAllowedError") throw e; // no permission: asking again won't help
        return false;
      }
      const track = stream.getVideoTracks()[0];
      const label = track?.label || what;
      this.stage = `waiting for pictures: ${label}`;
      const video = this.video ?? document.createElement("video");
      video.muted = true;
      video.playsInline = true;
      video.setAttribute("playsinline", "");
      video.srcObject = stream;
      void video.play().catch(() => undefined);
      if (!(await firstFrame(video, 6000)) || this.stopped) {
        tried.push(`${label}: no pictures`);
        stream.getTracks().forEach((t) => t.stop());
        video.srcObject = null;
        return false;
      }
      if (this.stopped) {
        stream.getTracks().forEach((t) => t.stop());
        return false;
      }
      this.stream?.getTracks().forEach((t) => t.stop());
      this.stream = stream;
      this.video = video;
      const set = track?.getSettings?.() ?? {};
      this.stats.camera = `${label} ${set.width ?? video.videoWidth}x${set.height ?? video.videoHeight}`;
      track?.addEventListener("ended", () => {
        if (this.stopped || this.stream !== stream) return;
        this.stats.lastError = "camera ended";
        this.stats.recoveries++;
        window.setTimeout(() => void this.openCamera().catch((e) => (this.stats.lastError = `camera reopen: ${(e as Error).name}`)), 1500);
      });
      return true;
    };

    let ok = await attempt("default", { video: { facingMode: "user", ...size }, audio: false });
    if (!ok && !this.stopped) {
      // each camera on its own (labels show once the camera is allowed)
      const cams = (await navigator.mediaDevices.enumerateDevices().catch(() => [])).filter((d) => d.kind === "videoinput");
      for (const [n, cam] of cams.entries()) {
        if (ok || this.stopped) break;
        ok = await attempt(cam.label || `camera ${n + 1}`, { video: { deviceId: { exact: cam.deviceId }, ...size }, audio: false });
      }
    }
    if (!ok && !this.stopped) ok = await attempt("plain", { video: true, audio: false });
    this.stats.tried = tried.join("; ").slice(0, 300);
    if (!ok && !this.stopped) {
      const e = lastError instanceof Error ? lastError : new Error(`no camera gives pictures (${this.stats.tried})`);
      throw e;
    }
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
