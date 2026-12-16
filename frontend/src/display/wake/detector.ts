/**
 * openWakeWord in the browser: the streaming feature pipeline of openwakeword 0.6
 * (utils.AudioFeatures + model.Model.predict), ported to onnxruntime-web.
 *
 * Every 80 ms frame of 16 kHz audio goes through three ONNX models:
 *   melspectrogram (8 new frames of 32 mel bins) -> Google speech_embedding over the last
 *   76 mel frames (one 96-d feature) -> each wake word model over the last 16 features.
 * Buffers, padding and warm-up mirror the Python reference so scores match it.
 */
import type * as OrtModule from "onnxruntime-web";

export const SAMPLE_RATE = 16000;
export const FRAME = 1280; // 80 ms, the chunk openWakeWord works in
const MEL_CONTEXT = 160 * 3; // extra samples so each chunk yields exactly 8 mel frames
const MEL_BINS = 32;
const MEL_WINDOW = 76; // mel frames per embedding
const MEL_STEP = 8;
const WARMUP_PREDICTIONS = 5; // openWakeWord reports 0 for the first 5 predictions

/** Wake words shipped with the display (openWakeWord v0.5.1 pre-trained models). */
export const WAKE_WORDS = ["hey_jarvis", "alexa", "hey_mycroft"] as const;
export type WakeWordId = (typeof WAKE_WORDS)[number];

export const WAKE_LABELS: Record<WakeWordId, string> = { hey_jarvis: "Hey Jarvis", alexa: "Alexa", hey_mycroft: "Hey Mycroft" };

export function supportedWakeWords(words: readonly string[]): WakeWordId[] {
  return WAKE_WORDS.filter((w) => words.includes(w));
}

type Ort = Pick<typeof OrtModule, "InferenceSession" | "Tensor">;
type Session = OrtModule.InferenceSession;
type ModelBytes = ArrayBuffer | Uint8Array;

export interface DetectorModels {
  melspectrogram: ModelBytes;
  embedding: ModelBytes;
  words: Partial<Record<WakeWordId, ModelBytes>>;
}

interface WordModel {
  session: Session;
  input: string;
  frames: number;
}

const bytes = (b: ModelBytes) => (b instanceof Uint8Array ? b : new Uint8Array(b));

export class WakeWordDetector {
  private raw = new Float32Array(FRAME + MEL_CONTEXT);
  private rawFilled = 0;
  private mel: Float32Array[] = [];
  private features: Float32Array[] = [];
  private predictions = 0;
  private readonly history: number;

  private constructor(
    private readonly ort: Ort,
    private readonly melspec: Session,
    private readonly embedding: Session,
    private readonly models: Map<WakeWordId, WordModel>,
  ) {
    this.history = Math.max(16, ...[...models.values()].map((m) => m.frames));
  }

  static async create(ort: Ort, files: DetectorModels, options: OrtModule.InferenceSession.SessionOptions = {}): Promise<WakeWordDetector> {
    const open = (b: ModelBytes) => ort.InferenceSession.create(bytes(b), options);
    const [melspec, embedding] = await Promise.all([open(files.melspectrogram), open(files.embedding)]);
    const models = new Map<WakeWordId, WordModel>();
    for (const [id, data] of Object.entries(files.words) as [WakeWordId, ModelBytes][]) {
      if (!data) continue;
      const session = await open(data);
      const input = session.inputNames[0];
      const meta = session.inputMetadata?.[0] as { shape?: readonly (number | string)[] } | undefined;
      const frames = typeof meta?.shape?.[1] === "number" ? meta.shape[1] : 16;
      models.set(id, { session, input, frames });
    }
    if (!models.size) throw new Error("No wake word model loaded");
    const detector = new WakeWordDetector(ort, melspec, embedding, models);
    await detector.reset();
    return detector;
  }

  get words(): WakeWordId[] {
    return [...this.models.keys()];
  }

  /** Clear the audio history (openWakeWord Model.reset), e.g. right after a detection. */
  async reset(): Promise<void> {
    this.raw.fill(0);
    this.rawFilled = 0;
    this.mel = Array.from({ length: MEL_WINDOW }, () => new Float32Array(MEL_BINS).fill(1));
    this.predictions = 0;
    // The reference seeds the feature history with embeddings of 4 s of quiet noise.
    const noise = new Float32Array(SAMPLE_RATE * 4);
    for (let i = 0; i < noise.length; i++) noise[i] = Math.floor(Math.random() * 2000) - 1000;
    const spec = await this.melspectrogram(noise);
    const starts: number[] = [];
    for (let i = 0; i + MEL_WINDOW <= spec.length; i += MEL_STEP) starts.push(i);
    this.features = await this.embed(starts.slice(-this.history).map((s) => spec.slice(s, s + MEL_WINDOW)));
  }

  /** Feed one 80 ms frame (1280 samples of 16-bit PCM); returns a 0..1 score per wake word. */
  async process(frame: Int16Array): Promise<Record<string, number>> {
    if (frame.length !== FRAME) throw new Error(`Expected ${FRAME} samples, got ${frame.length}`);
    this.raw.copyWithin(0, FRAME);
    const tail = this.raw.length - FRAME;
    for (let i = 0; i < FRAME; i++) this.raw[tail + i] = frame[i];
    this.rawFilled = Math.min(this.raw.length, this.rawFilled + FRAME);

    this.mel.push(...(await this.melspectrogram(this.raw.subarray(this.raw.length - this.rawFilled))));
    if (this.mel.length > MEL_WINDOW) this.mel.splice(0, this.mel.length - MEL_WINDOW);
    this.features.push(...(await this.embed([this.mel])));
    if (this.features.length > this.history) this.features.splice(0, this.features.length - this.history);

    const warm = this.predictions >= WARMUP_PREDICTIONS;
    this.predictions++;
    const scores: Record<string, number> = {};
    for (const [id, m] of this.models) {
      const recent = this.features.slice(-m.frames);
      const input = new Float32Array(m.frames * recent[0].length);
      recent.forEach((f, i) => input.set(f, i * f.length));
      const out = await m.session.run({ [m.input]: new this.ort.Tensor("float32", input, [1, m.frames, recent[0].length]) });
      const score = Number((out[m.session.outputNames[0]].data as Float32Array)[0]);
      scores[id] = warm ? score : 0;
    }
    return scores;
  }

  /** Mel frames (x/10 + 2, as openWakeWord does) for raw 16-bit sample values. */
  private async melspectrogram(samples: Float32Array): Promise<Float32Array[]> {
    const input = new this.ort.Tensor("float32", samples.slice(), [1, samples.length]);
    const out = await this.melspec.run({ [this.melspec.inputNames[0]]: input });
    const data = out[this.melspec.outputNames[0]].data as Float32Array;
    const frames: Float32Array[] = [];
    for (let i = 0; i + MEL_BINS <= data.length; i += MEL_BINS) {
      const row = new Float32Array(MEL_BINS);
      for (let j = 0; j < MEL_BINS; j++) row[j] = data[i + j] / 10 + 2;
      frames.push(row);
    }
    return frames;
  }

  /** One speech embedding per 76-frame mel window, batched. */
  private async embed(windows: Float32Array[][]): Promise<Float32Array[]> {
    if (!windows.length) return [];
    const batch = new Float32Array(windows.length * MEL_WINDOW * MEL_BINS);
    windows.forEach((w, b) => w.forEach((row, i) => batch.set(row, (b * MEL_WINDOW + i) * MEL_BINS)));
    const input = new this.ort.Tensor("float32", batch, [windows.length, MEL_WINDOW, MEL_BINS, 1]);
    const out = await this.embedding.run({ [this.embedding.inputNames[0]]: input });
    const data = out[this.embedding.outputNames[0]].data as Float32Array;
    const size = data.length / windows.length;
    return windows.map((_, b) => data.slice(b * size, (b + 1) * size));
  }
}
