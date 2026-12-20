// Mic capture worklet: input at the AudioContext rate -> low-pass + resample to the brain's
// welcome.audio.in_rate -> 20 ms PCM16 LE chunks posted to the main thread as transferable ArrayBuffers.
//
// Messages from the main thread: {type: "config", rate}. Audio is discarded until the first config.
import { Chunker, Resampler, chunkSamples, float32ToPcm16le } from './dsp.js';

class MicProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.rate = 0;
    this.resampler = null;
    this.chunker = null;
    this.port.onmessage = (event) => this.onMessage(event.data);
  }

  onMessage(msg) {
    if (msg.type !== 'config') {
      this.port.postMessage({ type: 'error', message: `mic worklet: unknown message type ${msg.type}` });
      return;
    }
    if (msg.rate === this.rate) return;
    try {
      // Context rate -> brain rate; `sampleRate` is the AudioWorkletGlobalScope's context rate.
      this.resampler = new Resampler(sampleRate, msg.rate);
      this.chunker = new Chunker(chunkSamples(msg.rate, 20));
      this.rate = msg.rate;
    } catch (err) {
      this.resampler = null;
      this.chunker = null;
      this.rate = 0;
      this.port.postMessage({ type: 'error', message: `mic worklet: ${err.message}` });
    }
  }

  process(inputs) {
    const channel = inputs[0]?.[0];
    if (this.resampler === null || channel === undefined) return true;
    for (const chunk of this.chunker.push(this.resampler.process(channel))) {
      const pcm = float32ToPcm16le(chunk);
      this.port.postMessage(pcm, [pcm]);
    }
    return true;
  }
}

registerProcessor('jarvis-mic', MicProcessor);
