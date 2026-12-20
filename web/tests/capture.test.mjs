import assert from 'node:assert/strict';
import { test } from 'node:test';

import { readFileSync } from 'node:fs';

import {
  CHANGE_THRESHOLD,
  DISPLAY_MEDIA_OPTIONS,
  FrameGate,
  GATE_INTERVAL_MS,
  PACE_MARGIN,
  SNAPSHOT_JPEG_QUALITY,
  SNAPSHOT_LONG_EDGE,
  SNAPSHOT_MAX_BYTES,
  SNAPSHOT_PNG_MAX_BYTES,
  SnapshotFailed,
  THUMB_HEIGHT,
  THUMB_WIDTH,
  encodeSnapshot,
  imageType,
  lumaDifference,
  nextFrameId,
  scaledSize,
  thumbnailLuma,
} from '../capture.js';
import { FLAG_FIRST, FLAG_LAST, HEADER_SIZE, Kind, decodeFrame } from '../framing.js';
import { MAX_PIECES_PER_TICK, MAX_PIECE_BYTES, Sender } from '../sender.js';

const SNAPSHOT_LIMITS = JSON.parse(readFileSync(new URL('../../protocol/jarvis.v1.json', import.meta.url)))['x-binary'].kinds['5'].limits;
const TICK_MS = 20; // the mic worklet's chunk length, which drives the sender

const PIXELS = THUMB_WIDTH * THUMB_HEIGHT;
const flat = (value) => new Float32Array(PIXELS).fill(value);
const pace = (screenFps, heartbeatS = 30) => ({ screen_fps: screenFps, camera_fps: 0, heartbeat_s: heartbeatS });

/** Run the gate like ScreenShare.poll: returns the reason a frame went out at nowMs, or null. */
function step(gate, nowMs, thumb) {
  if (!gate.wantsThumbnail(nowMs)) return null;
  const reason = gate.reason(nowMs, thumb);
  if (reason !== null) gate.markSent(nowMs, thumb);
  return reason;
}

test('scaled size keeps the aspect with a 1024 px long edge and never upscales', () => {
  assert.deepEqual(scaledSize(1512, 982), { width: 1024, height: 665 });
  assert.deepEqual(scaledSize(982, 1512), { width: 665, height: 1024 });
  assert.deepEqual(scaledSize(3840, 2160), { width: 1024, height: 576 });
  assert.deepEqual(scaledSize(640, 480), { width: 640, height: 480 });
  assert.deepEqual(scaledSize(10000, 3), { width: 1024, height: 1 });
  assert.throws(() => scaledSize(0, 10), RangeError);
});

test('thumbnail luma uses Rec. 601 weights on RGBA bytes', () => {
  const rgba = new Uint8ClampedArray([255, 255, 255, 255, 0, 0, 0, 255, 255, 0, 0, 0, 0, 255, 0, 255, 0, 0, 255, 255]);
  const luma = thumbnailLuma(rgba);
  const expected = [255, 0, 0.299 * 255, 0.587 * 255, 0.114 * 255];
  expected.forEach((value, i) => assert.ok(Math.abs(luma[i] - value) < 1e-3, `pixel ${i}: ${luma[i]}`));
  assert.throws(() => thumbnailLuma(new Uint8ClampedArray(6)), RangeError);
});

test('luma difference is the mean absolute difference as a fraction of full scale', () => {
  assert.equal(lumaDifference(flat(80), flat(80)), 0);
  assert.equal(lumaDifference(flat(0), flat(255)), 1);
  const a = flat(100);
  const b = flat(100);
  b.fill(200, 0, PIXELS / 4); // a quarter of the pixels change by 100
  assert.ok(Math.abs(lumaDifference(a, b) - 0.25 * (100 / 255)) < 1e-9);
  assert.throws(() => lumaDifference(flat(0), new Float32Array(3)), RangeError);
});

test('frame ids are a u16 that wraps', () => {
  assert.equal(nextFrameId(0), 1);
  assert.equal(nextFrameId(41), 42);
  assert.equal(nextFrameId(65535), 0);
});

test('no frames while screen_fps is 0, then one forced frame when the pace opens', () => {
  const gate = new FrameGate();
  assert.equal(step(gate, 0, flat(10)), null);
  gate.setPace(pace(0));
  assert.equal(step(gate, 1000, flat(10)), null);
  gate.setPace(pace(0.5));
  assert.equal(step(gate, 1250, flat(10)), 'start');
});

test('an unchanged screen sends only the heartbeat', () => {
  const gate = new FrameGate();
  gate.setPace(pace(0.5, 30));
  assert.equal(step(gate, 0, flat(50)), 'start');
  for (let t = GATE_INTERVAL_MS; t < 30000; t += GATE_INTERVAL_MS) assert.equal(step(gate, t, flat(50)), null, `at ${t} ms`);
  assert.equal(step(gate, 30000, flat(50)), 'heartbeat');
  assert.equal(step(gate, 30250, flat(50)), null);
});

test('a change above 1.5% is sent, one below it is not', () => {
  const gate = new FrameGate();
  gate.setPace(pace(0.5));
  assert.equal(step(gate, 0, flat(100)), 'start');
  const below = 100 + CHANGE_THRESHOLD * 255 - 0.01; // just under the threshold
  assert.equal(step(gate, 5000, flat(below)), null);
  assert.equal(step(gate, 5250, flat(below + 0.5)), 'change');
  // The comparison is with the last sent frame, so a slow drift adds up until it is sent.
  assert.equal(step(gate, 10000, flat(below + 0.5 + 3)), null);
  assert.equal(step(gate, 10250, flat(below + 0.5 + 4)), 'change');
});

test('frames are never closer than 1/screen_fps with the jitter margin, and checks are 250 ms apart', () => {
  const gate = new FrameGate();
  gate.setPace(pace(0.5));
  let value = 0;
  const sent = [];
  for (let t = 0; t <= 20000; t += 20) {
    value = (value + 40) % 256; // the screen changes all the time
    if (step(gate, t, flat(value)) !== null) sent.push(t);
  }
  const minGap = (PACE_MARGIN * 1000) / 0.5;
  assert.ok(sent.length >= 8, `only ${sent.length} frames`);
  sent.slice(1).forEach((t, i) => assert.ok(t - sent[i] >= minGap, `gap ${t - sent[i]} ms`));
  const quick = new FrameGate();
  quick.setPace(pace(30));
  assert.equal(quick.wantsThumbnail(0), true);
  assert.equal(quick.wantsThumbnail(GATE_INTERVAL_MS - 1), false);
  assert.equal(quick.wantsThumbnail(GATE_INTERVAL_MS), true);
});

test('a slower pace widens the gap at once; a pause and resume, or force(), sends the current view', () => {
  const gate = new FrameGate();
  gate.setPace(pace(0.5));
  assert.equal(step(gate, 0, flat(0)), 'start');
  gate.setPace(pace(0.33));
  assert.equal(step(gate, 3000, flat(200)), null); // 3000 ms < 1.1 / 0.33 s
  assert.equal(step(gate, 3500, flat(200)), 'change');
  gate.setPace(pace(0));
  assert.equal(step(gate, 60000, flat(200)), null);
  gate.setPace(pace(0.5));
  assert.equal(step(gate, 60250, flat(200)), 'start');
  gate.force();
  assert.equal(step(gate, 63000, flat(200)), 'start');
  assert.throws(() => gate.setPace(pace(-1)), RangeError);
  assert.throws(() => gate.setPace(pace(1, 0)), RangeError);
});

test('a frame goes out as kind 2 pieces of at most 8 KB with FIRST and LAST and the frame id', () => {
  const sender = new Sender({ nowUs: () => 0n });
  const sent = [];
  const socket = { readyState: 1, bufferedAmount: 0, send: (data) => sent.push({ size: data.byteLength, frame: decodeFrame(data) }) };
  const jpeg = new Uint8Array(30000).fill(7);
  jpeg.set([0xff, 0xd8, 0xff]);
  sender.enqueueFrame(Kind.SCREEN, nextFrameId(65535), jpeg);
  sender.enqueueFrame(Kind.SCREEN, 1, new Uint8Array([0xff, 0xd8, 0xff, 0xd9])); // replaces the queued frame
  sender.enqueueFrame(Kind.SCREEN, 0, jpeg); // the newest wins again
  while (sender.queuedPieces > 0) sender.tick(socket, null);
  assert.ok(sent.every(({ size, frame }) => size <= MAX_PIECE_BYTES && frame.kind === Kind.SCREEN && frame.stream === 0));
  assert.equal(sent[0].frame.flags, FLAG_FIRST);
  assert.equal(sent.at(-1).frame.flags, FLAG_LAST);
  assert.ok(Buffer.concat(sent.map(({ frame }) => frame.payload)).equals(Buffer.from(jpeg)));

  const single = [];
  const one = new Sender({ nowUs: () => 0n });
  one.enqueueFrame(Kind.SCREEN, 5, new Uint8Array([0xff, 0xd8, 0xff, 0xd9]));
  one.tick({ readyState: 1, bufferedAmount: 0, send: (data) => single.push(decodeFrame(data)) }, null);
  assert.deepEqual(single.map((f) => f.flags), [FLAG_FIRST | FLAG_LAST]);
});

const PNG_MAGIC = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
const JPEG_MAGIC = [0xff, 0xd8, 0xff];

/** Image bytes of a given size that start with the given magic bytes. */
function fakeImage(magic, size) {
  const bytes = new Uint8Array(size).fill(0x42);
  bytes.set(magic);
  return bytes;
}

/** An encoder stand-in for encodeSnapshot that records its calls and returns sizes per format. */
function fakeEncoder(sizes) {
  const calls = [];
  const encode = async (type, quality) => {
    calls.push({ type, quality });
    return fakeImage(type === 'image/png' ? PNG_MAGIC : JPEG_MAGIC, sizes[type]);
  };
  return { encode, calls };
}

test('snapshots keep native resolution up to a 3072 px long edge', () => {
  assert.equal(SNAPSHOT_LONG_EDGE, 3072);
  assert.deepEqual(scaledSize(3024, 1964, SNAPSHOT_LONG_EDGE), { width: 3024, height: 1964 });
  assert.deepEqual(scaledSize(1512, 982, SNAPSHOT_LONG_EDGE), { width: 1512, height: 982 });
  assert.deepEqual(scaledSize(6016, 3384, SNAPSHOT_LONG_EDGE), { width: 3072, height: 1728 });
  assert.deepEqual(scaledSize(2000, 5120, SNAPSHOT_LONG_EDGE), { width: 1200, height: 3072 });
});

test('image type comes from the magic bytes', () => {
  assert.equal(imageType(fakeImage(PNG_MAGIC, 20)), 'image/png');
  assert.equal(imageType(fakeImage(JPEG_MAGIC, 20)), 'image/jpeg');
  assert.equal(imageType(new Uint8Array([0x89, 0x50, 0x4e])), null);
  assert.equal(imageType(new Uint8Array([0x47, 0x49, 0x46, 0x38])), null);
  assert.equal(imageType(new Uint8Array(0)), null);
});

test('a snapshot is a PNG up to 4 MB', async () => {
  const { encode, calls } = fakeEncoder({ 'image/png': SNAPSHOT_PNG_MAX_BYTES });
  const { type, bytes } = await encodeSnapshot(encode);
  assert.equal(type, 'image/png');
  assert.equal(bytes.byteLength, SNAPSHOT_PNG_MAX_BYTES);
  assert.deepEqual(calls, [{ type: 'image/png', quality: undefined }]);
});

test('a PNG over 4 MB is replaced by a JPEG at quality 0.9', async () => {
  const { encode, calls } = fakeEncoder({ 'image/png': SNAPSHOT_PNG_MAX_BYTES + 1, 'image/jpeg': 900000 });
  const { type, bytes } = await encodeSnapshot(encode);
  assert.equal(type, 'image/jpeg');
  assert.equal(imageType(bytes), 'image/jpeg');
  assert.equal(bytes.byteLength, 900000);
  assert.equal(SNAPSHOT_JPEG_QUALITY, 0.9);
  assert.deepEqual(calls, [{ type: 'image/png', quality: undefined }, { type: 'image/jpeg', quality: 0.9 }]);
});

test('a snapshot over the brain limit is refused with a sentence the model can say', async () => {
  const { encode } = fakeEncoder({ 'image/png': SNAPSHOT_MAX_BYTES * 2, 'image/jpeg': SNAPSHOT_MAX_BYTES + 1 });
  await assert.rejects(encodeSnapshot(encode), (err) => err instanceof SnapshotFailed && /too large/.test(err.message));
});

test('the largest snapshot the client sends fits the brain\'s transfer window at the sender\'s rate', () => {
  // A 4 MiB PNG at 2 pieces of 8 KB per 20 ms takes about 5.1 s; the brain once gave a snapshot 4 s in all.
  const uploadMs = (bytes) => Math.ceil(Math.ceil(bytes / (MAX_PIECE_BYTES - HEADER_SIZE)) / MAX_PIECES_PER_TICK) * TICK_MS;
  const budgetMs = SNAPSHOT_LIMITS.transfer_s * 1000 * 0.8; // room for socket back-pressure on a slow link
  assert.ok(SNAPSHOT_PNG_MAX_BYTES < SNAPSHOT_MAX_BYTES);
  assert.ok(SNAPSHOT_MAX_BYTES <= SNAPSHOT_LIMITS.max_bytes);
  assert.ok(uploadMs(SNAPSHOT_MAX_BYTES) <= budgetMs, `${uploadMs(SNAPSHOT_MAX_BYTES)} ms > ${budgetMs} ms`);
});

test('display capture asks for the native size, which Chrome otherwise caps', () => {
  const { width, height } = DISPLAY_MEDIA_OPTIONS.video;
  assert.ok(width.max >= SNAPSHOT_LONG_EDGE && height.max >= SNAPSHOT_LONG_EDGE);
  assert.equal(DISPLAY_MEDIA_OPTIONS.video.displaySurface, 'window');
});

test('a snapshot goes out as kind 5 pieces of at most 8 KB with the snapshot id and FIRST/LAST', () => {
  const sender = new Sender({ nowUs: () => 0n });
  const sent = [];
  const socket = { readyState: 1, bufferedAmount: 0, send: (data) => sent.push({ size: data.byteLength, frame: decodeFrame(data) }) };
  const png = fakeImage(PNG_MAGIC, 50000);
  sender.enqueueSnapshot(65535, png);
  while (sender.queuedPieces > 0) sender.tick(socket, null);
  assert.equal(sent.length, Math.ceil(50000 / (MAX_PIECE_BYTES - 16)));
  assert.ok(sent.every(({ size, frame }) => size <= MAX_PIECE_BYTES && frame.kind === Kind.SNAPSHOT && frame.stream === 65535));
  assert.deepEqual(sent.map(({ frame }) => frame.flags), [FLAG_FIRST, ...Array(sent.length - 2).fill(0), FLAG_LAST]);
  assert.ok(Buffer.concat(sent.map(({ frame }) => frame.payload)).equals(Buffer.from(png)));
});
