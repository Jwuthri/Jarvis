import assert from 'node:assert/strict';
import { afterEach, mock, test } from 'node:test';

import { readFileSync } from 'node:fs';

import {
  App, insightCard, BLIND_CAMERA_NOTICE, CLOSE_SERVICE_RESTART, CONFIRM_ARM_MS, CONTROL_ACCESS, CONTROL_ACTION, CONTROL_BANNER_TEXT,
  COST_WARN_RATIO, DRY_RUN_BANNER_TEXT, HALT_AFTER_RESTART_REASON, SESSION_OPTION, SnapshotReason, TASK_NOTES_MAX,
  TOOL_NOTICE_MS, UNDO_FAILED_CODE, VOICE_UNAVAILABLE_CODE, backgroundAccessText, backgroundBannerText, costMeterTitle,
  formatCreated, usageView,
} from '../app.js';
import { Camera, CameraRefused } from '../camera.js';
import { ScreenShare, SnapshotFailed } from '../capture.js';
import { ResponsePlayer, float32ToPcm16le, pcm16leToFloat32 } from '../dsp.js';
import { FLAG_FIRST, FLAG_LAST, Kind, decodeFrame } from '../framing.js';

const WELCOME = {
  type: 'welcome',
  v: 1,
  session_id: 's-1',
  resumed: false,
  provider: 'fake',
  model: 'parrot',
  voice: 'none',
  audio: { in_rate: 24000, out_rate: 24000 },
  caps: { video: 'images', max_fps: 0.5 },
  sync: { confirms: [], questions: [], jobs: [], halted: false, pace: { screen_fps: 0, camera_fps: 0, heartbeat_s: 30 } },
};
const UI_KEYS = [
  'historyButton', 'historyDialog', 'historySearch', 'historyStatus', 'historyList', 'historyMore', 'historyTemporary',
  'newChat', 'attachPicture', 'imageFile', 'pictureDraft', 'pictureThumb', 'pictureLabel', 'removePicture',
  'pictureDialog', 'picturePreview', 'savePicture',
  'sessionHeading', 'sessionHint', 'copyTranscript', 'browserBanner', 'notice', 'badge', 'micLight', 'startButton', 'shareButton', 'sharingChip', 'haltButton',
  'resumeButton', 'transcriptPanel', 'transcript', 'toolStatus', 'starters', 'textForm', 'textInput', 'textSend', 'stats',
  'taskPanel', 'taskState', 'taskGoal', 'taskMeta', 'taskStop', 'taskNotes', 'taskResult',
  'confirmList', 'taskAccess', 'taskUndo', 'taskUndone',
  'cameraButton', 'cameraChip', 'cameraPreview', 'costMeter', 'controlBanner', 'wakeButton',
  'memoryButton', 'memoryPanel', 'memoryStatus', 'memoryList',
  'settingsButton', 'rolesLine', 'settingsPanel', 'settingsTitle', 'settingsFile', 'settingsPresets', 'settingsPresetNote',
  'settingsKeys', 'settingsRoles', 'settingsMore', 'settingsAccess', 'settingsLimits', 'settingsProblems',
  'settingsApplyNote', 'settingsCancel', 'settingsApply', 'settingsStatus',
  'taskCursor', 'approvals', 'approvalList', 'approvalRevoke', 'interruptButton',
];
// The settings panel builds its fields inside these elements, so they are fake nodes rather than plain objects.
const SETTINGS_NODE_KEYS = UI_KEYS.filter((key) => key.startsWith('settings'));
const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, ...new Array(20000).fill(1)]);
const pace = (screenFps) => ({ screen_fps: screenFps, camera_fps: 0, heartbeat_s: 30 });
const openShareFn = ScreenShare.open;
const openCameraFn = Camera.open;
const PROTOCOL = JSON.parse(readFileSync(new URL('../../protocol/jarvis.v1.json', import.meta.url)));
const SNAPSHOT_FAILED_REASONS = PROTOCOL.$defs['snapshot.failed'].properties.reason.enum;

/** Every snapshot.failed the app sent, after checking its reason is one of the protocol's codes. */
function failures(app) {
  const sent = app.conn.sent.filter((m) => m.type === 'snapshot.failed');
  for (const { reason } of sent) assert.ok(SNAPSHOT_FAILED_REASONS.includes(reason), `"${reason}" is not a snapshot.failed code`);
  return sent;
}

afterEach(() => {
  ScreenShare.open = openShareFn;
  Camera.open = openCameraFn;
  mock.timers.reset();
});

/** Just enough of a DOM element for the transcript and the cards: children, classes, dataset, text and clicks. */
class FakeNode {
  constructor() {
    this.className = '';
    this.dataset = {};
    this.childNodes = [];
    this.parent = null;
    this.hidden = false;
    this.disabled = false;
    this.listeners = new Map();
    const classes = new Set();
    this.classList = {
      toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
      remove: (name) => classes.delete(name),
      contains: (name) => classes.has(name),
    };
  }

  append(...nodes) {
    for (const node of nodes) {
      if (node instanceof FakeNode) node.parent = this;
      this.childNodes.push(node);
    }
  }

  addEventListener(type, listener) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  setAttribute(name, value) {
    (this.attributes ??= new Map()).set(name, String(value));
  }

  getAttribute(name) {
    return this.attributes?.get(name) ?? null;
  }

  /** Deliver an event to the listeners, as the browser would, even to a disabled button. */
  dispatch(type, event) {
    for (const listener of this.listeners.get(type) ?? []) listener(event);
  }

  /** The page must never move the focus to a card button; a call is recorded so a test can say so. */
  focus() {
    this.focused = true;
  }

  /** A person's click (detail 1) or Enter/Space press (detail 0); like a browser, a disabled button gets none. */
  click({ detail = 1 } = {}) {
    if (!this.disabled) this.dispatch('click', { isTrusted: true, detail });
  }

  replaceChildren(...nodes) {
    this.childNodes = [];
    this.append(...nodes);
  }

  remove() {
    this.parent.childNodes.splice(this.parent.childNodes.indexOf(this), 1);
  }

  get children() {
    return this.childNodes.filter((node) => node instanceof FakeNode);
  }

  get firstElementChild() {
    return this.children[0];
  }

  get textContent() {
    return this.childNodes.map((node) => (typeof node === 'string' ? node : node.textContent)).join('');
  }

  set textContent(value) {
    this.childNodes = value === '' ? [] : [String(value)];
  }

  set innerHTML(value) {
    throw new Error('the page must set text with textContent, never innerHTML');
  }

  querySelector(selector) {
    for (const child of this.children) {
      if (child.className.split(' ').includes(selector.slice(1))) return child;
      const found = child.querySelector(selector);
      if (found !== null) return found;
    }
    return null;
  }
}
globalThis.document = { createElement: () => new FakeNode() };

function fakeElement() {
  return {
    removeAttribute(name) { delete this[name]; },
    textContent: '', hidden: false, disabled: false, dataset: {}, classList: { toggle() {}, remove() {} }, addEventListener() {},
    set innerHTML(value) {
      throw new Error('the page must set text with textContent, never innerHTML');
    },
  };
}

/** A welcomed connection: JSON messages land in `sent`, binary frames in `socket.sent`. */
function fakeConnection({ open = true } = {}) {
  const socket = { readyState: 1, bufferedAmount: 0, sent: [], send(data) { this.sent.push(data); } };
  return {
    welcome: WELCOME,
    socket: open ? socket : null,
    sent: [],
    sendJson(message) {
      if (this.socket === null) return false;
      this.sent.push(message);
      return true;
    },
  };
}

function fakeShare({ snapshot = async () => ({ type: 'image/png', bytes: PNG, width: 3024, height: 1964 }) } = {}) {
  return {
    label: 'Editor', width: 1512, height: 982, stopped: false, polls: 0,
    stop() { this.stopped = true; },
    setPace() {},
    forceFrame() {},
    poll() { this.polls += 1; },
    snapshot,
  };
}

function makeApp({ live = false, share = null, open = true } = {}) {
  const ui = Object.fromEntries(UI_KEYS.map((key) => [key, fakeElement()]));
  ui.transcript = new FakeNode();
  ui.rolesLine = new FakeNode();
  ui.textInput = new FakeNode();
  ui.textInput.value = '';
  ui.taskNotes = new FakeNode();
  ui.confirmList = new FakeNode();
  ui.memoryList = new FakeNode();
  ui.historyList = new FakeNode();
  ui.historySearch = new FakeNode();
  ui.historySearch.value = '';
  ui.historyDialog = new FakeNode();
  for (const key of SETTINGS_NODE_KEYS) ui[key] = new FakeNode();
  ui.approvalList = new FakeNode();
  ui.transcriptPanel = { scrollHeight: 0, scrollTop: 0, clientHeight: 0 };
  const app = new App({ ui, url: 'ws://localhost:8791/v1/session', token: 't' });
  app.conn = fakeConnection({ open });
  app.link = 'open';
  app.liveRequested = live;
  app.share = share;
  return app;
}

test('End session while sharing sends live.stop before screen off, so the brain tells the model nothing', async () => {
  const share = fakeShare();
  const app = makeApp({ live: true, share });
  await app.stop();
  assert.deepEqual(app.conn.sent.map((m) => m.type), ['live.stop', 'media.state']);
  assert.equal(app.conn.sent[1].screen, 'off');
  assert.ok(share.stopped);
});

test('every welcome repeats the media state, and a resumed one the live.stop the brain may have missed', () => {
  // End session clicked while the socket was down: both messages were lost.
  const app = makeApp({ open: false });
  app.conn.socket = fakeConnection().socket;
  app.onWelcome({ ...WELCOME, resumed: true });
  assert.deepEqual(app.conn.sent, [
    { type: 'live.stop' },
    { type: 'media.state', mic: 'muted', screen: 'off', camera: 'off' },
  ]);

  const sharing = makeApp({ live: true, share: fakeShare() });
  sharing.onWelcome({ ...WELCOME, resumed: true });
  assert.deepEqual(sharing.conn.sent, [{ type: 'media.state', mic: 'on', screen: 'on', camera: 'off', w: 1512, h: 982, share: 'window' }]);

  const fresh = makeApp({ live: true });
  fresh.onWelcome(WELCOME);
  assert.deepEqual(fresh.conn.sent.map((m) => m.type), ['media.state', 'live.start']);
});

test('the mic chunk goes out before the screen change gate runs', () => {
  const share = fakeShare();
  const app = makeApp({ live: true, share });
  app.brain = { live: 'listening', halted: false };
  let sentBeforePoll = null;
  share.poll = () => {
    sentBeforePoll = app.conn.socket.sent.map((data) => decodeFrame(data).kind);
  };
  app.onMicChunk(new ArrayBuffer(960));
  clearTimeout(app.micLightTimer);
  assert.deepEqual(sentBeforePoll, [Kind.MIC]);
});

test('no mic chunk reaches the sender once End session is clicked, while the audio engine still closes', async () => {
  // Measured: mic audio that reached the brain after live.stop was reported as a backend failure.
  const app = makeApp({ live: true });
  app.brain = { live: 'listening', halted: false };
  app.onMicChunk(new ArrayBuffer(960));
  clearTimeout(app.micLightTimer);
  const micFrames = () => app.conn.socket.sent.filter((data) => decodeFrame(data).kind === Kind.MIC).length;
  assert.equal(micFrames(), 1);
  let finishClose;
  app.engine = { close: () => new Promise((resolve) => { finishClose = resolve; }) };
  const stopping = app.stop();
  app.onMicChunk(new ArrayBuffer(960)); // the worklet still delivers chunks until the context is closed
  finishClose();
  await stopping;
  app.onMicChunk(new ArrayBuffer(960));
  assert.equal(micFrames(), 1);
  assert.deepEqual(app.conn.sent.map((m) => m.type), ['live.stop', 'media.state']);
});

test('a screen rate of 0 drops queued frames and refuses frames that finish encoding later', () => {
  const app = makeApp({ live: true, share: fakeShare() });
  app.setPace(pace(0.5));
  assert.equal(app.offerScreenFrame(1, new Uint8Array(20000)), true);
  assert.ok(app.sender.queuedPieces > 0);
  app.setPace(pace(0));
  assert.equal(app.sender.queuedPieces, 0);
  assert.equal(app.offerScreenFrame(2, new Uint8Array(100)), false);
  assert.equal(app.sender.queuedPieces, 0);
});

test('a window picked after the connection failed for good is not kept', async () => {
  let pick;
  ScreenShare.open = () => new Promise((resolve) => {
    pick = resolve;
  });
  const app = makeApp({ live: true });
  const starting = app.startSharing();
  app.onLinkStatus('failed', 'Lost the connection to the brain for 60 s.');
  const share = fakeShare();
  pick(share);
  await starting;
  assert.ok(share.stopped);
  assert.equal(app.share, null);
  assert.equal(app.ui.sharingChip.hidden, true);
});

/** Send every queued image piece through the app's sender and return the decoded frames. */
function drain(app) {
  const socket = app.conn.socket;
  while (app.sender.queuedPieces > 0) app.sender.tick(socket, null);
  return socket.sent.map((data) => decodeFrame(data));
}

test('snapshot.request while sharing sends the snapshot as kind 5 pieces with the request id', async () => {
  const app = makeApp({ live: true, share: fakeShare() });
  await app.onSnapshotRequest({ type: 'snapshot.request', id: 9, source: 'screen' });
  const frames = drain(app);
  assert.ok(frames.length > 1);
  assert.ok(frames.every((f) => f.kind === Kind.SNAPSHOT && f.stream === 9));
  assert.equal(frames[0].flags, FLAG_FIRST);
  assert.equal(frames.at(-1).flags, FLAG_LAST);
  assert.ok(Buffer.concat(frames.map((f) => f.payload)).equals(Buffer.from(PNG)));
  assert.deepEqual(app.conn.sent, []);
});

test('snapshot.request that cannot be served gets snapshot.failed with a protocol code at once', async () => {
  const quiet = mock.method(console, 'info', () => {});
  const notSharing = makeApp({ live: true });
  await notSharing.onSnapshotRequest({ type: 'snapshot.request', id: 3, source: 'screen' });
  assert.deepEqual(failures(notSharing), [{ type: 'snapshot.failed', id: 3, reason: SnapshotReason.NOT_SHARING }]);

  const camera = makeApp({ live: true, share: fakeShare() });
  await camera.onSnapshotRequest({ type: 'snapshot.request', id: 4, source: 'camera' });
  assert.deepEqual(failures(camera), [{ type: 'snapshot.failed', id: 4, reason: SnapshotReason.CAPTURE_FAILED }]);

  const halted = makeApp({ live: true, share: fakeShare() });
  halted.brain = { live: 'listening', halted: true };
  await halted.onSnapshotRequest({ type: 'snapshot.request', id: 5, source: 'screen' });
  quiet.mock.restore();
  assert.deepEqual(failures(halted), [{ type: 'snapshot.failed', id: 5, reason: SnapshotReason.CAPTURE_FAILED }]);
  assert.equal(halted.sender.queuedPieces, 0);
});

test('a failed capture is reported as capture_failed; the details only go to the console', async () => {
  const empty = makeApp({ live: true, share: fakeShare({ snapshot: async () => { throw new SnapshotFailed('the shared window has not sent a picture yet'); } }) });
  const quiet = mock.method(console, 'error', () => {});
  const info = mock.method(console, 'info', () => {});
  await empty.onSnapshotRequest({ type: 'snapshot.request', id: 6, source: 'screen' });
  assert.deepEqual(failures(empty), [{ type: 'snapshot.failed', id: 6, reason: SnapshotReason.CAPTURE_FAILED }]);
  assert.ok(info.mock.calls.some((call) => String(call.arguments[0]).includes('has not sent a picture yet')));

  const broken = makeApp({ live: true, share: fakeShare({ snapshot: async () => { throw new DOMException('canvas lost', 'InvalidStateError'); } }) });
  await broken.onSnapshotRequest({ type: 'snapshot.request', id: 7, source: 'screen' });
  quiet.mock.restore();
  info.mock.restore();
  assert.deepEqual(failures(broken), [{ type: 'snapshot.failed', id: 7, reason: SnapshotReason.CAPTURE_FAILED }]);
  assert.equal(broken.sender.queuedPieces, 0);
});

test('snapshot.cancel drops a snapshot being sent, and one still encoding is never queued', async () => {
  const quiet = mock.method(console, 'info', () => {});
  const app = makeApp({ live: true, share: fakeShare() });
  await app.onSnapshotRequest({ type: 'snapshot.request', id: 20, source: 'screen' });
  app.sender.tick(app.conn.socket, null); // the first pieces are out
  app.onJson({ type: 'snapshot.cancel', id: 20 });
  assert.equal(app.sender.queuedPieces, 0);

  let finish;
  const slow = makeApp({ live: true, share: fakeShare({ snapshot: () => new Promise((resolve) => { finish = resolve; }) }) });
  const pending = slow.onSnapshotRequest({ type: 'snapshot.request', id: 21, source: 'screen' });
  slow.onJson({ type: 'snapshot.cancel', id: 21 });
  finish({ type: 'image/png', bytes: PNG, width: 10, height: 10 });
  await pending;
  quiet.mock.restore();
  assert.equal(slow.sender.queuedPieces, 0);
  assert.deepEqual(slow.conn.sent, []); // the brain already gave up on it
});

test('a snapshot finished after sharing stopped is not sent; after the socket changed it is dropped', async () => {
  let finish;
  const share = fakeShare({ snapshot: () => new Promise((resolve) => { finish = resolve; }) });
  const app = makeApp({ live: true, share });
  const pending = app.onSnapshotRequest({ type: 'snapshot.request', id: 8, source: 'screen' });
  app.stopSharing();
  finish({ type: 'image/png', bytes: PNG, width: 10, height: 10 });
  await pending;
  assert.equal(app.sender.queuedPieces, 0);
  assert.deepEqual(failures(app), [{ type: 'snapshot.failed', id: 8, reason: SnapshotReason.NOT_SHARING }]);

  const moved = makeApp({ live: true, share: fakeShare({ snapshot: () => new Promise((resolve) => { finish = resolve; }) }) });
  const quiet = mock.method(console, 'warn', () => {});
  const later = moved.onSnapshotRequest({ type: 'snapshot.request', id: 9, source: 'screen' });
  moved.conn.socket = fakeConnection().socket; // reconnected while encoding
  finish({ type: 'image/png', bytes: PNG, width: 10, height: 10 });
  await later;
  quiet.mock.restore();
  assert.equal(moved.sender.queuedPieces, 0);
  assert.deepEqual(moved.conn.sent, []);
});

test('stop sharing and STOP drop a partly sent snapshot and tell the brain it will not complete', async () => {
  const app = makeApp({ live: true, share: fakeShare() });
  await app.onSnapshotRequest({ type: 'snapshot.request', id: 11, source: 'screen' });
  app.sender.tick(app.conn.socket, null); // the first pieces are out
  app.stopSharing();
  assert.equal(app.sender.queuedPieces, 0);
  assert.deepEqual(failures(app), [{ type: 'snapshot.failed', id: 11, reason: SnapshotReason.NOT_SHARING }]);

  const halting = makeApp({ live: true, share: fakeShare() });
  await halting.onSnapshotRequest({ type: 'snapshot.request', id: 12, source: 'screen' });
  halting.halt('stop button');
  assert.equal(halting.sender.queuedPieces, 0);
  assert.deepEqual(halting.conn.sent.map((m) => m.type), ['halt', 'snapshot.failed']);
  assert.deepEqual(failures(halting), [{ type: 'snapshot.failed', id: 12, reason: SnapshotReason.CAPTURE_FAILED }]);

  const lost = makeApp({ live: true, share: fakeShare() });
  await lost.onSnapshotRequest({ type: 'snapshot.request', id: 13, source: 'screen' });
  lost.onSocketLost();
  assert.equal(lost.sender.queuedPieces, 0);
});

test('the tool status line shows a running look_closely and clears on ok or cancelled', () => {
  const app = makeApp({ live: true });
  const status = app.ui.toolStatus;
  app.onJson({ type: 'tool', call_id: 'c1', name: 'look_closely', phase: 'start', text: 'looking closely' });
  assert.equal(status.hidden, false);
  assert.equal(status.textContent, 'Looking closely...');
  app.onJson({ type: 'tool', call_id: 'c1', name: 'look_closely', phase: 'ok', text: 'read the screen' });
  assert.equal(status.hidden, true);
  assert.equal(status.textContent, '');
  app.onJson({ type: 'tool', call_id: 'c2', name: 'look_closely', phase: 'start', text: '' });
  app.onJson({ type: 'tool', call_id: 'c2', name: 'look_closely', phase: 'cancelled', text: 'cancelled' });
  assert.equal(status.hidden, true);
});

test('a tool error or refusal shows its text for a few seconds', () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  const app = makeApp({ live: true });
  const status = app.ui.toolStatus;
  app.onJson({ type: 'tool', call_id: 'c1', name: 'look_closely', phase: 'start', text: '' });
  app.onJson({ type: 'tool', call_id: 'c1', name: 'look_closely', phase: 'error', text: 'The snapshot timed out.' });
  assert.equal(status.hidden, false);
  assert.equal(status.textContent, 'The snapshot timed out.');
  assert.equal(status.dataset.kind, 'notice');
  mock.timers.tick(TOOL_NOTICE_MS - 1);
  assert.equal(status.hidden, false);
  mock.timers.tick(1);
  assert.equal(status.hidden, true);

  app.onJson({ type: 'tool', call_id: 'c2', name: 'look_closely', phase: 'denied', text: 'Nothing is shared.' });
  assert.equal(status.textContent, 'Nothing is shared.');
  // A new call replaces the notice at once, and the old notice's timer does not clear it.
  app.onJson({ type: 'tool', call_id: 'c3', name: 'look_closely', phase: 'start', text: '' });
  assert.equal(status.textContent, 'Looking closely...');
  mock.timers.tick(TOOL_NOTICE_MS);
  assert.equal(status.textContent, 'Looking closely...');
  app.onSocketLost();
  assert.equal(status.hidden, true);
});

/** The rendered line for a transcript key, as {text, mark, partial}. */
function line(app, role, turn) {
  const element = app.lines.get(`${app.transcriptSession}:${role}:${turn}`);
  const mark = element.querySelector('.cut-mark');
  return { text: element.querySelector('.text').textContent, mark: mark?.textContent ?? null, partial: element.classList.contains('partial') };
}

test('a cut reply shows the heard words with an interrupted mark, and the late full text does not replace it', () => {
  const app = makeApp({ live: true });
  app.transcriptSession = 's-1';
  app.onJson({ type: 'transcript', role: 'model', text: 'The value on line twelve is', final: false, turn: 5 });
  app.onJson({ type: 'transcript', role: 'model', text: 'The value on line', final: true, turn: 5, cut: true });
  assert.deepEqual(line(app, 'model', 5), { text: 'The value on line (interrupted)', mark: '(interrupted)', partial: false });

  const quiet = mock.method(console, 'info', () => {});
  app.onJson({ type: 'transcript', role: 'model', text: 'The value on line twelve is 0x3F9A.', final: true, turn: 5 });
  app.onJson({ type: 'transcript', role: 'model', text: 'The value on line twelve', final: false, turn: 5 });
  quiet.mock.restore();
  assert.deepEqual(line(app, 'model', 5), { text: 'The value on line (interrupted)', mark: '(interrupted)', partial: false });

  // The next turn is a new line and renders normally.
  app.onJson({ type: 'transcript', role: 'model', text: 'Sure.', final: true, turn: 6 });
  assert.deepEqual(line(app, 'model', 6), { text: 'Sure.', mark: null, partial: false });
});

test('replies cut before their first word are hidden, even when the full text came first', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'transcript', role: 'model', text: 'Here is a long answer.', final: true, turn: 2 });
  app.onJson({ type: 'transcript', role: 'model', text: '', final: true, turn: 2, cut: true });
  assert.equal(app.ui.transcript.children[0].hidden, true);
  assert.equal(app.ui.transcript.children.length, 1);

  app.onJson({ type: 'transcript', role: 'model', text: '', final: true, turn: 3, cut: true });
  assert.equal(app.ui.transcript.children[1].hidden, true);
  assert.equal(line(app, 'model', 3).text, '');
});

/** Whether the rendered line shows as being spoken, and its mark. */
function speaking(app, role, turn) {
  const element = app.lines.get(`${app.transcriptSession}:${role}:${turn}`);
  return { speaking: element.classList.contains('speaking'), mark: element.querySelector('.speaking-mark')?.textContent ?? null };
}

test('a model line not heard in full is shown as being spoken; its final renders as said', () => {
  // Measured: the brain sends the whole generated text before the user heard it, as not final.
  const app = makeApp({ live: true });
  app.onJson({ type: 'transcript', role: 'model', text: 'Let me take a closer look.', final: false, turn: 1 });
  assert.deepEqual(line(app, 'model', 1), { text: 'Let me take a closer look. (speaking)', mark: null, partial: true });
  assert.deepEqual(speaking(app, 'model', 1), { speaking: true, mark: '(speaking)' });

  app.onJson({ type: 'transcript', role: 'model', text: 'Let me take a closer look.', final: true, turn: 1 });
  assert.deepEqual(line(app, 'model', 1), { text: 'Let me take a closer look.', mark: null, partial: false });
  assert.deepEqual(speaking(app, 'model', 1), { speaking: false, mark: null });

  // The user's own partial words are not speech of Jarvis.
  app.onJson({ type: 'transcript', role: 'user', text: 'what is', final: false, turn: 2 });
  assert.deepEqual(speaking(app, 'user', 2), { speaking: false, mark: null });
});

test('a model line being spoken that is cut keeps only the heard words', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'transcript', role: 'model', text: 'A lighthouse keeper named Rowan kept the lamp steady.', final: false, turn: 4 });
  app.onJson({ type: 'transcript', role: 'model', text: 'A', final: true, turn: 4, cut: true });
  assert.deepEqual(line(app, 'model', 4), { text: 'A (interrupted)', mark: '(interrupted)', partial: false });
  assert.deepEqual(speaking(app, 'model', 4), { speaking: false, mark: null });
});

/** An audio engine whose player is a real ResponsePlayer, driven the way player-worklet.js drives it. */
function playerEngine(app) {
  const player = new ResponsePlayer({ inRate: 24000, outRate: 48000, prebufferMs: 80 });
  const engine = {
    outputLatencyMs: 0,
    player,
    toPlayer(msg) {
      if (msg.type === 'begin') player.begin(msg.response);
      else if (msg.type === 'chunk') player.write(msg.response, pcm16leToFloat32(msg.pcm));
      else if (msg.type === 'end') player.end(msg.response);
      else if (msg.type === 'flush') app.onWorkletMessage('player', { type: 'flushed', ...player.flush(msg.response, msg.latencyMs), reply: msg.reply });
    },
    render(quanta) {
      for (let q = 0; q < quanta; q++) player.render(new Float32Array(128), (event) => app.onWorkletMessage('player', event));
    },
  };
  return engine;
}

/** One response of `samples` samples at 24 kHz, as the brain sends it: audio.begin, kind-4 frames, audio.end. */
function voiceResponse(app, response, samples) {
  app.onJson({ type: 'audio.begin', response });
  const pcm = new Uint8Array(float32ToPcm16le(new Float32Array(samples).fill(0.25)));
  for (let offset = 0; offset < pcm.length; offset += 960) app.onFrame({ kind: Kind.VOICE, stream: response, payload: pcm.subarray(offset, offset + 960) });
  app.onJson({ type: 'audio.end', response, total_samples: samples });
}

const playbacks = (app) => app.conn.sent.filter((m) => m.type === 'playback').map((m) => [m.response, m.state, m.played_ms]);

test('an answer that arrives while the preamble still plays queues behind it and plays after it', () => {
  // Measured: the look's answer (response 2) arrives about 1 s after the call, during the preamble.
  const app = makeApp({ live: true });
  app.engine = playerEngine(app);
  voiceResponse(app, 1, 24000); // 1 s of preamble
  app.engine.render(150); // 0.4 s played
  voiceResponse(app, 2, 12000); // the answer, 0.5 s
  assert.deepEqual(playbacks(app), []);
  app.engine.render(500); // past both
  assert.deepEqual(playbacks(app), [[1, 'done', 1000], [2, 'done', 500]]);
});

test('flushing the queued answer and then the preamble reports what was heard of each', () => {
  const app = makeApp({ live: true });
  app.engine = playerEngine(app);
  voiceResponse(app, 1, 24000);
  app.engine.render(150); // 400 ms of the preamble played
  voiceResponse(app, 2, 12000);
  // The brain flushes the newest response first, so the player is emptied at once, then asks for the older one.
  app.onJson({ type: 'audio.flush', response: 2 });
  app.onJson({ type: 'audio.flush', response: 1 });
  assert.deepEqual(playbacks(app), [[2, 'flushed', 0], [1, 'flushed', 400]]);
  app.engine.render(400);
  assert.deepEqual(playbacks(app), [[2, 'flushed', 0], [1, 'flushed', 400]]); // nothing plays afterwards
});

test('playback reports carry the output latency, so the brain knows how long Jarvis still sounds', () => {
  const app = makeApp({ live: true });
  app.engine = playerEngine(app);
  app.engine.outputLatencyMs = 45;
  voiceResponse(app, 1, 12000);
  app.engine.render(300);
  voiceResponse(app, 2, 24000);
  app.engine.render(100);
  app.onJson({ type: 'audio.flush', response: 2 });
  app.engine.outputLatencyMs = 5000; // a bogus value is capped at 1 s, the protocol's maximum
  voiceResponse(app, 3, 2400);
  app.engine.render(100);
  const sent = app.conn.sent.filter((m) => m.type === 'playback').map((m) => [m.response, m.state, m.latency_ms]);
  assert.deepEqual(sent, [[1, 'done', 45], [2, 'flushed', 45], [3, 'done', 1000]]);
});

test('a playback report has a whole number of milliseconds as its latency, or none when the browser gives none', () => {
  const app = makeApp({ live: true });
  app.engine = playerEngine(app);
  app.engine.outputLatencyMs = 23.6;
  voiceResponse(app, 1, 2400);
  app.engine.render(100);
  app.engine.outputLatencyMs = NaN;
  voiceResponse(app, 2, 2400);
  app.engine.render(100);
  const [first, second] = app.conn.sent.filter((m) => m.type === 'playback');
  assert.equal(first.latency_ms, 24);
  assert.equal('latency_ms' in second, false);
  assert.equal(second.state, 'done');
});

/** Rebuild the audio engine the way a click after a hidden tab does, with the old player's last stats report. */
async function restartAudio(app, player) {
  app.onWorkletMessage('player', { type: 'stats', underruns: 0, bufferedMs: 0, playing: player.position() });
  app.engine.close = async () => {};
  app.needsAudioRestart = true;
  app.stream = { getAudioTracks: () => [{ readyState: 'live' }], getTracks: () => [] };
  app.createEngine = async () => playerEngine(app);
  const contextFn = globalThis.AudioContext;
  globalThis.AudioContext = class { async close() {} };
  try {
    await app.restartAudioIfNeeded();
  } finally {
    globalThis.AudioContext = contextFn;
  }
}

test('an audio restart reports every dropped response oldest first: the preamble where it stopped, the queued answer at 0', async () => {
  const app = makeApp({ live: true });
  app.engine = playerEngine(app);
  const player = app.engine.player;
  voiceResponse(app, 1, 48000); // 2 s of preamble
  app.engine.render(375); // 1 s played
  voiceResponse(app, 2, 24000); // the answer, queued behind it
  await restartAudio(app, player);
  assert.deepEqual(playbacks(app), [[1, 'flushed', 1000], [2, 'flushed', 0]]);
  // Late audio of the dropped responses is not played by the new engine.
  assert.equal(app.isFlushed(2), true);
});

test('an audio restart does not report a response the old player had finished', async () => {
  const app = makeApp({ live: true });
  app.engine = playerEngine(app);
  const player = app.engine.player;
  voiceResponse(app, 1, 12000); // 0.5 s of preamble
  voiceResponse(app, 2, 24000);
  app.engine.render(375); // the preamble and 0.5 s of the answer
  await restartAudio(app, player);
  assert.deepEqual(playbacks(app), [[1, 'done', 500], [2, 'flushed', 500]]);
});

/** Run Start with the browser's audio parts replaced, the way a click on the Start button does. */
async function clickStart(app) {
  const contextFn = globalThis.AudioContext;
  globalThis.AudioContext = class { async close() {} };
  Object.defineProperty(globalThis.navigator, 'mediaDevices', {
    configurable: true,
    value: { getUserMedia: async () => ({ getAudioTracks: () => [{ readyState: 'live', enabled: true }], getTracks: () => [] }) },
  });
  app.createEngine = async () => playerEngine(app);
  try {
    await app.start();
  } finally {
    globalThis.AudioContext = contextFn;
    delete globalThis.navigator.mediaDevices;
  }
}

test('STOP while the microphone prompt is open cancels Start, even after a late grant', async () => {
  const app = makeApp();
  const pending = clickStart(app);
  assert.equal(app.starting, true);
  app.halt('stop button');
  await pending;
  assert.deepEqual(app.conn.sent.map((m) => m.type), ['halt']);
  assert.equal(app.halted, true);
  assert.equal(app.starting, false);
  assert.equal(app.liveRequested, false);
  assert.equal(app.stream, null);
  assert.equal(app.engine, null);
});

test('Start lifts a STOP pressed before the live run: resume goes out before live.start', async () => {
  const app = makeApp();
  app.halt('stop button');
  assert.equal(app.ui.badge.textContent, 'stopped: press Resume');
  await clickStart(app);
  const types = app.conn.sent.map((m) => m.type);
  assert.deepEqual(types.filter((type) => type !== 'media.state'), ['halt', 'resume', 'live.start']);
  assert.equal(app.haltRequested, false);
  app.onJson({ type: 'state', live: 'listening', worker: 'idle', halted: false });
  assert.equal(app.halted, false);
  assert.equal(app.ui.badge.textContent, 'listening');
});

test('a voice that cannot run ends the live request: the mic is released and the reason is shown', async () => {
  const app = makeApp();
  await clickStart(app);
  assert.equal(app.liveRequested, true);
  let engineClosed = false;
  app.engine.close = async () => { engineClosed = true; };
  const reason = 'Voice is unavailable: the openai package is not installed: pip install openai==3.42.1';
  app.onJson({ type: 'error', code: VOICE_UNAVAILABLE_CODE, message: reason, fatal: false });
  assert.equal(app.liveRequested, false);
  assert.equal(app.stream, null);
  assert.equal(app.ui.notice.textContent, reason);
  await Promise.resolve();
  assert.equal(engineClosed, true);
  // A later welcome does not ask for the live run again.
  app.conn.sent = [];
  app.onWelcome(WELCOME);
  assert.ok(!app.conn.sent.some((m) => m.type === 'live.start'));
});

test('Start without a STOP before it sends no resume', async () => {
  const app = makeApp();
  await clickStart(app);
  assert.ok(!app.conn.sent.some((m) => m.type === 'resume'));
});

test('a failed audio context leaves Start available for another attempt', async () => {
  const app = makeApp();
  const original = globalThis.AudioContext;
  globalThis.AudioContext = class { constructor() { throw new Error('audio not available'); } };
  try {
    await app.start();
    assert.equal(app.starting, false);
    assert.equal(app.ui.startButton.disabled, false);
    assert.match(app.ui.notice.textContent, /audio not available/);
    assert.equal(app.conn.sent.length, 0);
  } finally {
    globalThis.AudioContext = original;
  }
});

test('a local draft survives startup and is sent only after the session is ready', () => {
  const app = makeApp();
  app.insertDraft('plan my day');
  app.insertDraft('another idea');
  assert.equal(app.ui.starters.disabled, true);
  app.sendText();
  app.liveRequested = true;
  app.onJson({ type: 'state', live: 'connecting', worker: 'idle', halted: false });
  app.sendText();
  assert.equal(app.ui.textInput.value, 'plan my day');
  assert.equal(app.ui.textSend.disabled, true);
  assert.equal(app.conn.sent.length, 0);
  app.onJson({ type: 'state', live: 'listening', worker: 'idle', halted: false });
  assert.equal(app.ui.textSend.disabled, false);
  assert.equal(app.conn.sent.length, 0);
  app.sendText();
  assert.deepEqual(app.conn.sent, [{ type: 'text', text: 'plan my day' }]);
  assert.equal(app.ui.textSend.disabled, true);
});

test('a picture joins its question and a draft is kept for a voice without images', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'state', live: 'listening', worker: 'idle', halted: false });
  app.picture = '/9j/2Q==';
  app.conn.welcome = { ...WELCOME, caps: { video: 'none', max_fps: 0 } };
  app.sendText();
  assert.equal(app.conn.sent.length, 0);
  app.conn.welcome = WELCOME;
  app.renderComposer();
  assert.equal(app.ui.textSend.disabled, false);
  app.sendText();
  assert.deepEqual(app.conn.sent, [{ type: 'text', text: 'What’s in this image?', image: '/9j/2Q==' }]);
  assert.equal(app.picture, null);
  assert.equal(app.ui.transcript.querySelector('.chat-image').firstElementChild.src, 'data:image/jpeg;base64,/9j/2Q==');
});

test('a delayed partial transcript cannot overwrite the completed message', () => {
  const app = makeApp();
  const msg = { type: 'transcript', text: 'All done', role: 'model', final: true, turn: 1 };
  app.onJson(msg);
  app.onJson({ ...msg, text: 'All', final: false });
  assert.equal(app.ui.transcript.querySelector('.text').textContent, 'All done');
});

test('only completed screenshot messages can show pictures, with a bounded history', () => {
  const app = makeApp();
  const msg = { type: 'transcript', text: 'Capture', role: 'model', final: true, image: '/9j/2Q==' };
  app.onJson({ ...msg, turn: 1, final: false });
  app.onJson({ ...msg, turn: 2, cut: true });
  app.onJson({ ...msg, turn: 3, image: 'https://example.org/private.jpg' });
  assert.equal(app.ui.transcript.querySelector('.chat-image'), null);
  for (let turn = 4; turn < 20; turn++) app.onJson({ ...msg, turn });
  assert.equal(app.lines.size, 19);
  assert.equal(app.ui.transcript.children.filter((line) => line.querySelector('.chat-image')).length, 12);
});

test('New chat requires confirmation, clears local data and skips memory in the next live run', async () => {
  const app = makeApp({ live: true });
  app.showTranscript('k', 'typed', 'first message', { final: true });
  app.picture = '/9j/2Q==';
  app.ui.textInput.value = 'unsent';
  let reset = false;
  app.conn.newSession = () => { reset = true; };
  const old = globalThis.window;
  try {
    globalThis.window = { confirm: () => false };
    await app.newChat();
    assert.equal(app.lines.size, 1);
    globalThis.window.confirm = () => true;
    await app.newChat();
    assert.equal(reset, true);
    assert.equal(app.ui.transcript.children.length, 0);
    assert.equal(app.lines.size, 0);
    assert.equal(app.picture, null);
    assert.equal(app.ui.textInput.value, '');
    assert.equal(app.liveRequested, false);
    app.sendLiveStart();
    assert.deepEqual(app.conn.sent.at(-1), { type: 'live.start', fresh: true });
  } finally {
    globalThis.window = old;
  }
});

test('typed text while stopped is not sent, stays in the field, and the notice names Resume', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'state', live: 'listening', worker: 'idle', halted: false });
  app.halt('stop button');
  app.ui.textInput.value = 'what do you see';
  app.sendText();
  assert.ok(!app.conn.sent.some((m) => m.type === 'text'));
  assert.equal(app.ui.textInput.value, 'what do you see');
  assert.match(app.ui.notice.textContent, /Press Resume/);
  app.resume();
  assert.equal(app.ui.notice.hidden, true);
  app.sendText();
  assert.deepEqual(app.conn.sent.filter((m) => m.type === 'text'), [{ type: 'text', text: 'what do you see' }]);
});

test('copy uses only the visible transcript, including interruptions and the latest partial', async () => {
  const app = makeApp({ live: true });
  mock.timers.enable({ apis: ['setTimeout'] });
  let copied;
  Object.defineProperty(globalThis.navigator, 'clipboard', {
    configurable: true, value: { writeText: async (text) => { copied = text; } },
  });
  try {
    app.showTranscript('a', 'typed', 'hello', { final: true });
    for (const id of ['f1', 'f2', 'f3', 'f4']) app.showTranscript(id, 'user', 'Can you', { final: true });
    app.showTranscript('empty', 'model', '', { final: true, cut: true });
    app.showTranscript('b', 'model', 'draft', { final: false });
    app.showTranscript('b', 'model', 'hi', { final: true, cut: true });
    await app.copyConversation();
    assert.equal(copied, 'You: hello\n\nYou: Can you\n\nJarvis: hi (interrupted)');
    assert.equal(app.ui.copyTranscript.textContent, 'Copied');
    mock.timers.tick(1600);
    assert.equal(app.ui.copyTranscript.textContent, 'Copy conversation');
  } finally {
    delete globalThis.navigator.clipboard;
  }
});

test('a finished user line without words shows "(no words heard)"; a partial empty one and a worded one do not', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'transcript', role: 'user', text: '', final: false, turn: 3 });
  const line = app.ui.transcript.childNodes[0];
  assert.equal(line.querySelector('.empty-mark'), null);
  app.onJson({ type: 'transcript', role: 'user', text: ' ', final: true, turn: 3 });
  assert.equal(line.querySelector('.empty-mark').textContent, '(no words heard)');
  app.onJson({ type: 'transcript', role: 'user', text: 'What do you see?', final: true, turn: 4 });
  assert.equal(app.ui.transcript.childNodes[1].querySelector('.empty-mark'), null);
  assert.equal(app.ui.transcript.childNodes[1].querySelector('.text').textContent, 'What do you see?');
});

// ---- background job panel ----

const TASK_PHASES = PROTOCOL.$defs.task.properties.phase.enum;
const task = (phase, text, { jobId = 'job-1', cost = 0, ...extra } = {}) => {
  assert.ok(TASK_PHASES.includes(phase), `"${phase}" is not a task phase`);
  for (const field of Object.keys(extra)) assert.ok(['access', 'undo', 'dry_run', 'app'].includes(field), `"${field}" is not a task field`);
  return { type: 'task', job_id: jobId, phase, text, cost_usd: cost, ...extra };
};

/** What the panel shows, read from its elements. */
function panel(app) {
  const ui = app.ui;
  return {
    hidden: ui.taskPanel.hidden,
    state: ui.taskState.textContent,
    goal: ui.taskGoal.textContent,
    meta: ui.taskMeta.textContent,
    notes: ui.taskNotes.hidden ? [] : ui.taskNotes.children.map((item) => item.textContent),
    result: ui.taskResult.hidden ? null : ui.taskResult.textContent,
    stop: ui.taskStop.hidden ? null : { text: ui.taskStop.textContent, disabled: ui.taskStop.disabled },
  };
}

/** An app whose panel clock and ticks are mocked, so no interval outlives the test. */
function taskApp(options) {
  mock.timers.enable({ apis: ['setInterval', 'Date'] });
  return makeApp(options);
}

test('the task panel is hidden until the first job, then shows the goal, a ticking elapsed time and Stop job', () => {
  const app = taskApp({ live: true });
  app.render();
  assert.equal(app.ui.taskPanel.hidden, true);
  app.onJson(task('started', 'Find where the frame pacing is decided'));
  assert.deepEqual(panel(app), {
    hidden: false, state: 'Working', goal: 'Find where the frame pacing is decided', meta: 'job-1 · 0 s · est. $0.00',
    notes: [], result: null, stop: { text: 'Stop job', disabled: false },
  });
  assert.equal(app.ui.taskState.dataset.state, 'running');
  mock.timers.tick(12_000);
  assert.equal(panel(app).meta, 'job-1 · 12 s · est. $0.00');
});

test('the panel keeps the newest notes and the latest cost estimate', () => {
  const app = taskApp({ live: true });
  app.onJson(task('started', 'Explain the pacing'));
  for (let n = 1; n <= TASK_NOTES_MAX + 2; n++) app.onJson(task('note', `read brain/jarvis/file${n}.py lines 1-400`, { cost: n / 100 }));
  assert.deepEqual(panel(app).notes, [3, 4, 5, 6, 7].map((n) => `read brain/jarvis/file${n}.py lines 1-400`));
  assert.equal(panel(app).meta, 'job-1 · 0 s · est. $0.07');
});

test('a done job shows its summary and freezes the elapsed time; failed shows the reason; stopped shows neither', () => {
  const app = taskApp({ live: true });
  app.onJson(task('started', 'Explain the pacing'));
  app.onJson(task('note', 'search "pace" in brain/'));
  mock.timers.tick(42_000);
  app.onJson(task('done', 'The pacing is decided in brain/jarvis/session.py.', { cost: 0.12 }));
  assert.deepEqual(panel(app), {
    hidden: false, state: 'Done', goal: 'Explain the pacing', meta: 'job-1 · 42 s · est. $0.12',
    notes: ['search "pace" in brain/'], result: 'The pacing is decided in brain/jarvis/session.py.', stop: null,
  });
  assert.equal(app.ui.taskResult.dataset.state, 'done');
  mock.timers.tick(10_000);
  assert.equal(panel(app).meta, 'job-1 · 42 s · est. $0.12');
  assert.equal(app.tasks.timer, null);

  app.onJson(task('started', 'Read the config', { jobId: 'job-2' }));
  assert.deepEqual(panel(app).notes, []);
  assert.equal(panel(app).result, null);
  app.onJson(task('failed', 'the worker hit its 40 turn limit', { jobId: 'job-2' }));
  assert.equal(panel(app).state, 'Failed');
  assert.equal(panel(app).result, 'the worker hit its 40 turn limit');

  app.onJson(task('started', 'Read the logs', { jobId: 'job-3' }));
  app.onJson(task('stopped', '', { jobId: 'job-3' }));
  assert.equal(panel(app).state, 'Stopped');
  assert.equal(panel(app).result, null);
  assert.equal(panel(app).stop, null);
});

test('Stop job sends task.stop for the running job and waits for the brain to say it stopped', () => {
  const app = taskApp({ live: true });
  app.stopJob(); // no job: nothing to stop
  assert.deepEqual(app.conn.sent, []);
  app.onJson(task('started', 'Explain the pacing', { jobId: 'job-4' }));
  app.stopJob();
  const sent = app.conn.sent.filter((m) => m.type === 'task.stop');
  assert.deepEqual(sent, [{ type: 'task.stop', job_id: 'job-4' }]);
  for (const field of PROTOCOL.$defs['task.stop'].required) assert.ok(field in sent[0], `task.stop lacks ${field}`);
  assert.deepEqual(panel(app).stop, { text: 'Stopping...', disabled: true });
  assert.equal(panel(app).state, 'Working');
  app.onJson(task('stopped', '', { jobId: 'job-4' }));
  assert.equal(panel(app).state, 'Stopped');
  assert.equal(panel(app).stop, null);
  app.stopJob(); // the job ended: nothing more goes out
  assert.equal(app.conn.sent.filter((m) => m.type === 'task.stop').length, 1);
});

test('Stop job without a connection says so and is disabled until the link is back', () => {
  const app = taskApp({ live: true, open: false });
  app.onJson(task('started', 'Explain the pacing'));
  app.stopJob();
  assert.match(app.ui.notice.textContent, /the job was not stopped/);
  assert.deepEqual(panel(app).stop, { text: 'Stop job', disabled: false });
  app.onLinkStatus('reconnecting');
  assert.deepEqual(panel(app).stop, { text: 'Stop job', disabled: true });
});

test('after a reconnect the panel is drawn from welcome.sync.jobs, and an empty list hides it', () => {
  const app = taskApp({ live: true });
  const sync = (jobs) => app.onWelcome({ ...WELCOME, resumed: true, sync: { ...WELCOME.sync, jobs } });
  sync([{ job_id: 'job-3', state: 'running', elapsed_s: 42.5, goal: 'Explain the pacing', notes: ['read a.py lines 1-400'], cost_usd: 0.05 }]);
  assert.deepEqual(panel(app), {
    hidden: false, state: 'Working', goal: 'Explain the pacing', meta: 'job-3 · 42 s · est. $0.05',
    notes: ['read a.py lines 1-400'], result: null, stop: { text: 'Stop job', disabled: false },
  });
  mock.timers.tick(3_000);
  assert.equal(panel(app).meta, 'job-3 · 45 s · est. $0.05');
  // A note sent after the welcome continues the synced job.
  app.onJson(task('note', 'read b.py lines 1-400', { jobId: 'job-3', cost: 0.06 }));
  assert.deepEqual(panel(app).notes, ['read a.py lines 1-400', 'read b.py lines 1-400']);

  sync([{ job_id: 'job-3', state: 'done', elapsed_s: 61, goal: 'Explain the pacing', notes: [], summary: 'It is in session.py.', cost_usd: 0.2 }]);
  assert.equal(panel(app).state, 'Done');
  assert.equal(panel(app).result, 'It is in session.py.');
  assert.equal(panel(app).meta, 'job-3 · 61 s · est. $0.20');
  assert.equal(app.tasks.timer, null);

  sync([{ job_id: 'job-4', state: 'failed', elapsed_s: 5, goal: 'Read the config', reason: 'the model call failed twice' }]);
  assert.deepEqual(panel(app), {
    hidden: false, state: 'Failed', goal: 'Read the config', meta: 'job-4 · 5 s',
    notes: [], result: 'the model call failed twice', stop: null,
  });

  sync([]);
  assert.equal(app.ui.taskPanel.hidden, true);
});

test('a synced entry without goal or notes keeps what the page already had for the same job only', () => {
  const app = taskApp({ live: true });
  app.onJson(task('started', 'Explain the pacing', { jobId: 'job-5' }));
  app.onJson(task('note', 'list brain/', { jobId: 'job-5' }));
  app.onWelcome({ ...WELCOME, resumed: true, sync: { ...WELCOME.sync, jobs: [{ job_id: 'job-5', state: 'running', elapsed_s: 9 }] } });
  assert.equal(panel(app).goal, 'Explain the pacing');
  assert.deepEqual(panel(app).notes, ['list brain/']);
  assert.equal(panel(app).meta, 'job-5 · 9 s · est. $0.00');

  app.onWelcome({ ...WELCOME, resumed: true, sync: { ...WELCOME.sync, jobs: [{ job_id: 'job-6', state: 'running', elapsed_s: 1 }] } });
  assert.deepEqual(panel(app), {
    hidden: false, state: 'Working', goal: '', meta: 'job-6 · 1 s', notes: [], result: null, stop: { text: 'Stop job', disabled: false },
  });
});

test('goal, notes and results with markup are shown as literal text', () => {
  const app = taskApp({ live: true });
  const markup = '<img src=x onerror="alert(1)"><b>bold</b>';
  app.onJson(task('started', markup));
  app.onJson(task('note', `read ${markup}`));
  app.onJson(task('done', `found ${markup}`));
  const view = panel(app);
  assert.equal(view.goal, markup);
  assert.deepEqual(view.notes, [`read ${markup}`]);
  assert.equal(view.result, `found ${markup}`);
  // Each note is one text-only item: the markup made no elements.
  assert.ok(app.ui.taskNotes.children.every((item) => item.children.length === 0));
});

test('task messages for another job, out of order, after the end, or of an unknown phase change nothing', () => {
  const app = taskApp({ live: true });
  const errors = mock.method(console, 'error', () => {});
  const info = mock.method(console, 'info', () => {});
  app.render();
  app.onJson(task('note', 'read a.py', { jobId: 'job-9' })); // no job shown yet
  assert.equal(app.ui.taskPanel.hidden, true);
  app.onJson(task('started', 'Explain the pacing', { jobId: 'job-1' }));
  app.onJson(task('note', 'read a.py', { jobId: 'job-9' }));
  app.onJson(task('waiting', 'needs a confirmation', { jobId: 'job-1' })); // a running job does not wait again
  app.onJson({ type: 'task', job_id: 'job-1', phase: 'paused', text: '', cost_usd: 0 });
  app.onJson(task('done', 'It is in session.py.', { jobId: 'job-1' }));
  app.onJson(task('failed', 'late', { jobId: 'job-1' }));
  app.onJson(task('note', 'late note', { jobId: 'job-1' }));
  errors.mock.restore();
  info.mock.restore();
  assert.equal(errors.mock.callCount(), 5);
  assert.equal(info.mock.callCount(), 1);
  assert.deepEqual([panel(app).state, panel(app).result, panel(app).notes], ['Done', 'It is in session.py.', []]);
});

test('STOP leaves the job to the brain: the panel ends only on the brain\'s stopped message', () => {
  const app = taskApp({ live: true });
  app.onJson(task('started', 'Explain the pacing'));
  app.halt('stop button');
  assert.ok(!app.conn.sent.some((m) => m.type === 'task.stop'));
  assert.equal(panel(app).state, 'Working');
  app.onJson(task('stopped', '', { jobId: 'job-1' }));
  assert.equal(panel(app).state, 'Stopped');
});

test('the task tools have their own status line text', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'tool', call_id: 'c1', name: 'run_task', phase: 'start', text: '' });
  assert.equal(app.ui.toolStatus.textContent, 'Starting a job...');
  app.onJson({ type: 'tool', call_id: 'c1', name: 'run_task', phase: 'ok', text: '' });
  assert.equal(app.ui.toolStatus.hidden, true);
});

test('index.html has every element main.js looks up', () => {
  const main = readFileSync(new URL('../main.js', import.meta.url), 'utf8');
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const ids = [...main.matchAll(/getElementById\('([^']+)'\)/g)].map((match) => match[1]);
  assert.ok(ids.includes('task-panel') && ids.includes('task-stop'));
  for (const id of ids) assert.ok(html.includes(`id="${id}"`), `index.html has no element with id "${id}"`);
});

// ---- confirmation cards ----

const QUESTION = 'Allow Jarvis to change files in /Users/me/proj and run commands there? Goal: rename the config file';
const CONFIRM_REPLY = PROTOCOL.$defs['confirm.reply'];

/** A confirm.request with every field the protocol requires. */
function confirmRequest(confirmId, { question = QUESTION, expiresMs = 60_000 } = {}) {
  const message = {
    type: 'confirm.request', confirm_id: confirmId, job_id: 'job-4', action: 'worker.write', detail: '/Users/me/proj',
    question, tier: 'click', expires_ms: expiresMs,
  };
  for (const field of PROTOCOL.$defs['confirm.request'].required) assert.ok(field in message, `confirm.request lacks ${field}`);
  return message;
}

/** An app whose card clocks are mocked, so no timer outlives the test. */
function confirmApp(options) {
  mock.timers.enable({ apis: ['setInterval', 'setTimeout', 'Date'] });
  return makeApp(options);
}

/** Every card on the page, read from its elements; allow and deny say whether the button can be pressed. */
function cards(app) {
  return app.ui.confirmList.children.map((card) => ({
    question: card.querySelector('.confirm-question').textContent,
    status: card.querySelector('.confirm-status').textContent,
    allow: !card.querySelector('.confirm-allow').disabled,
    deny: !card.querySelector('.confirm-deny').disabled,
  }));
}

const button = (app, which, index = 0) => app.ui.confirmList.children[index].querySelector(`.confirm-${which}`);

/** The confirm.reply messages sent, after checking each against the protocol. */
function replies(app) {
  const sent = app.conn.sent.filter((m) => m.type === 'confirm.reply');
  for (const reply of sent) {
    for (const field of CONFIRM_REPLY.required) assert.ok(field in reply, `confirm.reply lacks ${field}`);
    assert.ok(CONFIRM_REPLY.properties.via.enum.includes(reply.via), `"${reply.via}" is not a confirm.reply via`);
  }
  return sent;
}

test('the per-second countdown of a card is not announced by a screen reader', () => {
  const app = confirmApp({ live: true });
  app.render();
  app.onJson(confirmRequest('c-1'));
  const card = app.ui.confirmList.children[0];
  assert.equal(card.querySelector('.confirm-status').getAttribute('aria-live'), 'off');
  assert.equal(card.querySelector('.confirm-question').getAttribute('aria-live'), null);
});

test('a confirm.request draws a card with the question and a countdown; Allow is pressable after a second', () => {
  const app = confirmApp({ live: true });
  app.render();
  assert.equal(app.ui.confirmList.hidden, true);
  app.onJson(confirmRequest('c-1'));
  assert.equal(app.ui.confirmList.hidden, false);
  assert.deepEqual(cards(app), [{ question: QUESTION, status: '60 s left', allow: false, deny: true }]);
  mock.timers.tick(CONFIRM_ARM_MS - 1);
  assert.equal(cards(app)[0].allow, false);
  mock.timers.tick(1);
  assert.equal(cards(app)[0].allow, true);
  mock.timers.tick(9_000);
  assert.equal(cards(app)[0].status, '50 s left');

  button(app, 'allow').click();
  assert.deepEqual(replies(app), [{ type: 'confirm.reply', confirm_id: 'c-1', yes: true, via: 'click' }]);
  assert.deepEqual(cards(app), [{ question: QUESTION, status: 'Allowed: starting...', allow: false, deny: false }]);
  button(app, 'allow').dispatch('click', { isTrusted: true, detail: 1 }); // an answered card takes no second answer
  assert.equal(replies(app).length, 1);

  app.onJson({ type: 'confirm.closed', confirm_id: 'c-1', outcome: 'yes', by: 'click' });
  assert.deepEqual(cards(app), []);
  assert.equal(app.ui.confirmList.hidden, true);
  assert.equal(app.confirms.timer, null);
});

test('Deny answers no; Enter or Space answers with via key; a scripted click or an early Allow answers nothing', () => {
  const app = confirmApp({ live: true });
  app.onJson(confirmRequest('c-2'));
  button(app, 'allow').dispatch('click', { isTrusted: true, detail: 1 }); // before the card is armed
  mock.timers.tick(CONFIRM_ARM_MS);
  button(app, 'allow').dispatch('click', { isTrusted: false, detail: 1 }); // HTMLElement.click() from a script
  assert.deepEqual(replies(app), []);
  button(app, 'deny').click({ detail: 0 });
  assert.deepEqual(replies(app), [{ type: 'confirm.reply', confirm_id: 'c-2', yes: false, via: 'key' }]);
  assert.deepEqual(cards(app), [{ question: QUESTION, status: 'Denied', allow: false, deny: false }]);
});

test('a card whose time runs out goes away and sends nothing', () => {
  const app = confirmApp({ live: true });
  const info = mock.method(console, 'info', () => {});
  app.onJson(confirmRequest('c-3', { expiresMs: 3_000 }));
  mock.timers.tick(2_000);
  assert.equal(cards(app)[0].status, '1 s left');
  mock.timers.tick(1_000);
  info.mock.restore();
  assert.deepEqual(cards(app), []);
  assert.equal(app.ui.confirmList.hidden, true);
  assert.equal(app.confirms.timer, null);
  assert.deepEqual(replies(app), []);
  // The brain's own confirm.closed for it changes nothing more.
  const quiet = mock.method(console, 'info', () => {});
  app.onJson({ type: 'confirm.closed', confirm_id: 'c-3', outcome: 'timeout', by: 'timeout' });
  quiet.mock.restore();
  assert.deepEqual(cards(app), []);
});

test('STOP closes the card at once without answering it; a request that comes while stopped is not drawn', () => {
  const app = confirmApp({ live: true });
  app.onJson(confirmRequest('c-4'));
  app.halt('stop button');
  assert.deepEqual(cards(app), []);
  assert.deepEqual(app.conn.sent.map((m) => m.type), ['halt']);
  const info = mock.method(console, 'info', () => {});
  app.onJson(confirmRequest('c-5'));
  info.mock.restore();
  assert.deepEqual(cards(app), []);
  assert.equal(app.ui.confirmList.hidden, true);
});

test('without a connection the buttons are disabled, and an answer that cannot go out says so and keeps the card', () => {
  const app = confirmApp({ live: true });
  app.onJson(confirmRequest('c-6'));
  mock.timers.tick(CONFIRM_ARM_MS);
  app.onLinkStatus('reconnecting');
  assert.deepEqual(cards(app), [{ question: QUESTION, status: '59 s left', allow: false, deny: false }]);

  const offline = makeApp({ live: true, open: false }); // the clocks are already mocked
  offline.onJson(confirmRequest('c-7'));
  mock.timers.tick(CONFIRM_ARM_MS);
  button(offline, 'allow').click();
  assert.match(offline.ui.notice.textContent, /your answer was not sent/);
  assert.deepEqual(cards(offline), [{ question: QUESTION, status: '59 s left', allow: true, deny: true }]);
});

test('after a reconnect the cards are drawn from welcome.sync.confirms with the time left, even one answered before', () => {
  const app = confirmApp({ live: true });
  const sync = (confirms) => app.onWelcome({ ...WELCOME, resumed: true, sync: { ...WELCOME.sync, confirms } });
  app.onJson(confirmRequest('c-8'));
  mock.timers.tick(CONFIRM_ARM_MS);
  button(app, 'allow').click(); // the answer may have been lost with the socket
  const { type, ...pending } = confirmRequest('c-8', { expiresMs: 21_000 });
  for (const field of PROTOCOL.$defs.pendingConfirm.required) assert.ok(field in pending, `pendingConfirm lacks ${field}`);
  sync([pending]);
  assert.deepEqual(cards(app), [{ question: QUESTION, status: '21 s left', allow: false, deny: true }]);
  mock.timers.tick(CONFIRM_ARM_MS);
  assert.equal(cards(app)[0].allow, true);
  sync([]);
  assert.deepEqual(cards(app), []);

  // A page stopped with STOP draws none: the brain lets them time out as not allowed.
  app.halt('stop button');
  sync([pending]);
  assert.deepEqual(cards(app), []);
});

test('a question with markup is shown as literal text', () => {
  const app = confirmApp({ live: true });
  const markup = 'Allow? Goal: <img src=x onerror="alert(1)"><b>bold</b>';
  app.onJson(confirmRequest('c-9', { question: markup }));
  assert.equal(cards(app)[0].question, markup);
  const question = app.ui.confirmList.children[0].querySelector('.confirm-question');
  assert.equal(question.children.length, 0);
});

// ---- write jobs: access mode, waiting and undo ----

/** The write-job parts of the panel. */
function writeView(app) {
  const ui = app.ui;
  return {
    access: ui.taskAccess.textContent,
    undo: ui.taskUndo.hidden ? null : { text: ui.taskUndo.textContent, disabled: ui.taskUndo.disabled },
    undone: ui.taskUndone.hidden ? null : ui.taskUndone.textContent,
  };
}

/** Run fn with window.confirm answering `answer`; returns the questions asked. */
function withWindowConfirm(answer, fn) {
  const asked = [];
  globalThis.window = { confirm: (question) => { asked.push(question); return answer; } };
  try {
    fn();
  } finally {
    delete globalThis.window;
  }
  return asked;
}

test('a write job shows "waiting for your OK" without Stop job, then runs with its access shown', () => {
  const app = taskApp({ live: true });
  app.onJson(task('waiting', 'Rename the config file', { access: 'write' }));
  assert.deepEqual(panel(app), {
    hidden: false, state: 'waiting for your OK', goal: 'Rename the config file', meta: 'job-1 · 0 s · est. $0.00',
    notes: [], result: null, stop: null,
  });
  assert.equal(app.ui.taskState.dataset.state, 'waiting');
  assert.deepEqual(writeView(app), { access: 'can change files', undo: null, undone: null });
  assert.equal(app.ui.taskAccess.dataset.access, 'write');
  mock.timers.tick(4_000);
  assert.equal(panel(app).meta, 'job-1 · 4 s · est. $0.00');

  app.onJson(task('started', 'Rename the config file', { access: 'write' }));
  assert.equal(panel(app).state, 'Working');
  assert.deepEqual(panel(app).stop, { text: 'Stop job', disabled: false });
  assert.equal(writeView(app).access, 'can change files');

  // A read job, also from a brain that sends no access field, is shown read-only.
  app.onJson(task('started', 'Explain the pacing', { jobId: 'job-2' }));
  assert.equal(writeView(app).access, 'read-only');
  app.onJson(task('started', 'Explain it again', { jobId: 'job-3', access: 'read' }));
  assert.equal(writeView(app).access, 'read-only');
});

test('a write job that was not allowed ends stopped from waiting with the brain\'s reason; notes while waiting are ignored', () => {
  const app = taskApp({ live: true });
  app.onJson(task('waiting', 'Rename the config file', { access: 'write' }));
  const errors = mock.method(console, 'error', () => {});
  app.onJson(task('note', 'write a.txt'));
  errors.mock.restore();
  assert.equal(errors.mock.callCount(), 1);
  assert.deepEqual(panel(app).notes, []);
  mock.timers.tick(60_000);
  app.onJson(task('stopped', 'The user did not allow it.'));
  assert.deepEqual(panel(app), {
    hidden: false, state: 'Stopped', goal: 'Rename the config file', meta: 'job-1 · 60 s · est. $0.00',
    notes: [], result: 'The user did not allow it.', stop: null,
  });
  assert.equal(writeView(app).undo, null);
  assert.equal(app.tasks.timer, null);
});

test('after a write job ends with an undo offer, Undo changes asks first, then sends task.undo and shows the answer', () => {
  const app = taskApp({ live: true });
  app.onJson(task('started', 'Rename the config file', { access: 'write' }));
  assert.equal(writeView(app).undo, null); // nothing to undo while it runs
  app.onJson(task('done', 'Renamed config.toml to settings.toml.', { access: 'write', undo: true }));
  assert.deepEqual(writeView(app).undo, { text: 'Undo changes', disabled: false });

  const declined = withWindowConfirm(false, () => app.undoJob());
  assert.equal(declined.length, 1);
  assert.match(declined[0], /job-1/);
  assert.ok(!app.conn.sent.some((m) => m.type === 'task.undo'));

  withWindowConfirm(true, () => app.undoJob());
  assert.deepEqual(app.conn.sent.filter((m) => m.type === 'task.undo'), [{ type: 'task.undo', job_id: 'job-1' }]);
  assert.deepEqual(writeView(app).undo, { text: 'Undoing...', disabled: true });
  assert.deepEqual(withWindowConfirm(true, () => app.undoJob()), []); // no second request while one is out

  const restored = 'Restored /Users/me/proj; what was there is kept in /Users/me/proj.before-undo-20261219-101500.';
  app.onJson(task('undone', restored));
  assert.deepEqual(writeView(app), { access: 'can change files', undo: null, undone: restored });
  assert.equal(panel(app).result, 'Renamed config.toml to settings.toml.');
  assert.deepEqual(withWindowConfirm(true, () => app.undoJob()), []);
  assert.equal(app.conn.sent.filter((m) => m.type === 'task.undo').length, 1);
});

test('a failed undo, a lost socket or a missing connection offers the undo again', () => {
  const app = taskApp({ live: true });
  app.onJson(task('started', 'Rename the config file', { access: 'write' }));
  app.onJson(task('failed', 'the worker hit its 60 turn limit', { undo: true }));
  withWindowConfirm(true, () => app.undoJob());
  app.onJson({ type: 'error', code: UNDO_FAILED_CODE, message: 'undo refused: a job is running', fatal: false });
  assert.deepEqual(writeView(app).undo, { text: 'Undo changes', disabled: false });
  assert.match(app.ui.transcript.textContent, /undo refused: a job is running/);

  withWindowConfirm(true, () => app.undoJob());
  app.onSocketLost();
  assert.deepEqual(writeView(app).undo, { text: 'Undo changes', disabled: false });
  app.onLinkStatus('reconnecting');
  assert.deepEqual(writeView(app).undo, { text: 'Undo changes', disabled: true });

  const offline = makeApp({ live: true, open: false }); // the clocks are already mocked
  offline.onJson(task('started', 'Rename the config file', { access: 'write' }));
  offline.onJson(task('stopped', 'Stopped', { undo: true }));
  withWindowConfirm(true, () => offline.undoJob());
  assert.match(offline.ui.notice.textContent, /nothing was undone/);
  assert.deepEqual(writeView(offline).undo, { text: 'Undo changes', disabled: false });
});

test('no Undo changes without an undo offer, and an undone for such a job changes nothing', () => {
  const app = taskApp({ live: true });
  app.onJson(task('started', 'Explain the pacing'));
  app.onJson(task('done', 'It is in session.py.'));
  assert.equal(writeView(app).undo, null);
  assert.deepEqual(withWindowConfirm(true, () => app.undoJob()), []);
  const errors = mock.method(console, 'error', () => {});
  app.onJson(task('undone', 'Restored /tmp/x.'));
  errors.mock.restore();
  assert.equal(errors.mock.callCount(), 1);
  assert.equal(writeView(app).undone, null);
});

test('after a reconnect the panel draws a waiting write job, a stopped one with its reason, and the undo offer', () => {
  const app = taskApp({ live: true });
  const sync = (jobs) => app.onWelcome({ ...WELCOME, resumed: true, sync: { ...WELCOME.sync, jobs } });
  sync([{ job_id: 'job-7', state: 'waiting', elapsed_s: 3, goal: 'Rename the config file', access: 'write' }]);
  assert.deepEqual(panel(app), {
    hidden: false, state: 'waiting for your OK', goal: 'Rename the config file', meta: 'job-7 · 3 s', notes: [], result: null, stop: null,
  });
  assert.equal(writeView(app).access, 'can change files');
  mock.timers.tick(2_000);
  assert.equal(panel(app).meta, 'job-7 · 5 s');

  sync([{ job_id: 'job-7', state: 'stopped', elapsed_s: 60, goal: 'Rename the config file', reason: 'The user did not allow it.', access: 'write' }]);
  assert.equal(panel(app).result, 'The user did not allow it.');
  assert.equal(writeView(app).undo, null);
  assert.equal(app.tasks.timer, null);

  sync([{ job_id: 'job-8', state: 'done', elapsed_s: 40, goal: 'Rename it', summary: 'Renamed.', access: 'write', undo: true }]);
  assert.deepEqual(writeView(app), { access: 'can change files', undo: { text: 'Undo changes', disabled: false }, undone: null });
  withWindowConfirm(true, () => app.undoJob());
  app.onJson(task('undone', 'Restored /Users/me/proj.', { jobId: 'job-8' }));
  // A later sync of the same job, whose undo is used up, keeps the answer the page already showed.
  sync([{ job_id: 'job-8', state: 'done', elapsed_s: 40, goal: 'Rename it', summary: 'Renamed.', access: 'write' }]);
  assert.deepEqual(writeView(app), { access: 'can change files', undo: null, undone: 'Restored /Users/me/proj.' });
});

/** Check a client message against the protocol: every required field is there, and enum fields hold allowed values. */
function checkMessage(message) {
  const schema = PROTOCOL.$defs[message.type];
  assert.ok(schema !== undefined, `"${message.type}" is not a protocol message`);
  for (const field of schema.required) assert.ok(field in message, `${message.type} lacks ${field}`);
  for (const [field, value] of Object.entries(message)) {
    const allowed = schema.properties[field]?.enum;
    if (allowed !== undefined) assert.ok(allowed.includes(value), `${message.type}.${field} "${value}" is not allowed`);
  }
  return message;
}

// ---- camera ----

function fakeCamera() {
  return {
    label: 'FaceTime HD Camera', stream: { id: 'camera-stream' }, stopped: false, polls: 0, paces: [],
    stop() { this.stopped = true; },
    setPace(value) { this.paces.push(value); },
    poll() { this.polls += 1; },
  };
}

/** Turn the camera on the way a click on Camera does, with a fake camera. */
async function turnCameraOn(app, camera = fakeCamera()) {
  Camera.open = async () => camera;
  await app.startCamera();
  return camera;
}

const cameraView = (app) => ({
  button: app.ui.cameraButton.textContent, chip: !app.ui.cameraChip.hidden, preview: !app.ui.cameraPreview.hidden,
});
const BOTH_PACE = { screen_fps: 0.67, camera_fps: 0.33, heartbeat_s: 30 };

test('the camera is off on load; turning it on shows the mark and the preview and tells the brain; off undoes all three', async () => {
  const loaded = makeApp();
  loaded.onWelcome(WELCOME);
  assert.deepEqual(loaded.conn.sent, [checkMessage({ type: 'media.state', mic: 'muted', screen: 'off', camera: 'off' })]);
  loaded.render();
  assert.deepEqual(cameraView(loaded), { button: 'Camera', chip: false, preview: false });
  assert.equal(loaded.ui.cameraButton.disabled, true); // only during a live session

  const app = makeApp({ live: true });
  app.render();
  assert.equal(app.ui.cameraButton.disabled, false);
  const info = mock.method(console, 'info', () => {});
  const camera = await turnCameraOn(app);
  info.mock.restore();
  assert.deepEqual(app.conn.sent, [checkMessage({ type: 'media.state', mic: 'on', screen: 'off', camera: 'on' })]);
  assert.equal(app.ui.cameraPreview.srcObject, camera.stream);
  assert.deepEqual(cameraView(app), { button: 'Stop camera', chip: true, preview: true });
  assert.deepEqual(camera.paces, [WELCOME.sync.pace]);

  app.stopCamera();
  assert.ok(camera.stopped);
  assert.deepEqual(app.conn.sent.at(-1), { type: 'media.state', mic: 'on', screen: 'off', camera: 'off' });
  assert.equal(app.ui.cameraPreview.srcObject, null);
  assert.deepEqual(cameraView(app), { button: 'Camera', chip: false, preview: false });
});

test('a camera refused by the browser or the user stays off with a notice; none opens outside a live session', async () => {
  Camera.open = async () => assert.fail('no camera may open outside a live session');
  const idle = makeApp();
  await idle.startCamera();
  assert.equal(idle.camera, null);

  const app = makeApp({ live: true });
  Camera.open = async () => { throw new CameraRefused('This browser cannot read camera frames. Use Chrome on desktop.'); };
  await app.startCamera();
  assert.equal(app.ui.notice.textContent, 'This browser cannot read camera frames. Use Chrome on desktop.');
  Camera.open = async () => { throw new DOMException('Permission denied', 'NotAllowedError'); };
  await app.startCamera();
  assert.equal(app.ui.notice.textContent, 'The camera did not start: Permission denied');
  assert.equal(app.camera, null);
  assert.deepEqual(app.conn.sent, []);
  assert.deepEqual(cameraView(app), { button: 'Camera', chip: false, preview: false });
});

test('a camera that opens after the session ended is turned off at once', async () => {
  let open;
  Camera.open = () => new Promise((resolve) => { open = resolve; });
  const app = makeApp({ live: true });
  const starting = app.startCamera();
  assert.equal(app.ui.cameraButton.textContent, 'Opening camera...');
  await app.stop();
  const camera = fakeCamera();
  open(camera);
  await starting;
  assert.ok(camera.stopped);
  assert.equal(app.camera, null);
});

test('camera frames go out as kind 3 pieces with the frame id; a camera rate of 0 drops queued ones and refuses new ones', async () => {
  const app = makeApp({ live: true });
  const info = mock.method(console, 'info', () => {});
  const camera = await turnCameraOn(app);
  info.mock.restore();
  app.setPace(BOTH_PACE);
  assert.deepEqual(camera.paces.at(-1), BOTH_PACE);
  assert.equal(app.offerCameraFrame(4, new Uint8Array(20000)), true);
  const frames = drain(app);
  assert.ok(frames.length > 1);
  assert.ok(frames.every((f) => f.kind === Kind.CAMERA && f.stream === 4));
  assert.equal(frames[0].flags, FLAG_FIRST);
  assert.equal(frames.at(-1).flags, FLAG_LAST);

  assert.equal(app.offerCameraFrame(5, new Uint8Array(20000)), true);
  app.setPace({ ...BOTH_PACE, camera_fps: 0 });
  assert.equal(app.sender.queuedPieces, 0);
  assert.equal(app.offerCameraFrame(6, new Uint8Array(100)), false);
});

test('the mic beat polls the camera only while live and not stopped; STOP pauses camera frames without turning it off', async () => {
  const app = makeApp({ live: true });
  const info = mock.method(console, 'info', () => {});
  const camera = await turnCameraOn(app);
  info.mock.restore();
  app.brain = { live: 'listening', halted: false };
  app.setPace(BOTH_PACE);
  app.onMicChunk(new ArrayBuffer(960));
  clearTimeout(app.micLightTimer);
  assert.equal(camera.polls, 1);
  app.offerCameraFrame(1, new Uint8Array(20000));
  app.halt('stop button');
  assert.equal(app.sender.queuedPieces, 0);
  assert.equal(app.offerCameraFrame(2, new Uint8Array(100)), false);
  app.onMicChunk(new ArrayBuffer(960));
  assert.equal(camera.polls, 1);
  assert.equal(camera.stopped, false);
  assert.deepEqual(cameraView(app), { button: 'Stop camera', chip: true, preview: true });
});

test('a halt the brain made itself (the spoken stop phrase) drops queued screen and camera frames', async () => {
  const app = makeApp({ live: true, share: fakeShare() });
  const info = mock.method(console, 'info', () => {});
  await turnCameraOn(app);
  info.mock.restore();
  app.setPace({ ...BOTH_PACE, screen_fps: 0.67 });
  app.offerScreenFrame(1, new Uint8Array(20000));
  app.offerCameraFrame(1, new Uint8Array(20000));
  app.onJson({ type: 'state', live: 'listening', worker: 'running', halted: false });
  assert.ok(app.sender.queuedPieces > 0);
  app.onJson({ type: 'state', live: 'halted', worker: 'idle', halted: true });
  assert.equal(app.sender.queuedPieces, 0);
  assert.equal(app.offerCameraFrame(2, new Uint8Array(100)), false);
  assert.equal(app.offerScreenFrame(2, new Uint8Array(100)), false);
});

test('a camera turned on with a voice model that cannot see says so', async () => {
  const app = makeApp({ live: true });
  app.conn.welcome = { ...WELCOME, caps: { video: 'none', max_fps: 0 } };
  const info = mock.method(console, 'info', () => {});
  await turnCameraOn(app);
  info.mock.restore();
  assert.equal(app.ui.notice.hidden, false);
  assert.match(app.ui.notice.textContent, /cannot see images/);
});

test('End session and a connection lost for good turn the camera off; a lost socket drops its queued frames', async () => {
  const info = mock.method(console, 'info', () => {});
  const app = makeApp({ live: true });
  const camera = await turnCameraOn(app);
  app.conn.sent = [];
  await app.stop();
  assert.deepEqual(app.conn.sent.map((m) => m.type), ['live.stop', 'media.state']);
  assert.equal(app.conn.sent[1].camera, 'off');
  assert.ok(camera.stopped);
  assert.equal(app.ui.cameraPreview.srcObject, null);

  const failing = makeApp({ live: true });
  const lostCamera = await turnCameraOn(failing);
  failing.setPace(BOTH_PACE);
  failing.offerCameraFrame(1, new Uint8Array(20000));
  failing.onLinkStatus('failed', 'Lost the connection to the brain for 60 s.');
  assert.ok(lostCamera.stopped);
  assert.equal(failing.sender.queuedPieces, 0);

  const dropped = makeApp({ live: true });
  await turnCameraOn(dropped);
  dropped.setPace(BOTH_PACE);
  dropped.offerCameraFrame(1, new Uint8Array(20000));
  dropped.onSocketLost();
  info.mock.restore();
  assert.equal(dropped.sender.queuedPieces, 0);
  assert.notEqual(dropped.camera, null);
});

// ---- memory panel ----

const MEMORY_ITEMS = [
  { memory_id: 'm-2', text: 'Prefers metric units.', source: 'user_speech', created: '2026-12-18T21:04:05Z' },
  { memory_id: 'm-1', text: 'Works on the parser project.', source: 'user_speech', created: '2026-12-17T08:30:00Z' },
];
const memoryItems = (items) => {
  for (const item of items) for (const field of PROTOCOL.$defs.memoryItem.required) assert.ok(field in item, `memoryItem lacks ${field}`);
  return { type: 'memory.items', items };
};

/** What the memory panel shows, read from its elements. */
function memoryView(app) {
  return {
    open: !app.ui.memoryPanel.hidden,
    status: app.ui.memoryStatus.textContent,
    items: app.ui.memoryList.children.map((item) => {
      const remove = item.querySelector('.memory-delete');
      return [item.querySelector('.memory-text').textContent, item.querySelector('.memory-created').textContent, remove.textContent, remove.disabled];
    }),
  };
}

const deleteButton = (app, index) => app.ui.memoryList.children[index].querySelector('.memory-delete');

test('the Memory button opens the panel and asks for the list; memory.items draws each fact with its time', () => {
  const app = makeApp({ live: true });
  app.render();
  assert.deepEqual(memoryView(app), { open: false, status: '', items: [] });
  app.memory.toggle();
  assert.deepEqual(app.conn.sent, [checkMessage({ type: 'memory.list' })]);
  assert.deepEqual(memoryView(app), { open: true, status: 'Loading...', items: [] });
  assert.equal(app.ui.memoryButton.textContent, 'Hide memory');
  app.onJson(memoryItems(MEMORY_ITEMS));
  assert.deepEqual(memoryView(app), {
    open: true,
    status: '2 facts',
    items: [
      ['Prefers metric units.', '2026-12-18 21:04 UTC', 'Delete', false],
      ['Works on the parser project.', '2026-12-17 08:30 UTC', 'Delete', false],
    ],
  });
  app.memory.toggle();
  assert.equal(memoryView(app).open, false);
  assert.equal(app.ui.memoryButton.textContent, 'Memory');
  app.memory.toggle(); // every opening asks again
  assert.equal(app.conn.sent.filter((m) => m.type === 'memory.list').length, 2);
  app.onJson(memoryItems([]));
  assert.deepEqual(memoryView(app), { open: true, status: 'Jarvis remembers nothing yet.', items: [] });
});

test('a fact with markup is shown as literal text', () => {
  const app = makeApp({ live: true });
  const markup = '<img src=x onerror="alert(1)"><b>bold</b>';
  app.memory.toggle();
  app.onJson(memoryItems([{ memory_id: 'm-9', text: markup, source: 'user_speech', created: '2026-12-18T21:04:05Z' }]));
  const text = app.ui.memoryList.children[0].querySelector('.memory-text');
  assert.equal(text.textContent, markup);
  assert.equal(text.children.length, 0);
});

test('Delete asks first, then sends memory.delete and waits for the brain\'s new list', () => {
  const app = makeApp({ live: true });
  app.memory.toggle();
  app.onJson(memoryItems(MEMORY_ITEMS));
  const declined = withWindowConfirm(false, () => deleteButton(app, 0).click());
  assert.equal(declined.length, 1);
  assert.match(declined[0], /"Prefers metric units\."/);
  assert.ok(!app.conn.sent.some((m) => m.type === 'memory.delete'));

  withWindowConfirm(true, () => deleteButton(app, 0).click());
  assert.deepEqual(app.conn.sent.filter((m) => m.type === 'memory.delete'), [checkMessage({ type: 'memory.delete', memory_id: 'm-2' })]);
  assert.deepEqual(memoryView(app).items[0], ['Prefers metric units.', '2026-12-18 21:04 UTC', 'Deleting...', true]);
  assert.deepEqual(withWindowConfirm(true, () => deleteButton(app, 0).click()), []); // a disabled button takes no click
  app.onJson(memoryItems([MEMORY_ITEMS[1]]));
  assert.deepEqual(memoryView(app).items, [['Works on the parser project.', '2026-12-17 08:30 UTC', 'Delete', false]]);
});

test('a delete whose answer is lost is offered again; without a connection Delete says so', () => {
  const app = makeApp({ live: true });
  app.memory.toggle();
  app.onJson(memoryItems(MEMORY_ITEMS));
  withWindowConfirm(true, () => deleteButton(app, 0).click());
  app.onSocketLost();
  assert.deepEqual(memoryView(app).items[0].slice(2), ['Delete', false]);
  app.onLinkStatus('reconnecting');
  assert.deepEqual(memoryView(app).items[0].slice(2), ['Delete', true]);

  const offline = makeApp({ live: true, open: false });
  offline.memory.toggle();
  offline.onJson(memoryItems(MEMORY_ITEMS));
  withWindowConfirm(true, () => deleteButton(offline, 0).click());
  assert.match(offline.ui.notice.textContent, /nothing was deleted/);
  assert.deepEqual(memoryView(offline).items[0].slice(2), ['Delete', false]);
  offline.onLinkStatus('reconnecting');
  offline.memory.items = null;
  offline.memory.render();
  assert.equal(memoryView(offline).status, 'Not connected to the brain.');
});

test('memory.added shows a note in the transcript and refreshes an open panel; a new welcome refreshes it too', () => {
  const app = makeApp({ live: true });
  const added = { type: 'memory.added', memory_id: 'm-3', text: 'Likes short answers.', source: 'user_speech' };
  for (const field of PROTOCOL.$defs['memory.added'].required) assert.ok(field in added, `memory.added lacks ${field}`);
  app.onJson(added);
  assert.match(app.ui.transcript.textContent, /remembered: Likes short answers\./);
  assert.deepEqual(app.conn.sent, []); // the panel is closed

  app.memory.toggle();
  app.conn.sent = [];
  app.onJson(added);
  assert.deepEqual(app.conn.sent, [{ type: 'memory.list' }]);
  app.conn.sent = [];
  app.onWelcome({ ...WELCOME, resumed: true });
  assert.ok(app.conn.sent.some((m) => m.type === 'memory.list'));
});

test('a created time is shown in UTC to the minute, or as sent when it does not parse', () => {
  assert.equal(formatCreated('2026-12-18T21:04:05Z'), '2026-12-18 21:04 UTC');
  assert.equal(formatCreated('2026-12-18T22:04:05+01:00'), '2026-12-18 21:04 UTC');
  assert.equal(formatCreated('yesterday'), 'yesterday');
});

test('the remember tool has its own status line text', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'tool', call_id: 'c1', name: 'remember', phase: 'start', text: '' });
  assert.equal(app.ui.toolStatus.textContent, 'Remembering...');
});

// ---- cost meter and caps ----

const usage = (fields = {}) => ({
  type: 'usage', usd_session: 0.42, usd_hour: 0.42, usd_today: 1.37, cap_hour_usd: 3, cap_day_usd: 10, estimated: true, ...fields,
});

test('the meter shows session, hour and today against the caps, and its level from the nearest cap', () => {
  assert.deepEqual(usageView(usage()), { text: 'est. session $0.42 · hour $0.42 of $3.00 · today $1.37 of $10.00', level: 'ok' });
  assert.equal(usageView(usage({ estimated: false })).text, 'session $0.42 · hour $0.42 of $3.00 · today $1.37 of $10.00');
  assert.equal(usageView(usage({ usd_hour: 3 * COST_WARN_RATIO - 0.01 })).level, 'ok');
  assert.equal(usageView(usage({ usd_hour: 3 * COST_WARN_RATIO })).level, 'warn');
  assert.equal(usageView(usage({ usd_today: 8 })).level, 'warn');
  assert.equal(usageView(usage({ usd_hour: 3 })).level, 'over');
  assert.equal(usageView(usage({ usd_today: 10.5 })).level, 'over');
  // A cap of 0 is no cap.
  assert.deepEqual(usageView(usage({ usd_hour: 50, usd_today: 50, cap_hour_usd: 0, cap_day_usd: 0 })), {
    text: 'est. session $0.42 · hour $50.00 (no cap) · today $50.00 (no cap)', level: 'ok',
  });
});

test('the tooltip splits today by the role that spent it, when the brain sends the split', () => {
  const title = 'Estimated cost at list prices, against the caps';
  assert.equal(costMeterTitle(usage()), title);
  assert.equal(costMeterTitle(usage({ usd_today_by_role: {} })), title);
  assert.equal(
    costMeterTitle(usage({ usd_today_by_role: { worker: 0.4, voice: 0.92, vision: 0.05 } })),
    `${title}\ntoday by role: voice $0.92 · worker $0.40 · vision $0.05`,
  );
  assert.equal(costMeterTitle(usage({ usd_today_by_role: { unknown: 1.37 } })), `${title}\ntoday by role: unknown $1.37`);
  const app = makeApp({ live: true });
  app.onJson(checkMessage(PROTOCOL.$defs.usage.examples[1]));
  app.render();
  assert.equal(app.ui.costMeter.textContent, 'est. session $0.42 · hour $0.42 of $3.00 · today $1.37 of $10.00');
  assert.equal(app.ui.costMeter.title, `${title}\ntoday by role: voice $0.92 · worker $0.40 · vision $0.05`);
});

test('the cost meter is hidden until the first usage message, and a new brain session hides it again', () => {
  const app = makeApp({ live: true });
  app.render();
  assert.equal(app.ui.costMeter.hidden, true);
  app.onJson(checkMessage(usage({ usd_hour: 2.5 })));
  assert.equal(app.ui.costMeter.hidden, false);
  assert.equal(app.ui.costMeter.textContent, 'est. session $0.42 · hour $2.50 of $3.00 · today $1.37 of $10.00');
  assert.equal(app.ui.costMeter.dataset.level, 'warn');
  app.onWelcome({ ...WELCOME, resumed: true });
  app.render();
  assert.equal(app.ui.costMeter.hidden, false);
  app.onWelcome(WELCOME);
  app.render();
  assert.equal(app.ui.costMeter.hidden, true);
});

test('at a cost cap the badge says so, and Resume asks before it grants one more allowance', () => {
  const app = makeApp({ live: true });
  app.onJson(usage({ usd_today: 10.02, usd_hour: 2.5 }));
  app.onJson({ type: 'state', live: 'capped', worker: 'idle', halted: false });
  assert.equal(app.ui.badge.textContent, 'capped: cost limit reached, press Resume');
  assert.equal(app.ui.badge.dataset.state, 'capped');
  assert.equal(app.ui.resumeButton.hidden, false);
  assert.equal(app.ui.costMeter.dataset.level, 'over');

  const declined = withWindowConfirm(false, () => app.onResumeClick());
  assert.deepEqual(declined, ['Jarvis stopped at your daily cost limit of $10.00. Resume and allow up to $10.00 more today?']);
  assert.ok(!app.conn.sent.some((m) => m.type === 'resume'));
  withWindowConfirm(true, () => app.onResumeClick());
  assert.deepEqual(app.conn.sent.filter((m) => m.type === 'resume'), [checkMessage({ type: 'resume' })]);

  app.usage = usage({ usd_hour: 3.1 });
  assert.match(app.capQuestion(), /hourly cost limit of \$3\.00\. Resume and allow up to \$3\.00 more this hour\?/);
  app.usage = null;
  assert.match(app.capQuestion(), /one more allowance of the same size/);

  // The Resume after STOP spends nothing, so it asks nothing.
  const halted = makeApp({ live: true });
  halted.halt('stop button');
  assert.deepEqual(withWindowConfirm(true, () => halted.onResumeClick()), []);
  assert.ok(halted.conn.sent.some((m) => m.type === 'resume'));
});

// ---- standby and wake ----

/** A Space keydown on target, recording preventDefault. */
const space = (target, repeat = false) => ({ key: ' ', repeat, target, prevented: false, preventDefault() { this.prevented = true; } });
const wakes = (app) => app.conn.sent.filter((m) => m.type === 'wake');

test('in standby the badge says how to wake; Wake and Space outside fields and buttons send wake', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'state', live: 'standby', worker: 'idle', halted: false });
  assert.equal(app.ui.badge.textContent, 'asleep: speak, click or press Space');
  assert.equal(app.ui.badge.dataset.state, 'standby');
  assert.equal(app.ui.wakeButton.hidden, false);
  assert.equal(app.ui.textInput.disabled, false); // typed text wakes it too

  app.wake('click');
  const onBody = space({ tagName: 'BODY' });
  app.onKey(onBody);
  assert.ok(onBody.prevented);
  assert.deepEqual(wakes(app), [checkMessage({ type: 'wake', reason: 'click' }), checkMessage({ type: 'wake', reason: 'space' })]);

  for (const target of [{ tagName: 'INPUT' }, { tagName: 'TEXTAREA' }, { tagName: 'BUTTON' }, { tagName: 'DIV', isContentEditable: true }]) {
    const event = space(target);
    app.onKey(event);
    assert.equal(event.prevented, false);
  }
  app.onKey(space({ tagName: 'BODY' }, true)); // a held key
  assert.equal(wakes(app).length, 2);

  app.onJson({ type: 'state', live: 'listening', worker: 'idle', halted: false });
  assert.equal(app.ui.wakeButton.hidden, true);
  app.onKey(space({ tagName: 'BODY' }));
  app.wake('click');
  assert.equal(wakes(app).length, 2);
});

test('a stopped page does not wake, and a wake without a connection says so', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'state', live: 'standby', worker: 'idle', halted: false });
  app.halt('stop button');
  assert.equal(app.ui.wakeButton.hidden, true);
  app.onKey(space({ tagName: 'BODY' }));
  assert.deepEqual(wakes(app), []);

  const offline = makeApp({ live: true, open: false });
  offline.onJson({ type: 'state', live: 'standby', worker: 'idle', halted: false });
  offline.wake('click');
  assert.match(offline.ui.notice.textContent, /Jarvis was not woken/);
});

// ---- interrupt ----

const interrupts = (app) => app.conn.sent.filter((m) => m.type === 'interrupt');

test('while Jarvis speaks, Interrupt and Space outside fields and buttons send interrupt', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'state', live: 'listening', worker: 'idle', halted: false });
  assert.equal(app.ui.interruptButton.hidden, true);
  app.onJson({ type: 'state', live: 'speaking', worker: 'idle', halted: false });
  assert.equal(app.ui.interruptButton.hidden, false);

  app.interrupt();
  const onBody = space({ tagName: 'BODY' });
  app.onKey(onBody);
  assert.ok(onBody.prevented);
  assert.deepEqual(interrupts(app), [checkMessage({ type: 'interrupt' }), checkMessage({ type: 'interrupt' })]);
  assert.deepEqual(Object.keys(PROTOCOL.$defs.interrupt.properties), ['type']);
  assert.deepEqual(wakes(app), []);

  for (const target of [{ tagName: 'INPUT' }, { tagName: 'TEXTAREA' }, { tagName: 'BUTTON' }, { tagName: 'DIV', isContentEditable: true }]) {
    const event = space(target);
    app.onKey(event);
    assert.equal(event.prevented, false);
  }
  app.onKey(space({ tagName: 'BODY' }, true)); // a held key
  assert.equal(interrupts(app).length, 2);

  app.onJson({ type: 'state', live: 'listening', worker: 'idle', halted: false });
  assert.equal(app.ui.interruptButton.hidden, true);
  const listening = space({ tagName: 'BODY' });
  app.onKey(listening);
  app.interrupt();
  assert.equal(listening.prevented, false);
  assert.equal(interrupts(app).length, 2);
});

test('a stopped page does not interrupt, and an interrupt without a connection says so', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'state', live: 'speaking', worker: 'idle', halted: false });
  app.halt('stop button');
  assert.equal(app.ui.interruptButton.hidden, true);
  app.onKey(space({ tagName: 'BODY' }));
  app.interrupt();
  assert.deepEqual(interrupts(app), []);

  const offline = makeApp({ live: true, open: false });
  offline.onJson({ type: 'state', live: 'speaking', worker: 'idle', halted: false });
  offline.interrupt();
  assert.match(offline.ui.notice.textContent, /Jarvis was not interrupted/);
});

test('the Interrupt button in index.html starts hidden and names its key', () => {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const button = html.match(/<button id="interrupt-button"[^>]*>([^<]*)<\/button>/);
  assert.ok(button !== null, 'index.html has no Interrupt button');
  assert.equal(button[1], 'Interrupt');
  assert.match(button[0], / hidden>/);
  assert.match(button[0], /title="[^"]*\(Space\)"/);
});

test('mic audio goes to the brain in standby, so it can hear the user wake it; at a cost cap it does not', () => {
  const micFrames = (app) => app.conn.socket.sent.filter((data) => decodeFrame(data).kind === Kind.MIC).length;
  const app = makeApp({ live: true });
  app.brain = { live: 'standby', halted: false };
  app.onMicChunk(new ArrayBuffer(960));
  clearTimeout(app.micLightTimer);
  assert.equal(micFrames(app), 1);
  app.brain = { live: 'capped', halted: false };
  app.onMicChunk(new ArrayBuffer(960));
  assert.equal(micFrames(app), 1);
});

test('mic audio goes on while a voice wake connects, so the words said meanwhile reach the new connection', () => {
  const micFrames = (app) => app.conn.socket.sent.filter((data) => decodeFrame(data).kind === Kind.MIC).length;
  const app = makeApp({ live: true });
  app.onJson({ type: 'state', live: 'standby', worker: 'idle', halted: false });
  app.onMicChunk(new ArrayBuffer(960));
  app.onJson({ type: 'state', live: 'connecting', worker: 'idle', halted: false });
  app.onMicChunk(new ArrayBuffer(960));
  app.onMicChunk(new ArrayBuffer(960));
  clearTimeout(app.micLightTimer);
  assert.equal(micFrames(app), 3);
});

// ---- control jobs ----

test('while a control job runs, neither the camera nor window sharing can be turned on', async () => {
  const app = taskApp({ live: true });
  app.render();
  assert.equal(app.ui.cameraButton.disabled, false);
  assert.equal(app.ui.shareButton.disabled, false);
  app.onJson(task('waiting', 'open the calendar', { access: CONTROL_ACCESS }));
  assert.equal(app.ui.cameraButton.disabled, false); // nothing clicks the page before Allow
  app.onJson(task('started', 'open the calendar', { access: CONTROL_ACCESS }));
  assert.equal(app.ui.cameraButton.disabled, true);
  assert.equal(app.ui.shareButton.disabled, true);
  await app.startCamera();
  await app.startSharing();
  assert.equal(app.camera, null);
  assert.equal(app.share, null);
  assert.equal(app.cameraStarting, false);
  assert.equal(app.shareStarting, false);
  app.onJson(task('done', 'Opened it.'));
  assert.equal(app.ui.cameraButton.disabled, false);
  assert.equal(app.ui.shareButton.disabled, false);
});

const CONTROL_QUESTION = 'Allow Jarvis to see your whole screen and use the mouse and keyboard of this Mac? This is not sandboxed and '
  + 'cannot be undone. Screenshots go to Anthropic while the job runs. Goal: open the calendar';
// CONTROL_ACCESS ("control") is in the protocol's task.access enum and CONTROL_ACTION ("worker.control") is a
// confirm.request action; task() checks field names only, not access values.

test('a control confirmation draws a stronger card that focuses nothing and answers only an armed click', () => {
  const app = confirmApp({ live: true });
  app.onJson({ ...confirmRequest('c-20', { question: CONTROL_QUESTION }), action: CONTROL_ACTION, detail: 'open the calendar' });
  const card = app.ui.confirmList.children[0];
  assert.equal(card.className, 'confirm-card control');
  assert.equal(card.dataset.action, CONTROL_ACTION);
  assert.equal(card.querySelector('.confirm-title').textContent, 'Jarvis asks to control this Mac');
  assert.equal(button(app, 'allow').textContent, 'Allow control');
  assert.deepEqual(cards(app), [{ question: CONTROL_QUESTION, status: '60 s left', allow: false, deny: true }]);
  assert.ok(![button(app, 'allow'), button(app, 'deny')].some((b) => b.focused));
  button(app, 'allow').dispatch('click', { isTrusted: false, detail: 1 });
  mock.timers.tick(CONFIRM_ARM_MS);
  button(app, 'allow').dispatch('click', { isTrusted: false, detail: 1 });
  assert.deepEqual(replies(app), []);
  button(app, 'allow').click();
  assert.deepEqual(replies(app), [{ type: 'confirm.reply', confirm_id: 'c-20', yes: true, via: 'click' }]);

  // A write job's card keeps its plain look.
  app.onJson(confirmRequest('c-21'));
  const plain = app.ui.confirmList.children[1];
  assert.equal(plain.className, 'confirm-card');
  assert.equal(plain.querySelector('.confirm-title'), null);
  assert.equal(button(app, 'allow', 1).textContent, 'Allow');
});

test('a running control job shows "controls this Mac" and the banner, which goes when it ends; no undo is offered', () => {
  const app = taskApp({ live: true });
  app.render();
  assert.equal(app.ui.controlBanner.hidden, true);
  app.onJson(task('waiting', 'open the calendar', { access: CONTROL_ACCESS }));
  assert.equal(writeView(app).access, 'controls this Mac');
  assert.equal(app.ui.taskAccess.dataset.access, CONTROL_ACCESS);
  assert.equal(app.ui.controlBanner.hidden, true); // not running before the click on Allow

  app.onJson(task('started', 'open the calendar', { access: CONTROL_ACCESS }));
  assert.equal(app.ui.controlBanner.hidden, false);
  assert.deepEqual(panel(app).stop, { text: 'Stop job', disabled: false });

  const errors = mock.method(console, 'error', () => {});
  app.onJson(task('stopped', 'Stopped: you moved the mouse.', { undo: true }));
  errors.mock.restore();
  assert.equal(errors.mock.callCount(), 1);
  assert.equal(app.ui.controlBanner.hidden, true);
  assert.deepEqual(writeView(app), { access: 'controls this Mac', undo: null, undone: null });
  assert.deepEqual(withWindowConfirm(true, () => app.undoJob()), []);
});

test('after a reconnect a running control job brings the banner back; a synced undo offer for one is not shown', () => {
  const app = taskApp({ live: true });
  const sync = (jobs) => app.onWelcome({ ...WELCOME, resumed: true, sync: { ...WELCOME.sync, jobs } });
  sync([{ job_id: 'job-9', state: 'running', elapsed_s: 12, goal: 'open the calendar', access: CONTROL_ACCESS }]);
  assert.equal(app.ui.controlBanner.hidden, false);
  assert.equal(writeView(app).access, 'controls this Mac');

  const errors = mock.method(console, 'error', () => {});
  sync([{ job_id: 'job-9', state: 'done', elapsed_s: 40, goal: 'open the calendar', summary: 'Opened it.', access: CONTROL_ACCESS, undo: true }]);
  errors.mock.restore();
  assert.equal(errors.mock.callCount(), 1);
  assert.equal(app.ui.controlBanner.hidden, true);
  assert.equal(writeView(app).undo, null);
  sync([]);
  assert.equal(app.ui.controlBanner.hidden, true);
});

test('the control banner in index.html says how to take the Mac back', () => {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const banner = html.match(/<div id="control-banner"[^>]*>([^<]*)<\/div>/);
  assert.ok(banner !== null, 'index.html has no control banner');
  assert.equal(banner[1].trim(), 'Jarvis is using the mouse and keyboard. Move the mouse or say: Jarvis, stop.');
  assert.equal(banner[1].trim(), CONTROL_BANNER_TEXT);
});

test('a dry-run control job says it only shows what it would do, in the panel and in the banner', () => {
  assert.ok(PROTOCOL.$defs.task.properties.dry_run !== undefined, 'the protocol has no task dry_run');
  const app = taskApp({ live: true });
  app.onJson(task('waiting', 'open the calendar', { access: CONTROL_ACCESS, dry_run: true }));
  assert.equal(writeView(app).access, 'dry run: shows what it would do');
  assert.equal(app.ui.controlBanner.hidden, true); // not running before the click on Allow

  app.onJson(task('started', 'open the calendar', { access: CONTROL_ACCESS, dry_run: true }));
  assert.equal(writeView(app).access, 'dry run: shows what it would do');
  assert.equal(app.ui.taskAccess.dataset.access, CONTROL_ACCESS);
  assert.equal(app.ui.controlBanner.hidden, false);
  assert.equal(app.ui.controlBanner.textContent, DRY_RUN_BANNER_TEXT);
  assert.equal(
    DRY_RUN_BANNER_TEXT,
    'Jarvis is looking at your screen. Dry run: nothing is clicked or typed. Move the mouse or say: Jarvis, stop.',
  );
  app.onJson(task('note', 'would click at 640, 415'));
  assert.deepEqual(panel(app).notes, ['would click at 640, 415']);

  app.onJson(task('done', 'I would open it. (dry run: nothing was clicked or typed)'));
  assert.equal(app.ui.controlBanner.hidden, true);
  assert.equal(writeView(app).access, 'dry run: shows what it would do');

  // The next job of a drive brain gets the drive label and banner back.
  app.onJson(task('started', 'open the calendar', { jobId: 'job-2', access: CONTROL_ACCESS }));
  assert.equal(writeView(app).access, 'controls this Mac');
  assert.equal(app.ui.controlBanner.textContent, CONTROL_BANNER_TEXT);
});

test('a background control job\'s banner and panel name its app and its own cursor, also after a reload', () => {
  assert.ok(PROTOCOL.$defs.jobSummary.properties.app !== undefined, 'the protocol has no jobSummary app');
  const app = taskApp({ live: true });
  app.onJson(task('waiting', 'add milk to my shopping list', { access: CONTROL_ACCESS, app: 'Notes' }));
  const access = 'works in Notes with its own cursor';
  assert.equal(writeView(app).access, access);
  assert.equal(backgroundAccessText('Notes'), access);
  app.onJson(task('started', 'add milk to my shopping list', { access: CONTROL_ACCESS, app: 'Notes' }));
  const text = 'Jarvis is working in Notes with its own cursor. Say: Jarvis, stop, or click STOP.';
  assert.equal(app.ui.controlBanner.hidden, false);
  assert.equal(app.ui.controlBanner.textContent, text);
  assert.equal(writeView(app).access, access);
  assert.equal(backgroundBannerText('Notes'), text);
  assert.doesNotMatch(text, /mouse/);
  const sync = (jobs) => app.onWelcome({ ...WELCOME, resumed: false, sync: { ...WELCOME.sync, jobs } });
  sync([{ job_id: 'job-1', state: 'running', elapsed_s: 4, goal: 'add milk to my shopping list', access: CONTROL_ACCESS, app: 'Notes' }]);
  assert.equal(app.ui.controlBanner.textContent, text);
  assert.equal(writeView(app).access, access);
  sync([{ job_id: 'job-2', state: 'running', elapsed_s: 1, goal: 'open the calendar', access: CONTROL_ACCESS }]);
  assert.equal(app.ui.controlBanner.textContent, CONTROL_BANNER_TEXT);
  assert.equal(writeView(app).access, 'controls this Mac');
});

test('after a reload welcome.sync brings back the dry-run label and banner, and drive ones without dry_run', () => {
  assert.ok(PROTOCOL.$defs.jobSummary.properties.dry_run !== undefined, 'the protocol has no jobSummary dry_run');
  const app = taskApp({ live: true });
  const sync = (jobs) => app.onWelcome({ ...WELCOME, resumed: false, sync: { ...WELCOME.sync, jobs } });
  sync([{ job_id: 'job-9', state: 'running', elapsed_s: 12, goal: 'open the calendar', access: CONTROL_ACCESS, dry_run: true }]);
  assert.equal(writeView(app).access, 'dry run: shows what it would do');
  assert.equal(app.ui.controlBanner.hidden, false);
  assert.equal(app.ui.controlBanner.textContent, DRY_RUN_BANNER_TEXT);

  sync([{ job_id: 'job-9', state: 'running', elapsed_s: 13, goal: 'open the calendar', access: CONTROL_ACCESS }]);
  assert.equal(writeView(app).access, 'controls this Mac');
  assert.equal(app.ui.controlBanner.textContent, CONTROL_BANNER_TEXT);

  sync([{ job_id: 'job-10', state: 'done', elapsed_s: 30, goal: 'open the calendar', summary: 'I would open it.', access: CONTROL_ACCESS, dry_run: true }]);
  assert.equal(writeView(app).access, 'dry run: shows what it would do');
  assert.equal(app.ui.controlBanner.hidden, true);
});

const DRY_RUN_QUESTION = 'Allow Jarvis to see your whole screen and show what it would do with the mouse and keyboard? This is a dry '
  + 'run: nothing is clicked or typed. Screenshots go to Anthropic while the job runs. Goal: open the calendar';

/** The heading, the Allow button and the class of card number index. */
function controlCard(app, index = 0) {
  const card = app.ui.confirmList.children[index];
  return { title: card.querySelector('.confirm-title').textContent, allow: button(app, 'allow', index).textContent, className: card.className };
}

test('a risky action during a running task has a one-time confirmation', () => {
  const app = confirmApp({ live: true });
  app.onJson(task('started', 'delete the event', { jobId: 'job-4', access: CONTROL_ACCESS }));
  app.onJson({ ...confirmRequest('c-30'), action: 'worker.control.step', question: 'Delete this event?' });
  assert.deepEqual(controlCard(app), { title: 'Allow this action?', allow: 'Allow once', className: 'confirm-card control' });
  assert.equal(button(app, 'session'), null);
  mock.timers.tick(CONFIRM_ARM_MS);
  button(app, 'allow').click({ detail: 1 });
  assert.deepEqual(replies(app).map(checkMessage), [{ type: 'confirm.reply', confirm_id: 'c-30', yes: true, via: 'click' }]);
});

test('the card of a dry-run control job never says it controls the Mac; a drive job card still does', () => {
  const app = confirmApp({ live: true });
  app.onJson(task('waiting', 'open the calendar', { jobId: 'job-4', access: CONTROL_ACCESS, dry_run: true }));
  app.onJson({ ...confirmRequest('c-30', { question: DRY_RUN_QUESTION }), action: CONTROL_ACTION, detail: 'open the calendar' });
  assert.deepEqual(controlCard(app), {
    title: 'Jarvis asks to look at your screen (dry run)', allow: 'Allow dry run', className: 'confirm-card control',
  });
  app.onJson({ type: 'confirm.closed', confirm_id: 'c-30', outcome: 'no' });
  app.onJson(task('stopped', 'Not allowed', { jobId: 'job-4' }));

  // The next job of a drive brain: no dry_run on its task message.
  app.onJson(task('waiting', 'open the calendar', { jobId: 'job-5', access: CONTROL_ACCESS }));
  app.onJson({ ...confirmRequest('c-31', { question: CONTROL_QUESTION }), job_id: 'job-5', action: CONTROL_ACTION, detail: 'open the calendar' });
  assert.equal(app.ui.confirmList.children.length, 1);
  assert.deepEqual(controlCard(app), { title: 'Jarvis asks to control this Mac', allow: 'Allow control', className: 'confirm-card control' });
});

test('after a reload the card of a waiting dry-run control job keeps its dry-run heading and button', () => {
  const app = confirmApp({ live: true });
  const { type: _type, ...pending } = { ...confirmRequest('c-32', { question: DRY_RUN_QUESTION }), action: CONTROL_ACTION, detail: 'open the calendar' };
  const welcome = (dryRun) => app.onWelcome({
    ...WELCOME, resumed: false,
    sync: {
      ...WELCOME.sync,
      jobs: [{ job_id: 'job-4', state: 'waiting', elapsed_s: 2, goal: 'open the calendar', access: CONTROL_ACCESS, ...(dryRun ? { dry_run: true } : {}) }],
      confirms: [pending],
    },
  });
  welcome(true);
  assert.deepEqual(controlCard(app), {
    title: 'Jarvis asks to look at your screen (dry run)', allow: 'Allow dry run', className: 'confirm-card control',
  });
  welcome(false);
  assert.deepEqual(controlCard(app), { title: 'Jarvis asks to control this Mac', allow: 'Allow control', className: 'confirm-card control' });
});

test('a refused memory request ends the waiting and says why', () => {
  const app = makeApp({ live: true });
  app.memory.toggle();
  app.onJson({ type: 'error', code: 'memory_off', message: 'memory.list ignored: the brain was started with --no-memory', fatal: false });
  assert.deepEqual(memoryView(app), { open: true, status: 'memory.list ignored: the brain was started with --no-memory', items: [] });
  app.memory.refresh();
  app.onJson(memoryItems(MEMORY_ITEMS));
  withWindowConfirm(true, () => deleteButton(app, 0).click());
  assert.equal(memoryView(app).items[0][2], 'Deleting...');
  app.onJson({ type: 'error', code: 'control_running', message: 'memory.delete ignored: a control job is using the mouse and keyboard; stop it first', fatal: false });
  assert.deepEqual(memoryView(app).items[0].slice(2), ['Delete', false]);
  assert.match(memoryView(app).status, /control job/);
});

// ---- settings, the roles line and Apply restarts ----

const SETTINGS_EXAMPLE = PROTOCOL.$defs.settings.examples[0];
const APPLIED = 'Applied. Jarvis restarted with the new settings.';

test('a new brain session while stopped is told STOP first and gets no live.start', () => {
  const app = makeApp({ live: true });
  app.halt('stop button');
  app.conn.sent = [];
  app.onWelcome(WELCOME);
  assert.deepEqual(app.conn.sent.map((m) => m.type), ['halt', 'media.state']);
  assert.deepEqual(app.conn.sent[0], checkMessage({ type: 'halt', reason: HALT_AFTER_RESTART_REASON }));
  assert.equal(HALT_AFTER_RESTART_REASON, 'STOP was pressed before the brain restarted');
  assert.ok(HALT_AFTER_RESTART_REASON.length <= PROTOCOL.$defs.reason.maxLength);

  // A resumed session still holds the halt: nothing is sent again.
  app.conn.sent = [];
  app.onWelcome({ ...WELCOME, resumed: true, sync: { ...WELCOME.sync, halted: true } });
  assert.ok(!app.conn.sent.some((m) => m.type === 'halt' || m.type === 'live.start'));

  // A brain that carried the halt over says so in its welcome: no live.start either.
  const carried = makeApp({ live: true });
  carried.onWelcome({ ...WELCOME, sync: { ...WELCOME.sync, halted: true } });
  assert.deepEqual(carried.conn.sent.map((m) => m.type), ['media.state']);
});

test('a welcome whose voice cannot see images says so while the camera is on', async () => {
  const app = makeApp({ live: true });
  const info = mock.method(console, 'info', () => {});
  await turnCameraOn(app);
  info.mock.restore();
  app.onWelcome(WELCOME);
  assert.equal(app.ui.notice.hidden, true);
  app.onWelcome({ ...WELCOME, caps: { video: 'none', max_fps: 0 } });
  assert.equal(app.ui.notice.hidden, false);
  assert.equal(app.ui.notice.textContent, BLIND_CAMERA_NOTICE);
  assert.equal(BLIND_CAMERA_NOTICE, 'This voice model cannot see images: the camera is on, but Jarvis does not see it.');

  const cameraOff = makeApp({ live: true });
  cameraOff.onWelcome({ ...WELCOME, caps: { video: 'none', max_fps: 0 } });
  assert.equal(cameraOff.ui.notice.hidden, true);
});

test('a settings message draws the roles line; an Apply restart ends the live session, and the badge says restarting', () => {
  const app = makeApp({ live: true });
  app.onJson(SETTINGS_EXAMPLE);
  assert.equal(app.ui.rolesLine.textContent, 'Zoom: Claude Haiku 5.5');
  assert.equal(app.ui.settingsFile.textContent, 'Saved in ~/.jarvis/settings.json · revision 2');

  app.settings.draft.language = 'fr-FR';
  app.settings.apply();
  const apply = app.conn.sent.at(-1);
  assert.deepEqual([apply.type, apply.base_revision, apply.confirmed, apply.values.language], ['settings.apply', 2, false, 'fr-FR']);
  checkMessage(apply);

  app.onJson({ type: 'settings.result', status: 'restarting', revision: 3 });
  assert.equal(app.liveRequested, false);
  assert.ok(app.conn.sent.some((m) => m.type === 'live.stop'));
  assert.equal(app.ui.startButton.textContent, 'Start session');

  app.onSocketLost();
  app.onLinkStatus('reconnecting', { inMs: 500, code: CLOSE_SERVICE_RESTART });
  assert.equal(app.ui.badge.textContent, 'restarting');
  assert.equal(app.ui.badge.dataset.state, 'restarting');
  app.onLinkStatus('reconnecting', { inMs: 1000, code: 1006 });
  assert.equal(app.ui.badge.textContent, 'reconnecting');

  app.conn.sent = [];
  app.onLinkStatus('open', WELCOME);
  assert.ok(!app.conn.sent.some((m) => m.type === 'live.start'));
  app.onJson({ ...SETTINGS_EXAMPLE, revision: 3, last_apply: { ok: true, revision: 3, message: APPLIED } });
  assert.match(app.ui.transcript.textContent, /Applied\. Jarvis restarted with the new settings\./);
  assert.equal(app.ui.settingsPanel.hidden, true);
});

test('a control_running refusal of settings.apply ends the wait and shows the brain\'s message', () => {
  const app = makeApp();
  app.onJson(SETTINGS_EXAMPLE);
  app.settings.draft.limits.memory = false;
  app.settings.apply();
  const refusal = 'settings.apply ignored: a control job is using the mouse and keyboard; stop it first';
  app.onJson({ type: 'error', code: 'control_running', message: refusal, fatal: false });
  assert.equal(app.ui.settingsProblems.hidden, false);
  assert.equal(app.ui.settingsProblems.textContent, refusal);
  assert.equal(app.ui.settingsApply.disabled, false);
});

test('Space on a select or a summary of the settings panel does not wake Jarvis', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'state', live: 'standby', worker: 'idle', halted: false });
  for (const tagName of ['SELECT', 'SUMMARY', 'INPUT', 'BUTTON']) {
    const event = space({ tagName });
    app.onKey(event);
    assert.equal(event.prevented, false, `Space on ${tagName} was taken`);
  }
  assert.deepEqual(wakes(app), []);
});

test('the settings markup: ids for every ui key, no form, plain buttons, a roles line that is no live region, the same policy', () => {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const main = readFileSync(new URL('../main.js', import.meta.url), 'utf8');
  const mainKeys = [...main.matchAll(/^ {2}(\w+): document\./gm)].map((match) => match[1]);
  for (const key of UI_KEYS) assert.ok(mainKeys.includes(key), `main.js has no ui key ${key}`);
  for (const id of ['settings-button', 'roles-line', 'settings-panel', 'settings-title', 'settings-more', 'settings-apply', 'settings-status']) {
    assert.ok(html.includes(`id="${id}"`), `index.html has no element with id "${id}"`);
  }
  assert.match(html, /<button id="settings-button" type="button" aria-expanded="false" aria-controls="settings-panel">Settings<\/button>/);
  const section = html.match(/<section id="settings-panel"[\s\S]*?<\/section>/)[0];
  assert.ok(!section.includes('<form'));
  for (const button of section.match(/<button[^>]*>/g)) assert.match(button, /type="button"/);
  assert.ok(html.indexOf('id="confirm-list"') < html.indexOf('id="settings-panel"'), 'a pending Allow card must stay above the settings');
  const rolesLineTag = html.match(/<p id="roles-line"[^>]*>/)[0];
  assert.ok(!/\brole=|aria-live/.test(rolesLineTag), '#roles-line must not be a live region');
  assert.ok(!/\sstyle=/.test(html), 'no inline style');
  assert.deepEqual(html.match(/<script[^>]*>/g), ['<script type="module" src="main.js">']);
  assert.match(html, /content="default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self' ws:\/\/localhost:\* ws:\/\/127\.0\.0\.1:\*; img-src 'self' data:; base-uri 'none'; form-action 'none'"/);
});

// ---- approvals for this session ----

/** A control confirm.request that offers Allow for this session, as a background-mode brain sends it. */
function sessionRequest(confirmId, extra = {}) {
  const message = { ...confirmRequest(confirmId), options: ['once', SESSION_OPTION], ...extra };
  assert.deepEqual(PROTOCOL.$defs.confirmOptions.items.enum, message.options);
  return message;
}

test('a card with the session option has Allow once and Allow for this session; only the second sends remember', () => {
  const app = confirmApp({ live: true });
  app.onJson(sessionRequest('c-40'));
  assert.equal(button(app, 'allow').textContent, 'Allow once');
  assert.equal(button(app, 'session').textContent, 'Allow for this session');
  // The arm delay holds for both allow buttons; Deny can be pressed at once.
  assert.equal(button(app, 'session').disabled, true);
  button(app, 'session').dispatch('click', { isTrusted: true, detail: 1 });
  mock.timers.tick(CONFIRM_ARM_MS);
  assert.equal(button(app, 'session').disabled, false);
  // A scripted click answers nothing, and the page never focuses either button.
  button(app, 'session').dispatch('click', { isTrusted: false, detail: 1 });
  assert.ok(![button(app, 'allow'), button(app, 'session')].some((b) => b.focused));
  assert.deepEqual(replies(app), []);
  button(app, 'session').click();
  assert.deepEqual(replies(app).map(checkMessage), [{ type: 'confirm.reply', confirm_id: 'c-40', yes: true, via: 'click', remember: 'session' }]);
  assert.deepEqual([button(app, 'allow').disabled, button(app, 'session').disabled], [true, true]);
  button(app, 'allow').dispatch('click', { isTrusted: true, detail: 1 }); // an answered card takes no second answer
  assert.equal(replies(app).length, 1);

  app.onJson({ type: 'confirm.closed', confirm_id: 'c-40', outcome: 'yes', by: 'click' });
  app.onJson(sessionRequest('c-41'));
  mock.timers.tick(CONFIRM_ARM_MS);
  button(app, 'allow').click({ detail: 0 });
  assert.deepEqual(replies(app).slice(1).map(checkMessage), [{ type: 'confirm.reply', confirm_id: 'c-41', yes: true, via: 'key' }]);
});

test('a card without options has one Allow; a control card keeps its label next to Allow for this session', () => {
  const app = confirmApp({ live: true });
  app.onJson(confirmRequest('c-42'));
  assert.equal(button(app, 'allow').textContent, 'Allow');
  assert.equal(button(app, 'session'), null);

  app.onJson(sessionRequest('c-43', { question: CONTROL_QUESTION, action: CONTROL_ACTION }));
  assert.deepEqual(controlCard(app, 1), { title: 'Jarvis asks to control this Mac', allow: 'Allow control', className: 'confirm-card control' });
  assert.equal(button(app, 'session', 1).textContent, 'Allow for this session');

  // Without a connection both allow buttons are disabled, even once armed.
  mock.timers.tick(CONFIRM_ARM_MS);
  app.onLinkStatus('reconnecting');
  assert.deepEqual([button(app, 'allow', 1).disabled, button(app, 'session', 1).disabled], [true, true]);
});

test('after a reconnect a synced card keeps its session option', () => {
  const app = confirmApp({ live: true });
  const { type: _type, ...pending } = sessionRequest('c-44', { expires_ms: 21_000 });
  app.onWelcome({ ...WELCOME, resumed: true, sync: { ...WELCOME.sync, confirms: [pending] } });
  assert.equal(button(app, 'session').textContent, 'Allow for this session');
  assert.equal(button(app, 'session').disabled, true);
  mock.timers.tick(CONFIRM_ARM_MS);
  button(app, 'session').click();
  assert.equal(replies(app)[0].remember, 'session');
});

const NOTES_APPROVAL = { access: 'control', until: 'brain_stop', text: 'work in Notes in the background with its own cursor', app: 'Notes' };
const WRITE_APPROVAL = { access: 'write', until: 'setting', text: 'change files in /Users/me/proj' };

/** What the approvals line shows: null while hidden. */
function approvalsView(app) {
  const ui = app.ui;
  if (ui.approvals.hidden) return null;
  return {
    items: ui.approvalList.children.map((item) => item.textContent),
    revoke: { text: ui.approvalRevoke.textContent, disabled: ui.approvalRevoke.disabled },
  };
}

test('the approvals in force show on one quiet line with Take back, which sends approval.revoke; empty hides it', () => {
  const app = makeApp({ live: true });
  app.render();
  assert.equal(approvalsView(app), null);
  app.onJson({ type: 'approvals', approvals: [NOTES_APPROVAL, WRITE_APPROVAL] });
  assert.deepEqual(approvalsView(app), {
    items: [
      'Allowed for this session: work in Notes in the background with its own cursor',
      'Allowed by the approval setting: change files in /Users/me/proj',
    ],
    revoke: { text: 'Take back', disabled: false },
  });
  app.approvals.revoke();
  assert.deepEqual(app.conn.sent.filter((m) => m.type === 'approval.revoke').map(checkMessage), [{ type: 'approval.revoke' }]);
  assert.deepEqual(approvalsView(app).revoke, { text: 'Taking back...', disabled: true });
  app.approvals.revoke(); // one is on its way
  assert.equal(app.conn.sent.filter((m) => m.type === 'approval.revoke').length, 1);
  app.onJson({ type: 'approvals', approvals: [] });
  assert.equal(approvalsView(app), null);
});

test('an approval text with markup is literal text; Take back without a connection says so', () => {
  const markup = 'work in <b>Notes</b><img src=x onerror="alert(1)">';
  const app = makeApp({ live: true, open: false });
  app.onJson({ type: 'approvals', approvals: [{ ...NOTES_APPROVAL, text: markup }] });
  assert.equal(approvalsView(app).items[0], `Allowed for this session: ${markup}`);
  assert.equal(app.ui.approvalList.children[0].children.length, 0);
  app.approvals.revoke();
  assert.match(app.ui.notice.textContent, /nothing was taken back/);
  assert.deepEqual(approvalsView(app).revoke, { text: 'Take back', disabled: false });
  app.onLinkStatus('reconnecting');
  assert.equal(approvalsView(app).revoke.disabled, true);
});

test('welcome.sync brings the approvals back, an absent list hides them, and a lost socket offers Take back again', () => {
  const app = makeApp({ live: true });
  const welcome = (approvals) => app.onWelcome({ ...WELCOME, resumed: false, sync: { ...WELCOME.sync, ...(approvals === undefined ? {} : { approvals }) } });
  welcome([NOTES_APPROVAL]);
  assert.deepEqual(approvalsView(app).items, ['Allowed for this session: work in Notes in the background with its own cursor']);
  app.approvals.revoke();
  app.onSocketLost();
  assert.deepEqual(approvalsView(app).revoke, { text: 'Take back', disabled: false });
  welcome(undefined);
  assert.equal(approvalsView(app), null);
});

test('an Apply restart drops the approvals given for the old session; the new welcome lists only those that still hold', () => {
  const app = makeApp({ live: true });
  const settingApproval = { access: 'write', until: 'setting', text: 'every write job starts without asking' };
  app.onJson({ type: 'approvals', approvals: [NOTES_APPROVAL, settingApproval] });
  app.onJson(SETTINGS_EXAMPLE);
  app.settings.draft.language = 'fr-FR';
  app.settings.apply();
  app.onJson({ type: 'settings.result', status: 'restarting', revision: 3 });
  assert.equal(approvalsView(app), null); // the old session's list no longer says what holds
  app.onSocketLost();
  app.onLinkStatus('reconnecting', { inMs: 500, code: CLOSE_SERVICE_RESTART });
  assert.equal(approvalsView(app), null);

  // The approval setting is a start flag, so the restarted brain still lists it; the session approval is gone.
  app.onLinkStatus('open', { ...WELCOME, session_id: 's-2', sync: { ...WELCOME.sync, approvals: [settingApproval] } });
  assert.deepEqual(approvalsView(app), {
    items: ['Allowed by the approval setting: every write job starts without asking'],
    revoke: { text: 'Take back', disabled: false },
  });

  // A restarted brain with no approval in force: the line is gone.
  app.onJson({ type: 'approvals', approvals: [NOTES_APPROVAL] });
  app.onSocketLost();
  app.onLinkStatus('reconnecting', { inMs: 500, code: CLOSE_SERVICE_RESTART });
  app.onLinkStatus('open', { ...WELCOME, session_id: 's-3', sync: { ...WELCOME.sync, approvals: [] } });
  assert.equal(approvalsView(app), null);
});

test('an Apply restart that never comes back shows no permission of the old session', () => {
  const app = makeApp({ live: true });
  app.onJson({ type: 'approvals', approvals: [NOTES_APPROVAL] });
  app.onJson(SETTINGS_EXAMPLE);
  app.settings.draft.language = 'fr-FR';
  app.settings.apply();
  app.onJson({ type: 'settings.result', status: 'restarting', revision: 3 });
  app.onSocketLost();
  app.onLinkStatus('reconnecting', { inMs: 500, code: CLOSE_SERVICE_RESTART });
  app.onLinkStatus('failed', 'The brain is gone.');
  assert.equal(approvalsView(app), null);
});

// ---- Jarvis's cursor ----

/** A cursor message, checked against the protocol's required fields. */
function cursor(phase, label, { jobId = 'job-1', mode = 'background', window: target, ...extra } = {}) {
  const message = { type: 'cursor', job_id: jobId, phase, mode, x: 812, y: 344, label, ...extra };
  if (target !== undefined) message.window = target;
  for (const field of PROTOCOL.$defs.cursor.required) assert.ok(field in message, `cursor lacks ${field}`);
  return message;
}

const NOTES_WINDOW = { id: 4711, app: 'Notes', bundle_id: 'com.apple.Notes', x: 300, y: 80, w: 900, h: 640 };
const cursorLine = (app) => (app.ui.taskCursor.hidden ? null : app.ui.taskCursor.textContent);

test('the cursor line shows the action begun and its app, replaces itself, and clears when the job ends', () => {
  const app = taskApp({ live: true });
  app.onJson(task('started', 'add milk to my shopping list', { access: CONTROL_ACCESS, app: 'Notes' }));
  assert.equal(cursorLine(app), null);
  app.onJson(cursor('begin', 'click at 512, 300', { window: NOTES_WINDOW }));
  assert.equal(cursorLine(app), 'Jarvis: click at 512, 300 in Notes');
  app.onJson(cursor('end', 'click at 512, 300', { window: NOTES_WINDOW, outcome: 'done' }));
  assert.equal(cursorLine(app), 'Jarvis: click at 512, 300 in Notes');
  app.onJson(cursor('begin', 'type 12 characters', { window: NOTES_WINDOW }));
  assert.equal(cursorLine(app), 'Jarvis: type 12 characters in Notes');
  assert.equal(app.ui.transcript.children.length, 0); // a status line, not a transcript line per action
  app.onJson(task('done', 'Added milk.'));
  assert.equal(cursorLine(app), null);

  // A dry run has no window; a cursor for a job that is not running changes nothing.
  app.onJson(task('started', 'open the calendar', { jobId: 'job-2', access: CONTROL_ACCESS, dry_run: true }));
  app.onJson(cursor('begin', 'would click at 640, 415', { jobId: 'job-2', mode: 'dry-run' }));
  assert.equal(cursorLine(app), 'Jarvis: would click at 640, 415');
  const info = mock.method(console, 'info', () => {});
  app.onJson(cursor('begin', 'click at 1, 1', { jobId: 'job-1' }));
  info.mock.restore();
  assert.equal(info.mock.callCount(), 1);
  assert.equal(cursorLine(app), 'Jarvis: would click at 640, 415');
  app.onJson(task('stopped', 'Stopped: you moved the mouse.', { jobId: 'job-2' }));
  assert.equal(cursorLine(app), null);
});

test('history ignores stale searches, restores a complete chat with its preview and keeps temporary chats out', async () => {
  const app = makeApp();
  app.conn.welcome = { ...WELCOME, caps: { ...WELCOME.caps, history: true } };
  app.conn.newSession = () => {};
  app.history.list();
  const stale = app.history.pending.request;
  app.ui.historySearch.value = 'notes';
  app.history.list();
  const request = app.history.pending.request;
  app.onJson({ type: 'history.result', request: stale, action: 'error', error: 'Late' });
  assert.equal(app.history.pending.request, request);
  app.onJson({ type: 'history.result', request, action: 'list', items: [
    { id: 'saved', title: '<b>Notes</b>', count: 1, updated: 1, pictures: true },
  ] });
  const open = app.ui.historyList.firstElementChild.firstElementChild;
  assert.ok(open.textContent.startsWith('<b>Notes</b>'));
  open.click();
  const reply = { type: 'history.result', request: app.history.pending.request, chat: 'saved' };
  app.onJson({ ...reply, action: 'line', line: { id: '7', role: 'typed', text: 'Notes', cut: false, image: '/9j/2Q==' } });
  assert.equal(app.lines.size, 0);
  const old = globalThis.window;
  try {
    globalThis.window = { confirm: () => true };
    app.onJson({ ...reply, action: 'open' });
    assert.ok(app.lines.get('archive:7').querySelector('.chat-image'));
    app.sendLiveStart();
    assert.deepEqual(app.conn.sent.at(-1), { type: 'live.start', chat: 'saved', fresh: true });
    await app.newChat({ temporary: true });
    app.sendLiveStart();
    assert.deepEqual(app.conn.sent.at(-1), { type: 'live.start', fresh: true, temporary: true });
  } finally {
    globalThis.window = old;
  }
});

test('insight panels filter and sort without reassigning spoken row numbers', () => {
  const card = insightCard({ title: 'Work', kind: 'chart', rows: [['First', '-3'], ['Second', '8']] });
  const [, controls, list] = card.childNodes;
  const [filter, sort] = controls.childNodes;
  assert.equal(list.childNodes[0].value, 1);
  sort.click();
  assert.equal(list.childNodes[0].value, 2);
  filter.value = 'first';
  filter.dispatch('input');
  assert.equal(list.childNodes.length, 1);
  assert.equal(list.childNodes[0].value, 1);
  assert.equal(insightCard({title: 'Bad', kind: 'chart', rows: [['x', 'Infinity']]}), null);
  assert.equal(insightCard({title: 'Bad', kind: 'html', rows: [['x', '1']]}), null);
});
