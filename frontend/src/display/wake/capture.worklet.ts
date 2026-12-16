/**
 * AudioWorklet: microphone at the context rate -> 16 kHz 16-bit frames of 80 ms,
 * posted to the main thread. Runs on the audio thread, so nothing here allocates per sample.
 */
import { Downsampler } from "./pcm";

declare const sampleRate: number;
declare function registerProcessor(name: string, ctor: new () => AudioWorkletProcessorLike): void;
declare class AudioWorkletProcessorLike {
  readonly port: MessagePort;
  process(inputs: Float32Array[][]): boolean;
}
declare const AudioWorkletProcessor: typeof AudioWorkletProcessorLike;

const FRAME = 1280;

class CaptureProcessor extends AudioWorkletProcessor {
  private down = new Downsampler(sampleRate);
  private frame = new Int16Array(FRAME);
  private filled = 0;
  private readonly emit = (s: number) => {
    this.frame[this.filled++] = Math.max(-32768, Math.min(32767, Math.round(s * 32767)));
    if (this.filled === FRAME) {
      this.port.postMessage(this.frame, [this.frame.buffer]);
      this.frame = new Int16Array(FRAME);
      this.filled = 0;
    }
  };

  process(inputs: Float32Array[][]): boolean {
    const channel = inputs[0]?.[0];
    if (channel) this.down.push(channel, this.emit);
    return true;
  }
}

registerProcessor("lumi-capture", CaptureProcessor);
