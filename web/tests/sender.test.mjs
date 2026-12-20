import assert from 'node:assert/strict';
import { test } from 'node:test';

import { FLAG_FIRST, FLAG_LAST, Kind, decodeFrame } from '../framing.js';
import { MAX_BUFFERED_BYTES, MAX_PIECE_BYTES, MAX_PIECES_PER_TICK, Sender } from '../sender.js';

/** A WebSocket stand-in: records frames; bufferedAmount grows with each send unless drained. */
class FakeSocket {
  constructor() {
    this.readyState = 1;
    this.bufferedAmount = 0;
    this.sent = [];
  }

  send(data) {
    this.sent.push(decodeFrame(data));
    this.bufferedAmount += data.byteLength;
    assert.ok(data.byteLength <= MAX_PIECE_BYTES || this.sent.at(-1).kind === Kind.MIC, 'image piece over 8 KB');
  }

  drain() {
    this.bufferedAmount = 0;
  }

  take() {
    const frames = this.sent;
    this.sent = [];
    return frames;
  }
}

const mic = () => new Int16Array(480).buffer;
const image = (size, fill) => new Uint8Array(size).fill(fill);
let clock = 0n;
const newSender = () => new Sender({ nowUs: () => (clock += 20000n) });

function reassemble(frames, kind, stream) {
  const pieces = frames.filter((f) => f.kind === kind && f.stream === stream);
  assert.ok(pieces.length > 0);
  assert.equal(pieces[0].flags & FLAG_FIRST, FLAG_FIRST);
  assert.equal(pieces.at(-1).flags & FLAG_LAST, FLAG_LAST);
  pieces.slice(1, -1).forEach((p) => assert.equal(p.flags, 0));
  return Buffer.concat(pieces.map((p) => p.payload));
}

test('the mic chunk is sent first in every tick', () => {
  const sender = newSender();
  const socket = new FakeSocket();
  sender.enqueueSnapshot(9, image(20000, 1));
  sender.enqueueFrame(Kind.SCREEN, 1, image(20000, 2));
  for (let i = 0; i < 4; i++) {
    socket.drain();
    const result = sender.tick(socket, mic());
    const frames = socket.take();
    assert.equal(frames[0].kind, Kind.MIC);
    assert.equal(frames[0].payload.byteLength, 960);
    assert.equal(frames[0].stream, 0);
    assert.deepEqual(result, { audio: true, pieces: frames.length - 1 });
  }
});

test('at most 2 pieces per tick, each at most 8 KB with header', () => {
  const sender = newSender();
  const socket = new FakeSocket();
  sender.enqueueFrame(Kind.SCREEN, 1, image(100000, 3));
  const before = sender.queuedPieces;
  assert.equal(before, Math.ceil(100000 / (MAX_PIECE_BYTES - 16)));
  socket.drain();
  sender.tick(socket, null);
  assert.equal(socket.sent.length, MAX_PIECES_PER_TICK);
  assert.equal(sender.queuedPieces, before - 2);
});

test('no pieces while bufferedAmount is at or over 24 KB; audio still goes', () => {
  const sender = newSender();
  const socket = new FakeSocket();
  sender.enqueueFrame(Kind.SCREEN, 1, image(30000, 4));
  socket.bufferedAmount = MAX_BUFFERED_BYTES;
  assert.deepEqual(sender.tick(socket, mic()), { audio: true, pieces: 0 });
  assert.deepEqual(socket.take().map((f) => f.kind), [Kind.MIC]);
  // Just under the limit: one piece fits, then the buffer is over the limit.
  socket.bufferedAmount = MAX_BUFFERED_BYTES - 1000 - 976;
  assert.deepEqual(sender.tick(socket, mic()), { audio: true, pieces: 1 });
});

test('audio is never dropped, whatever the buffer level', () => {
  const sender = newSender();
  const socket = new FakeSocket();
  socket.bufferedAmount = 10 * 1024 * 1024;
  for (let i = 0; i < 100; i++) sender.tick(socket, mic());
  const frames = socket.take();
  assert.equal(frames.length, 100);
  assert.deepEqual(frames.map((f) => f.seq), Array.from({ length: 100 }, (_, i) => i));
});

test('snapshot pieces go before frame pieces', () => {
  const sender = newSender();
  const socket = new FakeSocket();
  sender.enqueueFrame(Kind.SCREEN, 1, image(10000, 5));
  sender.enqueueSnapshot(7, image(20000, 6));
  const kinds = [];
  while (sender.queuedPieces > 0) {
    socket.drain();
    sender.tick(socket, null);
    kinds.push(...socket.take().map((f) => f.kind));
  }
  const firstScreen = kinds.indexOf(Kind.SCREEN);
  assert.ok(kinds.lastIndexOf(Kind.SNAPSHOT) < firstScreen, kinds.join(','));
});

test('a newer frame replaces a queued older frame of the same kind', () => {
  const sender = newSender();
  const socket = new FakeSocket();
  sender.enqueueFrame(Kind.SCREEN, 1, image(10000, 1));
  sender.enqueueFrame(Kind.CAMERA, 2, image(100, 2));
  sender.enqueueFrame(Kind.SCREEN, 3, image(10000, 3));
  const frames = [];
  while (sender.queuedPieces > 0) {
    socket.drain();
    sender.tick(socket, null);
    frames.push(...socket.take());
  }
  assert.deepEqual([...new Set(frames.map((f) => `${f.kind}:${f.stream}`))], ['2:3', '3:2']);
  assert.ok(reassemble(frames, Kind.SCREEN, 3).equals(Buffer.from(image(10000, 3))));
});

test('a frame already partly sent is finished; the newer one waits behind it', () => {
  const sender = newSender();
  const socket = new FakeSocket();
  sender.enqueueFrame(Kind.SCREEN, 1, image(40000, 1)); // 5 pieces
  sender.tick(socket, null); // sends pieces 1-2 of frame 1
  sender.enqueueFrame(Kind.SCREEN, 2, image(10000, 2));
  sender.enqueueFrame(Kind.SCREEN, 3, image(10000, 3)); // replaces frame 2, which has not started
  const frames = socket.take();
  while (sender.queuedPieces > 0) {
    socket.drain();
    sender.tick(socket, null);
    frames.push(...socket.take());
  }
  assert.deepEqual([...new Set(frames.map((f) => f.stream))], [1, 3]);
  assert.ok(reassemble(frames, Kind.SCREEN, 1).equals(Buffer.from(image(40000, 1))));
  assert.ok(reassemble(frames, Kind.SCREEN, 3).equals(Buffer.from(image(10000, 3))));
});

test('seq counts per kind at send time, so replaced frames leave no gap', () => {
  const sender = newSender();
  const socket = new FakeSocket();
  sender.enqueueFrame(Kind.SCREEN, 1, image(10000, 1));
  sender.enqueueFrame(Kind.SCREEN, 2, image(10000, 2));
  sender.enqueueSnapshot(5, image(100, 9));
  const frames = [];
  while (sender.queuedPieces > 0) {
    socket.drain();
    sender.tick(socket, mic());
    frames.push(...socket.take());
  }
  for (const kind of [Kind.MIC, Kind.SCREEN, Kind.SNAPSHOT]) {
    const seqs = frames.filter((f) => f.kind === kind).map((f) => f.seq);
    assert.deepEqual(seqs, Array.from({ length: seqs.length }, (_, i) => i), `kind ${kind}`);
  }
  const times = frames.map((f) => f.tUs);
  assert.ok(times.every((t, i) => i === 0 || t > times[i - 1]));
});

test('dropFrames forgets queued and partly sent frames of one kind only', () => {
  const sender = newSender();
  const socket = new FakeSocket();
  sender.enqueueFrame(Kind.SCREEN, 1, image(40000, 1)); // 5 pieces
  sender.tick(socket, null); // sends pieces 1-2 of frame 1
  sender.enqueueFrame(Kind.CAMERA, 7, image(100, 7));
  sender.enqueueFrame(Kind.SCREEN, 2, image(10000, 2));
  sender.enqueueSnapshot(4, image(100, 4));
  socket.take();
  sender.dropFrames(Kind.SCREEN);
  const frames = [];
  while (sender.queuedPieces > 0) {
    socket.drain();
    sender.tick(socket, null);
    frames.push(...socket.take());
  }
  assert.deepEqual(frames.map((f) => `${f.kind}:${f.stream}`), ['5:4', '3:7']);
  assert.throws(() => sender.dropFrames(Kind.MIC), RangeError);
});

test('dropSnapshots forgets queued and partly sent snapshots, returns their ids, and keeps frames', () => {
  const sender = newSender();
  const socket = new FakeSocket();
  sender.enqueueSnapshot(4, image(40000, 4)); // 5 pieces
  sender.tick(socket, null); // sends pieces 1-2 of snapshot 4
  sender.enqueueSnapshot(5, image(100, 5));
  sender.enqueueFrame(Kind.SCREEN, 1, image(100, 1));
  socket.take();
  assert.deepEqual(sender.dropSnapshots(), [4, 5]);
  assert.deepEqual(sender.dropSnapshots(), []);
  const frames = [];
  while (sender.queuedPieces > 0) {
    socket.drain();
    sender.tick(socket, null);
    frames.push(...socket.take());
  }
  assert.deepEqual(frames.map((f) => `${f.kind}:${f.stream}`), ['2:1']);
});

test('dropSnapshot forgets one snapshot, even partly sent, and lets the next one and frames go out', () => {
  const sender = newSender();
  const socket = new FakeSocket();
  sender.enqueueSnapshot(4, image(40000, 4)); // 5 pieces
  sender.tick(socket, null); // sends pieces 1-2 of snapshot 4
  sender.enqueueSnapshot(5, image(100, 5));
  sender.enqueueFrame(Kind.SCREEN, 1, image(100, 1));
  socket.take();
  assert.equal(sender.dropSnapshot(4), true);
  assert.equal(sender.dropSnapshot(4), false);
  socket.drain();
  sender.tick(socket, null);
  assert.deepEqual(socket.take().map((f) => `${f.kind}:${f.stream}`), ['5:5', '2:1']);
});

test('bad arguments are rejected', () => {
  const sender = newSender();
  assert.throws(() => sender.enqueueFrame(Kind.MIC, 1, image(10, 0)), RangeError);
  assert.throws(() => sender.enqueueFrame(Kind.SCREEN, 65536, image(10, 0)), RangeError);
  assert.throws(() => sender.enqueueFrame(Kind.SCREEN, 1, new Uint8Array(0)), RangeError);
  assert.throws(() => sender.enqueueSnapshot(-1, image(10, 0)), RangeError);
  const closed = new FakeSocket();
  closed.readyState = 3;
  assert.throws(() => sender.tick(closed, mic()));
});
