import assert from 'node:assert/strict';
import { test } from 'node:test';

import { CAMERA_CONSTRAINTS, Camera, CameraPacer, CameraRefused } from '../camera.js';
import { LONG_EDGE, PACE_MARGIN } from '../capture.js';

const JPEG = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3]);
const pace = (cameraFps) => ({ screen_fps: 0, camera_fps: cameraFps, heartbeat_s: 30 });
const settle = () => new Promise((resolve) => setImmediate(resolve));

/** A frame reader like MediaStreamTrackProcessor's: push() delivers a frame to a waiting or later read(). */
function fakeReader() {
  const waiting = [];
  const queued = [];
  return {
    cancelled: false,
    push(frame) {
      const read = waiting.shift();
      if (read !== undefined) read({ value: frame, done: false });
      else queued.push(frame);
    },
    read() {
      if (queued.length > 0) return Promise.resolve({ value: queued.shift(), done: false });
      if (this.cancelled) return Promise.resolve({ value: undefined, done: true });
      return new Promise((resolve) => waiting.push(resolve));
    },
    async cancel() {
      this.cancelled = true;
      for (const read of waiting.splice(0)) read({ value: undefined, done: true });
    },
  };
}

function fakeFrame(width = 1920, height = 1080) {
  return { displayWidth: width, displayHeight: height, closed: false, close() { this.closed = true; } };
}

function fakeTrack() {
  const listeners = new Map();
  return {
    label: 'FaceTime HD Camera',
    stopped: false,
    addEventListener(type, listener) { listeners.set(type, listener); },
    removeEventListener(type, listener) { if (listeners.get(type) === listener) listeners.delete(type); },
    fire(type) { listeners.get(type)?.(); },
    stop() { this.stopped = true; },
  };
}

/** The browser parts Camera uses, all fake: no real camera is ever opened. */
function fakePlatform({ available = true, videoTracks = null, encode = null } = {}) {
  const track = fakeTrack();
  const platform = {
    track,
    stream: null,
    constraints: [],
    clock: 0,
    reader: fakeReader(),
    encoded: [],
    available: () => available,
    async getUserMedia(constraints) {
      platform.constraints.push(constraints);
      const video = videoTracks ?? [track];
      platform.stream = { getVideoTracks: () => video, getTracks: () => [track] };
      return platform.stream;
    },
    frameReader: () => platform.reader,
    jpegEncoder: () => encode ?? (async (frame, width, height) => {
      platform.encoded.push({ frame, width, height });
      return JPEG;
    }),
    now: () => platform.clock,
  };
  return platform;
}

const handlers = (log = []) => ({ onEnded: () => log.push('ended'), onError: (err) => log.push(`error: ${err.message}`) });

test('the pacer sends nothing at camera_fps 0, the first frame at once, then one per 1/camera_fps with the margin', () => {
  const pacer = new CameraPacer();
  assert.equal(pacer.due(0), false);
  pacer.setPace(pace(0.33));
  assert.equal(pacer.due(0), true);
  pacer.markSent(0);
  const gapMs = (PACE_MARGIN * 1000) / 0.33;
  assert.equal(pacer.due(gapMs - 1), false);
  assert.equal(pacer.due(gapMs), true);
  pacer.setPace(pace(0));
  assert.equal(pacer.due(gapMs * 10), false);
  assert.throws(() => pacer.setPace(pace(-1)), RangeError);
  assert.throws(() => pacer.setPace({}), RangeError);
});

test('the camera asks getUserMedia for video only, no microphone', async () => {
  assert.equal(CAMERA_CONSTRAINTS.audio, false);
  assert.ok(CAMERA_CONSTRAINTS.video);
  const platform = fakePlatform();
  const camera = await Camera.open(handlers(), platform);
  assert.deepEqual(platform.constraints, [CAMERA_CONSTRAINTS]);
  assert.equal(camera.stream, platform.stream);
  assert.equal(camera.label, 'FaceTime HD Camera');
  camera.stop();
});

test('a browser that cannot read camera frames is refused before the camera opens', async () => {
  const platform = fakePlatform({ available: false });
  await assert.rejects(Camera.open(handlers(), platform), CameraRefused);
  assert.deepEqual(platform.constraints, []);
});

test('a stream without a video track is refused and every track is stopped', async () => {
  const platform = fakePlatform({ videoTracks: [] });
  await assert.rejects(Camera.open(handlers(), platform), CameraRefused);
  assert.equal(platform.track.stopped, true);
});

test('a frame goes out scaled to the long edge, then the next one only after the pace gap', async () => {
  const platform = fakePlatform();
  const camera = await Camera.open(handlers(), platform);
  const offered = [];
  const offer = (frameId, jpeg) => {
    offered.push({ frameId, bytes: jpeg.byteLength });
    return true;
  };
  camera.poll(offer); // no frame from the camera yet, and no pace
  const first = fakeFrame();
  platform.reader.push(first);
  await settle();
  camera.poll(offer);
  await settle();
  assert.deepEqual(offered, []); // camera_fps is still 0

  camera.setPace(pace(0.5));
  camera.poll(offer);
  camera.poll(offer); // one encode at a time
  await settle();
  assert.deepEqual(platform.encoded.map(({ width, height }) => [width, height]), [[LONG_EDGE, 576]]);
  assert.deepEqual(offered, [{ frameId: 0, bytes: JPEG.byteLength }]);

  const second = fakeFrame();
  platform.reader.push(second);
  await settle();
  assert.equal(first.closed, true); // only the newest frame is kept
  platform.clock = (PACE_MARGIN * 1000) / 0.5 - 1;
  camera.poll(offer);
  await settle();
  assert.equal(offered.length, 1);
  platform.clock += 1;
  camera.poll(offer);
  await settle();
  assert.deepEqual(offered.map((o) => o.frameId), [0, 1]);
  assert.equal(platform.encoded[1].frame, second);
  camera.stop();
});

test('a frame the page does not queue keeps its id and the pace, so the next poll tries again', async () => {
  const platform = fakePlatform();
  const camera = await Camera.open(handlers(), platform);
  camera.setPace(pace(1));
  platform.reader.push(fakeFrame(640, 480));
  await settle();
  const ids = [];
  camera.poll((frameId) => {
    ids.push(frameId);
    return false;
  });
  await settle();
  camera.poll((frameId) => {
    ids.push(frameId);
    return true;
  });
  await settle();
  assert.deepEqual(ids, [0, 0]);
  assert.deepEqual([platform.encoded[0].width, platform.encoded[0].height], [640, 480]); // never upscaled
  camera.stop();
});

test('stop releases the reader, the newest frame and the track; an ended track before stop reports it', async () => {
  const log = [];
  const platform = fakePlatform();
  const camera = await Camera.open(handlers(log), platform);
  const frame = fakeFrame();
  platform.reader.push(frame);
  await settle();
  platform.track.fire('ended');
  assert.deepEqual(log, ['ended']);
  camera.stop();
  assert.equal(platform.track.stopped, true);
  assert.equal(platform.reader.cancelled, true);
  assert.equal(frame.closed, true);
  platform.track.fire('ended'); // the listener is gone
  camera.stop(); // a second stop changes nothing
  assert.deepEqual(log, ['ended']);
  const offered = [];
  camera.setPace(pace(1));
  camera.poll((frameId) => offered.push(frameId));
  await settle();
  assert.deepEqual(offered, []);
});

test('a frame that cannot be encoded reports an error; one that fails after stop does not', async () => {
  const log = [];
  let fail;
  const platform = fakePlatform({ encode: () => new Promise((resolve, reject) => { fail = reject; }) });
  const camera = await Camera.open(handlers(log), platform);
  camera.setPace(pace(1));
  platform.reader.push(fakeFrame());
  await settle();
  camera.poll(() => true);
  fail(new Error('the encoder is gone'));
  await settle();
  assert.deepEqual(log, ['error: the encoder is gone']);

  camera.poll(() => true);
  camera.stop();
  fail(new Error('late'));
  await settle();
  assert.deepEqual(log, ['error: the encoder is gone']);
});
