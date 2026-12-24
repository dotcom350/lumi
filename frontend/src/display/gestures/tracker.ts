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

/** True when the device has a camera (labels stay hidden until it is allowed; the kind is enough). */
export async function hasCamera(): Promise<boolean> {
  try {
    return (await navigator.mediaDevices?.enumerateDevices())?.some((d) => d.kind === "videoinput") ?? false;
  } catch {
    return false;
  }
}

export class HandTracker {
  private stream: MediaStream | null = null;
  private video: HTMLVideoElement | null = null;
  private recognizer: Recognizer | null = null;
  private timer = 0;
  private stopped = false;
  private lastHands = 0;
  private lastTs = 0;

  constructor(private readonly onFrame: (hands: Hand[], t: number) => void) {}

  async start(): Promise<void> {
    this.stopped = false;
    const stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 20, max: 30 } },
      audio: false,
    });
    if (this.stopped) return stream.getTracks().forEach((t) => t.stop());
    this.stream = stream;
    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.setAttribute("playsinline", "");
    video.srcObject = stream;
    await video.play();
    this.video = video;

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
    try {
      this.recognizer = await GestureRecognizer.createFromOptions(files, options("GPU"));
    } catch {
      this.recognizer = await GestureRecognizer.createFromOptions(files, options("CPU")); // no WebGL2 (some WebViews)
    }
    if (this.stopped) return this.stop();
    this.lastHands = performance.now();
    this.loop();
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
    if (this.stopped || !this.recognizer || !this.video) return;
    const now = performance.now();
    let hands: Hand[] = [];
    if (this.video.readyState >= 2 && !document.hidden) {
      // Timestamps must only grow.
      const ts = Math.max(this.lastTs + 1, Math.round(now));
      this.lastTs = ts;
      try {
        const r = this.recognizer.recognizeForVideo(this.video, ts);
        hands = r.landmarks.map((landmarks, i) => ({
          landmarks,
          gesture: r.gestures[i]?.[0]?.categoryName ?? "None",
          score: r.gestures[i]?.[0]?.score ?? 0,
        }));
      } catch {
        /* a dropped frame */
      }
    }
    if (hands.length) this.lastHands = now;
    // Whatever goes wrong handling one frame, the next one still comes (the hand never stops being followed).
    try {
      this.onFrame(hands, now);
    } catch (e) {
      console.warn("gestures: frame skipped", e);
    }
    const idle = now - this.lastHands > IDLE_AFTER_MS;
    this.timer = window.setTimeout(this.loop, Math.max(0, (idle ? IDLE_MS : ACTIVE_MS) - (performance.now() - now)));
  };
}
