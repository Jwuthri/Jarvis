import assert from 'node:assert/strict';
import { afterEach, mock, test } from 'node:test';

import { PROTOCOL_VERSION } from '../framing.js';
import { Connection, FATAL_CLOSE_MESSAGES, RECONNECT_WINDOW_MS } from '../ws.js';

/** A WebSocket the test opens, feeds and closes by hand. */
class FakeSocket {
  static OPEN = 1;
  static made = [];

  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    FakeSocket.made.push(this);
  }

  send(data) {
    this.sent.push(JSON.parse(data));
  }

  open() {
    this.readyState = FakeSocket.OPEN;
    this.onopen();
  }

  receive(message) {
    this.onmessage({ data: JSON.stringify(message) });
  }

  close(code, reason = '') {
    this.readyState = 3;
    this.onclose({ code, reason });
  }
}

const welcome = (sessionId) => ({ type: 'welcome', session_id: sessionId, resumed: false });

/** A connection on fake sockets and mocked timers; `clock.now` is the connection's clock in ms. */
function connect() {
  FakeSocket.made = [];
  mock.timers.enable({ apis: ['setTimeout', 'setInterval'] });
  const clock = { now: 0 };
  const statuses = [];
  const conn = new Connection({
    url: 'ws://localhost:8791/v1/session',
    token: 'test-token',
    version: '0.1.0',
    micRates: [24000],
    handlers: { onStatus: (status, detail) => statuses.push([status, detail]), onJson() {}, onFrame() {}, onRtt() {}, onSocketLost() {} },
    WebSocketImpl: FakeSocket,
    nowMs: () => clock.now,
  });
  conn.start();
  return { conn, clock, statuses };
}

/** Let ms pass on both clocks. */
function advance(clock, ms) {
  clock.now += ms;
  mock.timers.tick(ms);
}

afterEach(() => {
  mock.timers.reset();
});

test('a new chat forgets the session id and ignores late replies from the previous connection', () => {
  const { conn, clock } = connect();
  const old = FakeSocket.made[0];
  old.open();
  old.receive(welcome('previous'));
  conn.newSession();
  const fresh = FakeSocket.made[1];
  fresh.open();
  assert.equal('session_id' in fresh.sent[0], false);
  fresh.receive(welcome('new'));
  old.receive(welcome('previous'));
  advance(clock, 1500);
  assert.equal(FakeSocket.made.length, 2);
  assert.equal(conn.sessionId, 'new');
});

test('a close with 1012 (the brain restarts with new settings) reconnects after 500 ms with the last session id', () => {
  const { conn, clock, statuses } = connect();
  FakeSocket.made[0].open();
  FakeSocket.made[0].receive(welcome('s-1'));
  assert.deepEqual(statuses.at(-1)[0], 'open');
  FakeSocket.made[0].close(1012, 'restarting with new settings');
  assert.deepEqual(statuses.at(-1), ['reconnecting', { inMs: 500, code: 1012 }]);
  assert.equal(conn.socket, null);
  advance(clock, 499);
  assert.equal(FakeSocket.made.length, 1);
  advance(clock, 1);
  assert.equal(FakeSocket.made.length, 2);
  FakeSocket.made[1].open();
  const [hello] = FakeSocket.made[1].sent;
  assert.deepEqual(
    { type: hello.type, v: hello.v, token: hello.token, session_id: hello.session_id },
    { type: 'hello', v: PROTOCOL_VERSION, token: 'test-token', session_id: 's-1' },
  );
  // The new brain session answers with its own id; the next drop starts the backoff from 500 ms again.
  FakeSocket.made[1].receive(welcome('s-2'));
  FakeSocket.made[1].close(1012);
  assert.deepEqual(statuses.at(-1), ['reconnecting', { inMs: 500, code: 1012 }]);
});

test('a close with 4401 is fatal: the page says why and never reconnects', () => {
  const { clock, statuses } = connect();
  FakeSocket.made[0].open();
  FakeSocket.made[0].close(4401, 'bad token');
  assert.deepEqual(statuses.at(-1), ['failed', `${FATAL_CLOSE_MESSAGES[4401]} (brain said: bad token)`]);
  advance(clock, RECONNECT_WINDOW_MS);
  assert.equal(FakeSocket.made.length, 1);
  assert.equal(statuses.filter(([status]) => status === 'reconnecting').length, 0);
});

test('retries back off to 5 s and end in failed once the next one would fall outside the 60 s window', () => {
  const { clock, statuses } = connect();
  const delays = [];
  for (;;) {
    FakeSocket.made.at(-1).close(1006);
    const [status, detail] = statuses.at(-1);
    if (status === 'failed') break;
    delays.push(detail.inMs);
    advance(clock, detail.inMs);
  }
  assert.deepEqual(delays.slice(0, 6), [500, 1000, 2000, 4000, 5000, 5000]);
  assert.ok(delays.reduce((sum, delay) => sum + delay, 0) <= RECONNECT_WINDOW_MS);
  assert.ok(clock.now + 5000 > RECONNECT_WINDOW_MS);
  assert.deepEqual(statuses.at(-1), ['failed', 'Lost the connection to the brain for 60 s. Check that the brain is running, then reload the page.']);
  const sockets = FakeSocket.made.length;
  advance(clock, 10_000);
  assert.equal(FakeSocket.made.length, sockets);
});
