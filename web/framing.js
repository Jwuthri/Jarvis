// Binary media frames of the client-brain protocol v1 (see protocol/jarvis.v1.json, "x-binary").
// Every binary WebSocket message is a 16-byte big-endian header ">BBHIQ"
// (kind u8, flags u8, stream u16, seq u32, t_us u64) followed by the payload.

export const PROTOCOL_VERSION = 1;
export const HEADER_SIZE = 16;
export const FLAG_FIRST = 1;
export const FLAG_LAST = 2;
const KNOWN_FLAGS = FLAG_FIRST | FLAG_LAST;

export const U16_MAX = 0xffff;
export const U32_MAX = 0xffffffff;
export const U64_MAX = (1n << 64n) - 1n;

export const Kind = Object.freeze({
  MIC: 1, // client to brain: PCM16 LE mono at welcome.audio.in_rate, stream 0
  SCREEN: 2, // client to brain: screen JPEG piece, stream = frame id
  CAMERA: 3, // client to brain: camera JPEG piece, stream = frame id
  VOICE: 4, // brain to client: PCM16 LE mono at welcome.audio.out_rate, stream = response number & 0xFFFF
  SNAPSHOT: 5, // client to brain: snapshot piece, stream = snapshot id
  PLAYED: 6, // client to brain: PCM16 LE mono at welcome.audio.out_rate the speakers played (the Mac app only)
});
const KINDS = new Set(Object.values(Kind));

export class FramingError extends Error {
  constructor(message) {
    super(message);
    this.name = 'FramingError';
  }
}

function checkInt(name, value, max) {
  if (!Number.isInteger(value)) throw new FramingError(`${name} must be an integer, got ${typeof value}`);
  if (value < 0 || value > max) throw new FramingError(`${name}=${value} is outside 0..${max}`);
}

function toBigIntMicros(tUs) {
  if (typeof tUs === 'bigint') {
    if (tUs < 0n || tUs > U64_MAX) throw new FramingError(`tUs=${tUs} is outside 0..${U64_MAX}`);
    return tUs;
  }
  if (Number.isSafeInteger(tUs) && tUs >= 0) return BigInt(tUs);
  throw new FramingError(`tUs must be a bigint or a non-negative safe integer, got ${tUs}`);
}

function asBytes(payload) {
  if (payload instanceof Uint8Array) return payload;
  if (payload instanceof ArrayBuffer) return new Uint8Array(payload);
  if (ArrayBuffer.isView(payload)) return new Uint8Array(payload.buffer, payload.byteOffset, payload.byteLength);
  throw new FramingError('payload must be an ArrayBuffer or an ArrayBuffer view');
}

/**
 * Build one binary frame.
 * @returns {Uint8Array} header + payload, backed by its own ArrayBuffer of exactly that size.
 * @throws {FramingError} on an unknown kind, an undefined flag bit or an out-of-range field.
 */
export function encodeFrame(kind, payload, { stream = 0, seq, tUs, flags = 0 }) {
  if (!KINDS.has(kind)) throw new FramingError(`unknown frame kind ${kind}`);
  checkInt('flags', flags, 0xff);
  if (flags & ~KNOWN_FLAGS) throw new FramingError(`flags=0x${flags.toString(16)} sets bits other than FIRST and LAST`);
  checkInt('stream', stream, U16_MAX);
  checkInt('seq', seq, U32_MAX);
  const t = toBigIntMicros(tUs);
  const body = asBytes(payload);
  const out = new Uint8Array(HEADER_SIZE + body.byteLength);
  const view = new DataView(out.buffer);
  view.setUint8(0, kind);
  view.setUint8(1, flags);
  view.setUint16(2, stream, false);
  view.setUint32(4, seq, false);
  view.setBigUint64(8, t, false);
  out.set(body, HEADER_SIZE);
  return out;
}

/**
 * Parse one binary frame. Flag bits other than FIRST and LAST are kept as received
 * (forward compatibility). The payload is a view into the input, not a copy.
 * @returns {{kind: number, flags: number, stream: number, seq: number, tUs: bigint, payload: Uint8Array}}
 * @throws {FramingError} on data shorter than the header or an unknown kind.
 */
export function decodeFrame(data) {
  const bytes = asBytes(data);
  if (bytes.byteLength < HEADER_SIZE) {
    throw new FramingError(`frame of ${bytes.byteLength} bytes is shorter than the ${HEADER_SIZE}-byte header`);
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, HEADER_SIZE);
  const kind = view.getUint8(0);
  if (!KINDS.has(kind)) throw new FramingError(`unknown frame kind ${kind}`);
  return {
    kind,
    flags: view.getUint8(1),
    stream: view.getUint16(2, false),
    seq: view.getUint32(4, false),
    tUs: view.getBigUint64(8, false),
    payload: bytes.subarray(HEADER_SIZE),
  };
}

/** Per-kind sequence numbers for one sender: 0, 1, 2, ... wrapping from 2**32 - 1 back to 0. */
export class SeqCounter {
  constructor() {
    this._next = new Map();
  }

  next(kind) {
    if (!KINDS.has(kind)) throw new FramingError(`unknown frame kind ${kind}`);
    const seq = this._next.get(kind) ?? 0;
    this._next.set(kind, seq === U32_MAX ? 0 : seq + 1);
    return seq;
  }
}

/** The u16 form of a response number: the kind-4 stream and the JSON "response" value. */
export function responseStream(response) {
  return response & U16_MAX;
}

/** True if u16 response number a is newer than b under modular (serial number) order. Equal is not newer. */
export function responseNewer(a, b) {
  const d = (a - b) & U16_MAX;
  return d > 0 && d < 0x8000;
}

/** Monotonic clock of this page in whole microseconds, as a bigint for frame headers. */
export function monotonicMicros() {
  return BigInt(Math.round(performance.now() * 1000));
}
