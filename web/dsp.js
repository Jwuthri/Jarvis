// Pure audio helpers shared by the audio worklets and the node tests. No DOM or Web Audio API here.

export const MIN_RATE = 8000;
export const MAX_RATE = 192000;

// Resampler kernel: a Kaiser-windowed sinc, tabulated once per zero crossing and linearly interpolated.
// 16 zero crossings per side with beta 8 give about 80 dB of stopband attenuation. The cutoff sits at
// 0.42 of the lower rate, so the transition band (about +-0.07 of the lower rate) ends before its Nyquist.
const ZERO_CROSSINGS = 16;
const TABLE_STEPS = 512;
const KAISER_BETA = 8;
const CUTOFF_FRACTION = 0.42;
const TABLE_END = ZERO_CROSSINGS * TABLE_STEPS;

function besselI0(x) {
  const q = (x * x) / 4;
  let sum = 1;
  let term = 1;
  for (let k = 1; k < 64; k++) {
    term *= q / (k * k);
    sum += term;
    if (term < sum * 1e-15) break;
  }
  return sum;
}

let kernelTable = null;

function getKernelTable() {
  if (kernelTable !== null) return kernelTable;
  // Two extra zero entries let the interpolation read table[i + 1] at the last index.
  const table = new Float64Array(TABLE_END + 2);
  const norm = besselI0(KAISER_BETA);
  for (let i = 0; i < TABLE_END; i++) {
    const u = i / TABLE_STEPS;
    const x = u / ZERO_CROSSINGS;
    const window = besselI0(KAISER_BETA * Math.sqrt(1 - x * x)) / norm;
    const sinc = i === 0 ? 1 : Math.sin(Math.PI * u) / (Math.PI * u);
    table[i] = sinc * window;
  }
  kernelTable = table;
  return table;
}

function checkRate(name, rate) {
  if (!Number.isInteger(rate) || rate < MIN_RATE || rate > MAX_RATE) {
    throw new RangeError(`${name}=${rate} must be an integer between ${MIN_RATE} and ${MAX_RATE} Hz`);
  }
}

/**
 * Streaming band-limited resampler for any pair of integer rates between 8 kHz and 192 kHz.
 * The low-pass filter runs at 0.42 of the lower rate, so downsampling does not alias. State is kept
 * across process() calls; output sample n is centred on input time n * inRate / outRate, tracked
 * with integer arithmetic so long streams do not drift. drain() flushes the tail at the end of a stream.
 */
export class Resampler {
  constructor(inRate, outRate) {
    checkRate('inRate', inRate);
    checkRate('outRate', outRate);
    this.inRate = inRate;
    this.outRate = outRate;
    const cutoff = (CUTOFF_FRACTION * Math.min(inRate, outRate)) / inRate; // cycles per input sample
    this._tablePerSample = 2 * cutoff * TABLE_STEPS;
    this._reach = Math.ceil(ZERO_CROSSINGS / (2 * cutoff));
    // The history starts with reach + 1 zeros so the first output can be centred on input sample 0.
    const pad = this._reach + 1;
    this._hist = new Float32Array(Math.max(2048, 4 * pad));
    this._histLen = pad;
    this._pos = pad * outRate; // centre of the next output in history samples, times outRate
    this._out = new Float32Array(1024);
    this._drained = false;
  }

  /**
   * Resample the next block of input.
   * @param {Float32Array} input
   * @returns {Float32Array} a view of an internal buffer, valid until the next call.
   */
  process(input) {
    if (this._drained) throw new Error('Resampler.process() after drain()');
    this._append(input, input.length);
    return this._run(Infinity);
  }

  /** Emit the remaining output for all input given so far, padding with silence. The stream then ends. */
  drain() {
    if (this._drained) throw new Error('Resampler.drain() called twice');
    const end = this._histLen;
    this._append(null, this._reach + 1);
    const out = this._run(end);
    this._drained = true;
    return out;
  }

  _append(samples, count) {
    const needed = this._histLen + count;
    if (needed > this._hist.length) {
      const grown = new Float32Array(Math.max(needed, 2 * this._hist.length));
      grown.set(this._hist.subarray(0, this._histLen));
      this._hist = grown;
    }
    if (samples === null) this._hist.fill(0, this._histLen, needed);
    else this._hist.set(samples, this._histLen);
    this._histLen = needed;
  }

  _run(limit) {
    const { inRate, outRate } = this;
    const hist = this._hist;
    const len = this._histLen;
    const reach = this._reach;
    const scale = this._tablePerSample;
    const table = getKernelTable();
    const maxCount = Math.max(0, Math.floor((len * outRate - this._pos) / inRate) + 2);
    if (maxCount > this._out.length) this._out = new Float32Array(Math.max(maxCount, 2 * this._out.length));
    const out = this._out;
    let count = 0;
    for (;;) {
      const centre = this._pos / outRate;
      const base = Math.floor(centre);
      if (base + reach >= len || centre >= limit) break;
      let acc = 0;
      let weights = 0;
      for (let k = base - reach + 1; k <= base + reach; k++) {
        const u = Math.abs(centre - k) * scale;
        if (u >= TABLE_END) continue;
        const i = Math.floor(u);
        const w = table[i] + (u - i) * (table[i + 1] - table[i]);
        acc += hist[k] * w;
        weights += w;
      }
      // Dividing by the sum of the weights gives exactly unity gain at DC for every fractional phase.
      out[count++] = acc / weights;
      this._pos += inRate;
    }
    const drop = Math.floor(this._pos / outRate) - reach;
    if (drop > 0) {
      hist.copyWithin(0, drop, len);
      this._histLen = len - drop;
      this._pos -= drop * outRate;
    }
    return out.subarray(0, count);
  }
}

/** Float samples to PCM16 little-endian bytes. Scales by 32768 (the inverse of pcm16leToFloat32) and clips. */
export function float32ToPcm16le(samples) {
  const buffer = new ArrayBuffer(samples.length * 2);
  const view = new DataView(buffer);
  for (let i = 0; i < samples.length; i++) {
    view.setInt16(i * 2, Math.max(-32768, Math.min(32767, Math.round(samples[i] * 32768))), true);
  }
  return buffer;
}

/** PCM16 little-endian bytes (ArrayBuffer or Uint8Array) to float samples in [-1, 1). */
export function pcm16leToFloat32(bytes) {
  const data = bytes instanceof ArrayBuffer ? new Uint8Array(bytes) : bytes;
  if (data.byteLength % 2 !== 0) throw new RangeError(`PCM16 data has an odd length of ${data.byteLength} bytes`);
  const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
  const out = new Float32Array(data.byteLength / 2);
  for (let i = 0; i < out.length; i++) out[i] = view.getInt16(i * 2, true) / 32768;
  return out;
}

/** Number of samples in a chunk of `ms` milliseconds; the rate must give a whole number. */
export function chunkSamples(rate, ms = 20) {
  const n = (rate * ms) / 1000;
  if (!Number.isInteger(n) || n <= 0) throw new RangeError(`${ms} ms at ${rate} Hz is not a whole number of samples`);
  return n;
}

/** Cuts a stream of samples into fixed-size chunks. */
export class Chunker {
  constructor(size) {
    if (!Number.isInteger(size) || size <= 0) throw new RangeError(`chunk size ${size} must be a positive integer`);
    this.size = size;
    this._buf = new Float32Array(size);
    this._fill = 0;
  }

  /** @returns {Float32Array[]} the chunks completed by these samples (each a new array). */
  push(samples) {
    const chunks = [];
    let offset = 0;
    while (offset < samples.length) {
      const take = Math.min(this.size - this._fill, samples.length - offset);
      this._buf.set(samples.subarray(offset, offset + take), this._fill);
      this._fill += take;
      offset += take;
      if (this._fill === this.size) {
        chunks.push(this._buf.slice());
        this._fill = 0;
      }
    }
    return chunks;
  }
}

/**
 * Growable ring of float samples with total read and write counters. It never drops samples on write:
 * when full it grows. readCount is the number of samples played (read out) so far.
 */
export class RingBuffer {
  constructor(capacity) {
    if (!Number.isInteger(capacity) || capacity <= 0) throw new RangeError(`capacity ${capacity} must be a positive integer`);
    this._data = new Float32Array(capacity);
    this.readCount = 0;
    this.writeCount = 0;
  }

  get capacity() {
    return this._data.length;
  }

  get available() {
    return this.writeCount - this.readCount;
  }

  write(samples) {
    const n = samples.length;
    if (this.available + n > this._data.length) this._grow(Math.max(this.available + n, 2 * this._data.length));
    const cap = this._data.length;
    const start = this.writeCount % cap;
    const first = Math.min(n, cap - start);
    this._data.set(samples.subarray(0, first), start);
    if (first < n) this._data.set(samples.subarray(first), 0);
    this.writeCount += n;
  }

  /** Copy up to `count` samples into out[offset...]. Returns the number copied. */
  read(out, offset, count) {
    const n = Math.min(count, this.available);
    const cap = this._data.length;
    const start = this.readCount % cap;
    const first = Math.min(n, cap - start);
    out.set(this._data.subarray(start, start + first), offset);
    if (first < n) out.set(this._data.subarray(0, n - first), offset + first);
    this.readCount += n;
    return n;
  }

  /** Skip up to `count` unread samples. Returns the number skipped. */
  discard(count) {
    const n = Math.max(0, Math.min(count, this.available));
    this.readCount += n;
    return n;
  }

  /** Drop every unread sample. Returns the number dropped. */
  flush() {
    return this.discard(this.available);
  }

  _grow(capacity) {
    const old = this._data;
    const data = new Float32Array(capacity);
    for (let i = this.readCount; i < this.writeCount; i++) data[i % capacity] = old[i % old.length];
    this._data = data;
  }
}

function checkResponse(response) {
  if (!Number.isInteger(response) || response < 0 || response > 0xffff) {
    throw new RangeError(`response ${response} must be an integer in 0..65535`);
  }
}

function newerResponse(a, b) {
  const d = (a - b) & 0xffff;
  return d > 0 && d < 0x8000;
}

const RECORDS_KEPT = 32;

/**
 * Voice playout with per-response accounting, run inside the player worklet.
 *
 * Each response is a segment of the ring. Audio arrives at inRate (welcome.audio.out_rate), is resampled
 * to outRate (the AudioContext rate) on write, and is read out one render quantum at a time. A response
 * starts playing once it has `prebufferMs` buffered or has ended. When the reader passes the last sample
 * of an ended response, render() emits {type: "done"}. Running dry inside a response that has not ended
 * counts one underrun per dry spell. Response numbers are the u16 wire values.
 */
export class ResponsePlayer {
  constructor({ inRate, outRate, prebufferMs = 80 }) {
    checkRate('inRate', inRate);
    checkRate('outRate', outRate);
    this.inRate = inRate;
    this.outRate = outRate;
    this.prebufferSamples = Math.round((prebufferMs * outRate) / 1000);
    this.underruns = 0;
    this._ring = new RingBuffer(outRate * 4);
    this._segments = [];
    this._records = new Map();
  }

  get bufferedMs() {
    return this._ms(this._ring.available);
  }

  get playedSamples() {
    return this._ring.readCount;
  }

  /**
   * The response being played now and how much of it was read out, or null when nothing is playing.
   * Used as the last known position when the player is lost (an AudioContext rebuilt after the tab
   * was hidden) and so cannot answer a flush.
   * @returns {{response: number, playedMs: number, underruns: number} | null}
   */
  position() {
    const seg = this._segments[0];
    if (seg === undefined || !seg.started) return null;
    const played = Math.min(Math.max(this._ring.readCount - seg.start, 0), seg.written);
    return { response: seg.response, playedMs: this._ms(played), underruns: seg.underruns };
  }

  begin(response) {
    checkResponse(response);
    if (this._records.has(response)) throw new Error(`audio.begin for response ${response}, which already finished`);
    const last = this._segments.at(-1);
    if (last !== undefined) {
      if (!last.ended) throw new Error(`audio.begin for response ${response} before response ${last.response} ended`);
      if (!newerResponse(response, last.response)) {
        throw new Error(`audio.begin for response ${response} is not newer than response ${last.response}`);
      }
    }
    this._segments.push({
      response,
      start: this._ring.writeCount,
      written: 0,
      received: 0,
      ended: false,
      started: false,
      underruns: 0,
      dry: false,
      resampler: new Resampler(this.inRate, this.outRate),
    });
  }

  /** Append voice samples (at inRate) to the response that is currently streaming. */
  write(response, samples) {
    const seg = this._open(response, 'audio');
    seg.received += samples.length;
    const out = seg.resampler.process(samples);
    this._ring.write(out);
    seg.written += out.length;
  }

  /**
   * Mark the end of a response. Returns how many input samples arrived, so the caller can compare
   * them with audio.end.total_samples.
   */
  end(response) {
    const seg = this._open(response, 'audio.end');
    const tail = seg.resampler.drain();
    this._ring.write(tail);
    seg.written += tail.length;
    seg.ended = true;
    seg.resampler = null;
    return { received: seg.received };
  }

  /**
   * Drop all queued audio of this response and of every older one. Flushing a response twice, or one
   * that already finished, returns the stored result. A response never seen counts as 0 ms played.
   * latencyMs is the output pipeline delay after the ring (AudioContext baseLatency + outputLatency):
   * audio read out within that time had not been heard yet, so it is not counted as played for the
   * segments this call cuts.
   * @returns {{response: number, playedMs: number, underruns: number}}
   */
  flush(response, latencyMs = 0) {
    checkResponse(response);
    if (!Number.isFinite(latencyMs) || latencyMs < 0) throw new RangeError(`latencyMs ${latencyMs} must be a non-negative number`);
    const unheard = Math.round((latencyMs * this.outRate) / 1000);
    while (this._segments.length > 0 && !newerResponse(this._segments[0].response, response)) {
      const seg = this._segments.shift();
      const ring = this._ring;
      const read = Math.min(Math.max(ring.readCount - seg.start, 0), seg.written);
      ring.discard(seg.start + seg.written - ring.readCount);
      const played = Math.max(0, read - unheard);
      this._remember(seg.response, { state: 'flushed', playedMs: this._ms(played), underruns: seg.underruns });
    }
    let record = this._records.get(response);
    if (record === undefined) {
      record = { state: 'flushed', playedMs: 0, underruns: 0 };
      this._remember(response, record);
    }
    return { response, playedMs: record.playedMs, underruns: record.underruns };
  }

  /**
   * Fill one render quantum. Calls emit({type: "done", response, playedMs, underruns}) for every
   * response whose last sample was read in this quantum.
   */
  render(out, emit) {
    const n = out.length;
    const ring = this._ring;
    let i = 0;
    while (i < n && this._segments.length > 0) {
      const seg = this._segments[0];
      let avail = seg.start + seg.written - ring.readCount;
      if (!seg.started) {
        if (avail < this.prebufferSamples && !seg.ended) break;
        seg.started = true;
      }
      if (avail > 0) {
        const k = ring.read(out, i, Math.min(avail, n - i));
        i += k;
        avail -= k;
        seg.dry = false;
      }
      if (avail > 0) continue;
      if (seg.ended) {
        this._segments.shift();
        const record = { state: 'done', playedMs: this._ms(seg.written), underruns: seg.underruns };
        this._remember(seg.response, record);
        emit({ type: 'done', response: seg.response, playedMs: record.playedMs, underruns: record.underruns });
        continue;
      }
      if (i < n && !seg.dry) {
        seg.dry = true;
        seg.underruns += 1;
        this.underruns += 1;
      }
      break;
    }
    out.fill(0, i);
  }

  _open(response, what) {
    checkResponse(response);
    const seg = this._segments.at(-1);
    if (seg === undefined || seg.response !== response || seg.ended) {
      throw new Error(`${what} for response ${response}, which is not the streaming response`);
    }
    return seg;
  }

  _ms(samples) {
    return Math.floor((samples * 1000) / this.outRate);
  }

  _remember(response, record) {
    this._records.delete(response);
    this._records.set(response, record);
    if (this._records.size > RECORDS_KEPT) this._records.delete(this._records.keys().next().value);
  }
}
