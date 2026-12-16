// @vitest-environment node
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import * as ort from "onnxruntime-web/wasm";
import { beforeAll, describe, expect, it } from "vitest";

import { FRAME, WakeWordDetector } from "@/display/wake/detector";

const here = (p: string) => fileURLToPath(new URL(p, import.meta.url));
const model = (name: string) => readFileSync(here(`../display/wake/models/${name}.onnx`));
// Scores from the Python openwakeword 0.6 package for the same clips, frame by frame.
const reference = JSON.parse(readFileSync(here("./fixtures/openwakeword-scores.json"), "utf8")) as Record<string, number[]>;

function pcm(name: string): Int16Array {
  const wav = readFileSync(here(`./fixtures/${name}.wav`));
  const data = wav.indexOf("data") + 8; // 16 kHz mono s16 from ffmpeg
  return new Int16Array(wav.buffer.slice(wav.byteOffset + data, wav.byteOffset + wav.length - ((wav.length - data) % 2)));
}

let detector: WakeWordDetector;

async function scores(name: string): Promise<number[]> {
  await detector.reset();
  const audio = pcm(name);
  const out: number[] = [];
  for (let i = 0; i + FRAME <= audio.length; i += FRAME) out.push((await detector.process(audio.subarray(i, i + FRAME))).hey_jarvis);
  return out;
}

describe("browser wake word (openWakeWord port)", () => {
  beforeAll(async () => {
    ort.env.wasm.numThreads = 1;
    ort.env.wasm.wasmPaths = here("../../node_modules/onnxruntime-web/dist/");
    detector = await WakeWordDetector.create(ort, {
      melspectrogram: model("melspectrogram"),
      embedding: model("embedding_model"),
      words: { hey_jarvis: model("hey_jarvis_v0.1") },
    });
  }, 30_000);

  it("hears “Hey Jarvis” where the Python reference does, with the same scores", async () => {
    const got = await scores("hey-jarvis");
    const want = reference["hey-jarvis"];
    expect(got).toHaveLength(want.length);
    // The first 16 frames still hold the random noise the history is seeded with.
    for (let i = 16; i < want.length; i++) expect(Math.abs(got[i] - want[i])).toBeLessThan(0.02);
    const peak = got.indexOf(Math.max(...got));
    expect(got[peak]).toBeGreaterThan(0.9);
    expect(peak).toBe(want.indexOf(Math.max(...want)));
  }, 30_000);

  it("stays quiet for other speech", async () => {
    const got = await scores("not-jarvis");
    expect(Math.max(...got)).toBeLessThan(0.05);
  }, 30_000);

  it("reports zero during warm-up after a reset", async () => {
    await detector.reset();
    const frame = pcm("hey-jarvis").subarray(0, FRAME);
    for (let i = 0; i < 5; i++) expect((await detector.process(frame)).hey_jarvis).toBe(0);
  });
});
