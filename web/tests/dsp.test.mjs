import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  Chunker,
  Resampler,
  RingBuffer,
  chunkSamples,
  float32ToPcm16le,
  pcm16leToFloat32,
} from '../dsp.js';

function sine(rate, freq, seconds, amplitude = 0.5) {
  const out = new Float32Array(Math.round(rate * seconds));
  for (let i = 0; i < out.length; i++) out[i] = amplitude * Math.sin((2 * Math.PI * freq * i) / rate);
  return out;
}

function rms(samples) {
  let sum = 0;
  for (const s of samples) sum += s * s;
  return Math.sqrt(sum / samples.length);
}

const db = (ratio) => 20 * Math.log10(ratio);

/** Resample in blocks of the given sizes (cycled), then drain; returns the whole output. */
function resampleAll(inRate, outRate, input, blockSizes = [128]) {
  const resampler = new Resampler(inRate, outRate);
  const parts = [];
  let offset = 0;
  let b = 0;
  while (offset < input.length) {
    const size = blockSizes[b++ % blockSizes.length];
    parts.push(Float32Array.from(resampler.process(input.subarray(offset, offset + size))));
    offset += size;
  }
  parts.push(Float32Array.from(resampler.drain()));
  const out = new Float32Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) {
    out.set(p, at);
    at += p.length;
  }
  return out;
}

/** Frequency from the first and last rising zero crossings, with linear interpolation. */
function estimateFrequency(samples, rate) {
  const crossings = [];
  for (let i = 1; i < samples.length; i++) {
    if (samples[i - 1] < 0 && samples[i] >= 0) crossings.push(i - 1 + -samples[i - 1] / (samples[i] - samples[i - 1]));
  }
  return ((crossings.length - 1) * rate) / (crossings.at(-1) - crossings[0]);
}

/** The middle of a signal, skipping 50 ms at each end where the filter's edges are. */
const steady = (samples, rate) => samples.subarray(Math.round(rate * 0.05), samples.length - Math.round(rate * 0.05));

for (const [inRate, outRate] of [
  [48000, 24000],
  [44100, 24000],
  [24000, 48000],
  [44100, 16000],
  [22050, 24000],
  [8000, 192000],
  [192000, 8000],
]) {
  test(`1 kHz sine keeps frequency and level ${inRate} -> ${outRate}`, () => {
    const input = sine(inRate, 1000, 0.5);
    const out = resampleAll(inRate, outRate, input, [128, 37, 500, 1]);
    assert.equal(out.length, Math.ceil((input.length * outRate) / inRate));
    const middle = steady(out, outRate);
    const level = db(rms(middle) / (0.5 / Math.SQRT2));
    assert.ok(Math.abs(level) < 1, `level changed by ${level.toFixed(3)} dB`);
    const freq = estimateFrequency(middle, outRate);
    assert.ok(Math.abs(freq - 1000) < 1, `frequency is ${freq.toFixed(3)} Hz`);
  });
}

test('an 11 kHz tone is attenuated by at least 30 dB going 48k -> 16k', () => {
  const input = sine(48000, 11000, 0.5);
  const out = steady(resampleAll(48000, 16000, input), 16000);
  const attenuation = db(rms(out) / rms(input));
  assert.ok(attenuation <= -30, `attenuation is only ${attenuation.toFixed(1)} dB`);
});

test('speech band stays flat going 48k -> 16k', () => {
  for (const freq of [200, 3000, 5000]) {
    const out = steady(resampleAll(48000, 16000, sine(48000, freq, 0.5)), 16000);
    const level = db(rms(out) / (0.5 / Math.SQRT2));
    assert.ok(Math.abs(level) < 1, `${freq} Hz changed by ${level.toFixed(3)} dB`);
  }
});

test('streaming output does not depend on block sizes', () => {
  const input = sine(44100, 440, 0.3);
  const whole = resampleAll(44100, 24000, input, [input.length]);
  const pieces = resampleAll(44100, 24000, input, [1, 7, 128, 3, 1000]);
  assert.deepEqual(pieces, whole);
});

test('output count is exact over a long stream (no drift)', () => {
  const resampler = new Resampler(44100, 48000);
  const block = new Float32Array(441);
  let count = 0;
  for (let i = 0; i < 1000; i++) count += resampler.process(block).length;
  count += resampler.drain().length;
  assert.equal(count, 480000);
});

test('resampler rejects rates outside 8..192 kHz and use after drain', () => {
  assert.throws(() => new Resampler(7999, 16000), RangeError);
  assert.throws(() => new Resampler(16000, 192001), RangeError);
  assert.throws(() => new Resampler(16000.5, 16000), RangeError);
  const resampler = new Resampler(16000, 16000);
  resampler.drain();
  assert.throws(() => resampler.process(new Float32Array(1)));
  assert.throws(() => resampler.drain());
});

test('float32 to PCM16 LE clips and rounds', () => {
  const bytes = new Uint8Array(float32ToPcm16le(Float32Array.from([0, 1, -1, 1.5, -2, 0.5, -0.5])));
  const view = new DataView(bytes.buffer);
  const values = Array.from({ length: 7 }, (_, i) => view.getInt16(i * 2, true));
  assert.deepEqual(values, [0, 32767, -32768, 32767, -32768, 16384, -16384]);
  assert.deepEqual(Array.from(bytes.subarray(2, 4)), [0xff, 0x7f]);
});

test('PCM16 LE to float32 reads little-endian, accepts views, rejects odd lengths', () => {
  const bytes = Uint8Array.from([0x99, 0x00, 0x80, 0xff, 0x7f, 0x00, 0x40]);
  assert.deepEqual(Array.from(pcm16leToFloat32(bytes.subarray(1))), [-1, 32767 / 32768, 0.5]);
  assert.deepEqual(Array.from(pcm16leToFloat32(Uint8Array.from([0x00, 0x80]).buffer)), [-1]);
  assert.throws(() => pcm16leToFloat32(new Uint8Array(3)), RangeError);
});

test('PCM16 round trip is within half a quantisation step', () => {
  const input = sine(24000, 1000, 0.01, 0.9);
  const back = pcm16leToFloat32(float32ToPcm16le(input));
  for (let i = 0; i < input.length; i++) assert.ok(Math.abs(back[i] - input[i]) <= 0.5 / 32768);
});

test('chunk sizes are 20 ms', () => {
  assert.equal(chunkSamples(24000), 480);
  assert.equal(chunkSamples(16000), 320);
  assert.equal(chunkSamples(44100), 882);
  assert.throws(() => chunkSamples(11025), RangeError);
});

test('chunker emits fixed-size chunks in order and keeps the remainder', () => {
  const chunker = new Chunker(480);
  const ramp = Float32Array.from({ length: 1300 }, (_, i) => i);
  const chunks = [];
  for (let offset = 0; offset < ramp.length; offset += 128) chunks.push(...chunker.push(ramp.subarray(offset, offset + 128)));
  assert.equal(chunks.length, 2);
  assert.ok(chunks.every((c) => c.length === 480));
  assert.deepEqual(Array.from(chunks[1].subarray(0, 3)), [480, 481, 482]);
  const rest = chunker.push(new Float32Array(480 - (1300 - 960)));
  assert.equal(rest.length, 1);
  assert.equal(rest[0][0], 960);
  assert.notEqual(chunks[0].buffer, chunks[1].buffer);
  assert.throws(() => new Chunker(0), RangeError);
});

test('ring buffer wraps, grows without dropping, and counts reads and writes', () => {
  const ring = new RingBuffer(4);
  ring.write(Float32Array.from([1, 2, 3]));
  const out = new Float32Array(2);
  assert.equal(ring.read(out, 0, 2), 2);
  assert.deepEqual(Array.from(out), [1, 2]);
  ring.write(Float32Array.from([4, 5, 6])); // wraps
  assert.equal(ring.available, 4);
  ring.write(Float32Array.from([7, 8, 9])); // grows
  assert.ok(ring.capacity >= 7);
  const all = new Float32Array(10);
  assert.equal(ring.read(all, 1, 10), 7);
  assert.deepEqual(Array.from(all.subarray(1, 8)), [3, 4, 5, 6, 7, 8, 9]);
  assert.equal(ring.readCount, 9);
  assert.equal(ring.writeCount, 9);
  assert.equal(ring.read(all, 0, 5), 0);
});

test('ring buffer discard and flush', () => {
  const ring = new RingBuffer(8);
  ring.write(Float32Array.from([1, 2, 3, 4, 5]));
  assert.equal(ring.discard(2), 2);
  assert.equal(ring.discard(-3), 0);
  const out = new Float32Array(1);
  ring.read(out, 0, 1);
  assert.equal(out[0], 3);
  assert.equal(ring.flush(), 2);
  assert.equal(ring.available, 0);
  assert.equal(ring.readCount, 5);
  assert.equal(ring.discard(10), 0);
});

test('mic worklet posts 20 ms PCM16 chunks at the configured rate', async () => {
  const posted = [];
  let Processor = null;
  globalThis.sampleRate = 48000;
  globalThis.AudioWorkletProcessor = class {
    constructor() {
      this.port = { postMessage: (data, transfer) => posted.push({ data, transfer }), onmessage: null };
    }
  };
  globalThis.registerProcessor = (name, cls) => {
    assert.equal(name, 'jarvis-mic');
    Processor = cls;
  };
  await import('../mic-worklet.js');
  const mic = new Processor();
  const input = sine(48000, 1000, 0.2);
  const feed = (from, to) => {
    for (let offset = from; offset < to; offset += 128) assert.equal(mic.process([[input.subarray(offset, offset + 128)]]), true);
  };
  feed(0, 1280);
  assert.equal(posted.length, 0, 'audio before config is discarded');
  mic.port.onmessage({ data: { type: 'config', rate: 24000 } });
  feed(1280, input.length);
  assert.equal(mic.process([[]]), true, 'a disconnected input is skipped');
  const chunks = posted.filter((p) => p.data instanceof ArrayBuffer);
  // 8320 samples at 48 kHz give 4160 at 24 kHz, minus about 20 samples of filter delay: 8 full chunks of 480.
  assert.equal(chunks.length, 8);
  for (const { data, transfer } of chunks) {
    assert.equal(data.byteLength, 960);
    assert.deepEqual(transfer, [data]);
  }
  mic.port.onmessage({ data: { type: 'config', rate: 11025 } });
  assert.match(posted.at(-1).data.message, /not a whole number/);
});
