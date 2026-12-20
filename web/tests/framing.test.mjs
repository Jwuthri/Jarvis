import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import {
  FLAG_FIRST,
  FLAG_LAST,
  FramingError,
  HEADER_SIZE,
  Kind,
  SeqCounter,
  U32_MAX,
  U64_MAX,
  decodeFrame,
  encodeFrame,
  responseNewer,
  responseStream,
} from '../framing.js';

const readJson = (relative) => JSON.parse(readFileSync(new URL(relative, import.meta.url), 'utf8'));
const fixtures = readJson('../../tests/fixtures/wire_frames.json').frames;
const xBinary = readJson('../../protocol/jarvis.v1.json')['x-binary'];

const fromHex = (hex) => Uint8Array.from(hex.match(/../g) ?? [], (byte) => parseInt(byte, 16));
const toHex = (bytes) => Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');

test('fixtures cover every kind', () => {
  assert.deepEqual(new Set(fixtures.map((f) => f.kind)), new Set(Object.values(Kind)));
});

for (const vector of [...fixtures, ...xBinary.examples]) {
  test(`encode matches vector ${vector.name}`, () => {
    const frame = encodeFrame(vector.kind, fromHex(vector.payload_hex), {
      stream: vector.stream,
      seq: vector.seq,
      tUs: BigInt(vector.t_us),
      flags: vector.flags,
    });
    assert.equal(toHex(frame), vector.frame_hex);
    assert.equal(frame.byteLength, frame.buffer.byteLength);
  });

  test(`decode matches vector ${vector.name}`, () => {
    const frame = decodeFrame(fromHex(vector.frame_hex).buffer);
    assert.equal(frame.kind, vector.kind);
    assert.equal(frame.flags, vector.flags);
    assert.equal(frame.stream, vector.stream);
    assert.equal(frame.seq, vector.seq);
    assert.equal(frame.tUs, BigInt(vector.t_us));
    assert.equal(toHex(frame.payload), vector.payload_hex);
  });
}

test('header layout is 16 bytes big-endian', () => {
  assert.equal(HEADER_SIZE, 16);
  assert.equal(xBinary.header.size, HEADER_SIZE);
  const frame = encodeFrame(Kind.VOICE, new Uint8Array([0xaa]), { stream: 0x0102, seq: 0x03040506, tUs: 0x0708090a0b0c0d0en });
  assert.equal(toHex(frame), '04000102030405060708090a0b0c0d0eaa');
});

test('constants match the protocol file', () => {
  assert.deepEqual(xBinary.flags, { FIRST: FLAG_FIRST, LAST: FLAG_LAST });
  for (const [kind, spec] of Object.entries(xBinary.kinds)) {
    assert.equal(Kind[spec.name.toUpperCase()], Number(kind));
  }
});

test('decode accepts a Uint8Array view at an offset and returns a payload view', () => {
  const frame = encodeFrame(Kind.MIC, new Uint8Array([1, 2, 3, 4]), { seq: 9, tUs: 10 });
  const padded = new Uint8Array(frame.byteLength + 3);
  padded.set(frame, 3);
  const decoded = decodeFrame(padded.subarray(3));
  assert.equal(decoded.seq, 9);
  assert.equal(decoded.tUs, 10n);
  assert.deepEqual(Array.from(decoded.payload), [1, 2, 3, 4]);
});

test('decode keeps reserved flag bits', () => {
  const data = fromHex('02ff002a00000000000000000003d090ff');
  assert.equal(decodeFrame(data).flags, 0xff);
});

test('maximum field values round-trip', () => {
  const frame = decodeFrame(encodeFrame(Kind.VOICE, new Uint8Array(0), { stream: 0xffff, seq: U32_MAX, tUs: U64_MAX, flags: 3 }));
  assert.deepEqual([frame.stream, frame.seq, frame.tUs, frame.flags], [0xffff, U32_MAX, U64_MAX, 3]);
});

test('encode rejects bad fields', () => {
  const ok = { stream: 0, seq: 0, tUs: 0n };
  const bad = [
    [0, ok],
    [6, ok],
    [Kind.MIC, { ...ok, stream: 0x10000 }],
    [Kind.MIC, { ...ok, seq: U32_MAX + 1 }],
    [Kind.MIC, { ...ok, seq: -1 }],
    [Kind.MIC, { ...ok, seq: 1.5 }],
    [Kind.MIC, { ...ok, seq: undefined }],
    [Kind.MIC, { ...ok, tUs: U64_MAX + 1n }],
    [Kind.MIC, { ...ok, tUs: -1n }],
    [Kind.MIC, { ...ok, tUs: 2 ** 53 }],
    [Kind.MIC, { ...ok, tUs: undefined }],
    [Kind.SCREEN, { ...ok, flags: 4 }],
    [Kind.SCREEN, { ...ok, flags: 256 }],
  ];
  for (const [kind, fields] of bad) {
    assert.throws(() => encodeFrame(kind, new Uint8Array(0), fields), FramingError, JSON.stringify({ kind, ...fields }, (k, v) => (typeof v === 'bigint' ? String(v) : v)));
  }
  assert.throws(() => encodeFrame(Kind.MIC, 'text', ok), FramingError);
});

test('decode rejects short data and unknown kinds', () => {
  assert.throws(() => decodeFrame(new Uint8Array(15)), FramingError);
  assert.throws(() => decodeFrame(fromHex('0700000000000000000000000000000000')), FramingError);
  assert.throws(() => decodeFrame(fromHex('0000000000000000000000000000000000')), FramingError);
});

test('sequence counters are per kind', () => {
  const seq = new SeqCounter();
  assert.deepEqual([seq.next(Kind.MIC), seq.next(Kind.MIC), seq.next(Kind.SCREEN), seq.next(Kind.MIC)], [0, 1, 0, 2]);
  assert.throws(() => seq.next(9), FramingError);
});

test('sequence counter wraps from 2**32 - 1 to 0', () => {
  const seq = new SeqCounter();
  seq._next.set(Kind.MIC, U32_MAX - 1);
  assert.deepEqual([seq.next(Kind.MIC), seq.next(Kind.MIC), seq.next(Kind.MIC)], [U32_MAX - 1, U32_MAX, 0]);
  assert.equal(seq.next(Kind.SCREEN), 0);
});

test('response numbers use modular u16 order', () => {
  assert.equal(responseStream(7), 7);
  assert.equal(responseStream(0x10007), 7);
  assert.equal(responseNewer(2, 1), true);
  assert.equal(responseNewer(1, 2), false);
  assert.equal(responseNewer(5, 5), false);
  assert.equal(responseNewer(0, 0xffff), true);
  assert.equal(responseNewer(0xffff, 0), false);
  assert.equal(responseNewer(0x7fff, 0), true);
  assert.equal(responseNewer(0x8000, 0), false);
  assert.equal(responseNewer(3, 0xfff0), true);
});
