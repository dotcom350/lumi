/**
 * Wake word worker: runs the openWakeWord models (onnxruntime-web, WebAssembly) off the
 * main thread so animations stay smooth. Receives 80 ms frames, posts detections.
 */
import * as ort from "onnxruntime-web/wasm";

import { WakeWordDetector, type WakeWordId } from "./detector";

const MODEL_URLS: Record<"melspectrogram" | "embedding" | WakeWordId, string> = {
  melspectrogram: new URL("./models/melspectrogram.onnx", import.meta.url).href,
  embedding: new URL("./models/embedding_model.onnx", import.meta.url).href,
  hey_jarvis: new URL("./models/hey_jarvis_v0.1.onnx", import.meta.url).href,
  alexa: new URL("./models/alexa_v0.1.onnx", import.meta.url).href,
  hey_mycroft: new URL("./models/hey_mycroft_v0.1.onnx", import.meta.url).href,
};

export type WorkerIn =
  | { type: "init"; words: WakeWordId[]; threshold: number }
  | { type: "threshold"; threshold: number }
  | { type: "frame"; pcm: Int16Array }
  | { type: "reset" };

export type WorkerOut =
  | { type: "ready"; words: WakeWordId[]; loadMs: number }
  | { type: "wake"; word: WakeWordId; score: number }
  | { type: "near"; word: WakeWordId; score: number }
  | { type: "stats"; frameMs: number }
  | { type: "error"; message: string };

const NEAR_MIN = 0.15; // a score bump this high that stays under the threshold is reported (calibration)
const MAX_BACKLOG = 12; // ~1 s; a device too slow to keep up drops audio instead of lagging

let detector: WakeWordDetector | null = null;
let threshold = 0.5;
let queue: Int16Array[] = [];
let busy = false;
let pendingReset = false;
let generation = 0;
const peaks = new Map<string, number>();
let timed = 0;
let totalMs = 0;

const post = (msg: WorkerOut) => (self as unknown as Worker).postMessage(msg);

async function load(url: string): Promise<Uint8Array> {
  const resp = await fetch(url);
  if (!resp.ok) throw new Error(`Could not load ${url.split("/").pop()} (HTTP ${resp.status})`);
  return new Uint8Array(await resp.arrayBuffer());
}

async function init(words: WakeWordId[]) {
  const started = performance.now();
  const gen = ++generation;
  detector = null;
  queue = [];
  ort.env.wasm.numThreads = 1; // threads need cross-origin isolation, which the display does not have
  const [melspectrogram, embedding, ...models] = await Promise.all([
    load(MODEL_URLS.melspectrogram),
    load(MODEL_URLS.embedding),
    ...words.map((w) => load(MODEL_URLS[w])),
  ]);
  const created = await WakeWordDetector.create(
    ort,
    { melspectrogram, embedding, words: Object.fromEntries(words.map((w, i) => [w, models[i]])) },
    { executionProviders: ["wasm"], graphOptimizationLevel: "all" },
  );
  if (gen !== generation) return;
  detector = created;
  post({ type: "ready", words: created.words, loadMs: Math.round(performance.now() - started) });
}

async function drain() {
  if (busy) return;
  busy = true;
  try {
    while (detector && (pendingReset || queue.length)) {
      const d = detector;
      if (pendingReset) {
        pendingReset = false;
        peaks.clear();
        await d.reset();
        continue;
      }
      if (queue.length > MAX_BACKLOG) queue = queue.slice(-2);
      const frame = queue.shift()!;
      const t0 = performance.now();
      const scores = await d.process(frame);
      if (d !== detector) continue;
      if (timed < 200) {
        totalMs += performance.now() - t0;
        if (++timed === 200) post({ type: "stats", frameMs: Math.round((totalMs / 200) * 10) / 10 });
      }
      let hit: [WakeWordId, number] | null = null;
      for (const [word, score] of Object.entries(scores) as [WakeWordId, number][]) {
        if (score >= threshold && (!hit || score > hit[1])) hit = [word, score];
        const peak = peaks.get(word) ?? 0;
        if (score > peak) peaks.set(word, score);
        else if (score < 0.05 && peak >= NEAR_MIN && peak < threshold) {
          post({ type: "near", word, score: Math.round(peak * 1000) / 1000 });
          peaks.set(word, 0);
        } else if (score < 0.05) peaks.set(word, 0);
      }
      if (hit) {
        post({ type: "wake", word: hit[0], score: Math.round(hit[1] * 1000) / 1000 });
        queue = [];
        peaks.clear();
        await d.reset();
      }
    }
  } catch (e) {
    post({ type: "error", message: (e as Error).message || String(e) });
  } finally {
    busy = false;
  }
}

self.onmessage = (e: MessageEvent<WorkerIn>) => {
  const msg = e.data;
  switch (msg.type) {
    case "init":
      threshold = msg.threshold;
      init(msg.words).catch((err) => post({ type: "error", message: (err as Error).message || String(err) }));
      break;
    case "threshold":
      threshold = msg.threshold;
      break;
    case "frame":
      if (!detector) return;
      queue.push(msg.pcm);
      void drain();
      break;
    case "reset":
      queue = [];
      pendingReset = true;
      void drain();
      break;
  }
};
