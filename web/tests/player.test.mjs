import assert from 'node:assert/strict';
import { test } from 'node:test';

import { ResponsePlayer, float32ToPcm16le } from '../dsp.js';

const QUANTUM = 128;

function tone(n, amplitude = 0.5) {
  return Float32Array.from({ length: n }, (_, i) => amplitude * Math.sin((2 * Math.PI * 440 * i) / 24000));
}

/** Render `quanta` render quanta; returns {events, outputs} with one entry per quantum. */
function render(player, quanta) {
  const events = [];
  const outputs = [];
  for (let q = 0; q < quanta; q++) {
    const out = new Float32Array(QUANTUM).fill(NaN);
    player.render(out, (event) => events.push({ ...event, quantum: q }));
    outputs.push(out);
  }
  return { events, outputs };
}

const silent = (out) => out.every((s) => s === 0);
const newPlayer = (outRate = 48000) => new ResponsePlayer({ inRate: 24000, outRate, prebufferMs: 80 });

test('done is emitted only after playback passed the last sample', () => {
  const player = newPlayer();
  player.begin(1);
  for (let i = 0; i < 5; i++) player.write(1, tone(480)); // 100 ms at 24 kHz
  assert.deepEqual(player.end(1), { received: 2400 });
  // 2400 samples at 24 kHz become exactly 4800 at 48 kHz: 37.5 quanta.
  const { events, outputs } = render(player, 40);
  assert.equal(events.length, 1);
  assert.deepEqual(events[0], { type: 'done', response: 1, playedMs: 100, underruns: 0, quantum: 37 });
  assert.equal(player.playedSamples, 4800);
  assert.ok(!silent(outputs[0]));
  assert.ok(outputs[37].subarray(64).every((s) => s === 0), 'the rest of the last quantum is silence');
  assert.ok(outputs.every((out) => out.every((s) => !Number.isNaN(s))), 'every sample is written');
});

test('without audio.end there is no done, however long it plays', () => {
  const player = newPlayer();
  player.begin(1);
  player.write(1, tone(2400));
  const { events } = render(player, 100);
  assert.equal(events.length, 0);
  assert.equal(player.underruns, 1, 'one dry spell, counted once');
});

test('a response waits for 80 ms of prebuffer before it starts', () => {
  const player = newPlayer();
  player.begin(1);
  player.write(1, tone(1000)); // about 42 ms
  let { outputs } = render(player, 10);
  assert.ok(outputs.every(silent));
  assert.equal(player.underruns, 0, 'waiting for the prebuffer is not an underrun');
  assert.equal(player.playedSamples, 0);
  player.write(1, tone(960)); // now about 82 ms
  ({ outputs } = render(player, 1));
  assert.ok(!silent(outputs[0]));
});

test('a response shorter than the prebuffer plays once it has ended', () => {
  const player = newPlayer();
  player.begin(1);
  player.write(1, tone(240)); // 10 ms
  assert.ok(render(player, 3).outputs.every(silent));
  player.end(1);
  const { events, outputs } = render(player, 5);
  assert.ok(!silent(outputs[0]));
  assert.deepEqual(events.map((e) => [e.response, e.playedMs]), [[1, 10]]);
});

test('underruns count once per dry spell, only inside a response that has not ended', () => {
  const player = newPlayer();
  player.begin(1);
  player.write(1, tone(2400));
  render(player, 50); // plays 4800 samples, then runs dry
  assert.equal(player.underruns, 1);
  player.write(1, tone(480));
  render(player, 20);
  assert.equal(player.underruns, 2);
  player.write(1, tone(480));
  player.end(1);
  const { events } = render(player, 20);
  assert.equal(player.underruns, 2, 'silence after the end is not an underrun');
  assert.equal(events[0].underruns, 2);
  assert.equal(events[0].playedMs, 140); // (2400 + 480 + 480) samples at 24 kHz
});

test('flush empties the player in one quantum and reports played ms', () => {
  const player = newPlayer();
  player.begin(3);
  player.write(3, tone(4800)); // 200 ms
  render(player, 30); // 3840 samples = 80 ms
  const result = player.flush(3);
  assert.deepEqual(result, { response: 3, playedMs: 80, underruns: 0 });
  const { outputs, events } = render(player, 5);
  assert.ok(outputs.every(silent));
  assert.equal(events.length, 0, 'a flushed response never reports done');
  assert.equal(player.bufferedMs, 0);
  assert.throws(() => player.write(3, tone(10)), /not the streaming response/);
  assert.throws(() => player.end(3), /not the streaming response/);
  assert.deepEqual(player.flush(3), result, 'flushing again returns the stored result');
  assert.throws(() => player.begin(3), /already finished/);
});

test('flush does not count audio still in the output pipeline as played', () => {
  const player = newPlayer();
  player.begin(3);
  player.write(3, tone(4800)); // 200 ms
  render(player, 30); // 80 ms read out of the ring
  assert.deepEqual(player.flush(3, 25), { response: 3, playedMs: 55, underruns: 0 });
  assert.deepEqual(player.flush(3, 25), { response: 3, playedMs: 55, underruns: 0 }, 'the stored result is not reduced again');
  player.begin(4);
  player.write(4, tone(4800));
  render(player, 3); // 384 samples = 8 ms read out
  assert.deepEqual(player.flush(4, 500), { response: 4, playedMs: 0, underruns: 0 }, 'clamped at 0');
  assert.throws(() => player.flush(5, -1), /latencyMs/);
});

test('position reports the response being played and how far it is', () => {
  const player = newPlayer();
  assert.equal(player.position(), null);
  player.begin(6);
  player.write(6, tone(4800)); // 200 ms
  assert.equal(player.position(), null, 'not started until the prebuffer is played from');
  render(player, 30);
  assert.deepEqual(player.position(), { response: 6, playedMs: 80, underruns: 0 });
  player.flush(6);
  assert.equal(player.position(), null);
});

test('flush of a response that already finished or was never seen', () => {
  const player = newPlayer();
  player.begin(1);
  player.write(1, tone(2400));
  player.end(1);
  render(player, 40);
  assert.deepEqual(player.flush(1), { response: 1, playedMs: 100, underruns: 0 });
  assert.deepEqual(player.flush(9), { response: 9, playedMs: 0, underruns: 0 });
});

test('responses queue in order; flush drops the named response and older ones only', () => {
  const player = newPlayer();
  player.begin(1);
  player.write(1, tone(2400));
  player.end(1);
  player.begin(2);
  player.write(2, tone(2400));
  player.end(2);
  player.begin(3);
  player.write(3, tone(2400));
  render(player, 10);
  assert.deepEqual(player.flush(2), { response: 2, playedMs: 0, underruns: 0 });
  const { events, outputs } = render(player, 40);
  assert.equal(events.length, 0, 'response 3 has not ended');
  assert.ok(!silent(outputs[0]), 'response 3 plays right after the flush');
  player.end(3);
  assert.deepEqual(render(player, 40).events.map((e) => e.response), [3]);
});

test('two ended responses report done in order', () => {
  const player = newPlayer();
  for (const response of [1, 2]) {
    player.begin(response);
    player.write(response, tone(1200));
    player.end(response);
  }
  const { events } = render(player, 40);
  assert.deepEqual(events.map((e) => [e.response, e.playedMs]), [[1, 50], [2, 50]]);
  assert.ok(events[0].quantum < events[1].quantum);
});

test('response order is modular u16 and begin is checked', () => {
  const player = newPlayer();
  player.begin(65535);
  assert.throws(() => player.begin(0), /before response 65535 ended/);
  player.end(65535);
  player.begin(0);
  player.end(0);
  assert.throws(() => player.begin(65534), /not newer/);
  assert.throws(() => player.begin(65536), RangeError);
  assert.throws(() => player.write(7, tone(1)), /not the streaming response/);
});

test('accounting holds at a non-integer ratio (24 kHz -> 44.1 kHz)', () => {
  const player = newPlayer(44100);
  player.begin(1);
  for (let i = 0; i < 50; i++) player.write(1, tone(480)); // 1 s
  player.end(1);
  const quanta = Math.ceil(44100 / QUANTUM);
  const { events } = render(player, quanta + 2);
  assert.equal(player.playedSamples, 44100);
  assert.deepEqual(events.map((e) => [e.quantum, e.playedMs]), [[quanta - 1, 1000]]);
});

test('player worklet forwards accounting to the main thread', async () => {
  const posted = [];
  let Processor = null;
  globalThis.sampleRate = 48000;
  globalThis.AudioWorkletProcessor = class {
    constructor() {
      this.port = { postMessage: (data) => posted.push(data), onmessage: null };
    }
  };
  globalThis.registerProcessor = (name, cls) => {
    assert.equal(name, 'jarvis-player');
    Processor = cls;
  };
  await import('../player-worklet.js');
  const node = new Processor();
  const send = (data) => node.port.onmessage({ data });
  const quantum = () => {
    const out = new Float32Array(QUANTUM);
    assert.equal(node.process([], [[out]]), true);
    return out;
  };

  send({ type: 'begin', response: 1 });
  assert.match(posted.pop().message, /begin before config/);
  assert.ok(silent(quantum()));

  send({ type: 'config', outRate: 24000 });
  send({ type: 'begin', response: 1 });
  send({ type: 'chunk', response: 1, pcm: float32ToPcm16le(tone(1200)) });
  send({ type: 'end', response: 1, totalSamples: 1300 });
  assert.deepEqual(posted.pop(), { type: 'mismatch', response: 1, received: 1200, totalSamples: 1300 });
  for (let i = 0; i < 100; i++) quantum(); // 12800 samples: past the end and past one 250 ms stats period
  assert.deepEqual(posted.find((m) => m.type === 'done'), { type: 'done', response: 1, playedMs: 50, underruns: 0 });
  assert.ok(posted.some((m) => m.type === 'stats' && m.underruns === 0 && m.playing === null), 'stats every 250 ms');

  send({ type: 'begin', response: 2 });
  send({ type: 'chunk', response: 2, pcm: float32ToPcm16le(tone(4800)) });
  for (let i = 0; i < 30; i++) quantum();
  send({ type: 'flush', response: 2, reply: true, latencyMs: 20 });
  assert.deepEqual(posted.pop(), { type: 'flushed', response: 2, playedMs: 60, underruns: 0, reply: true });
  assert.ok(silent(quantum()), 'silent in the next quantum');

  send({ type: 'chunk', response: 2, pcm: float32ToPcm16le(tone(10)) });
  assert.match(posted.pop().message, /not the streaming response/);
  send({ type: 'reset' });
  send({ type: 'begin', response: 1 });
  assert.notEqual(posted.at(-1)?.type, 'error', 'a reset forgets earlier response numbers');
  send({ type: 'bogus' });
  assert.match(posted.pop().message, /unknown message type bogus/);
});
