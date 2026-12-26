// WebSocket connection to the brain: hello/welcome, ping/RTT, reconnect with the same session_id for
// 60 s with backoff, close-code handling, and JSON / binary dispatch.
import { FramingError, PROTOCOL_VERSION, decodeFrame } from './framing.js';

export const PING_INTERVAL_MS = 5000;
export const RECONNECT_WINDOW_MS = 60000;
const BACKOFF_FIRST_MS = 500;
const BACKOFF_MAX_MS = 5000;

// Close codes after which reconnecting cannot help. Each message tells the user what to do.
export const FATAL_CLOSE_MESSAGES = Object.freeze({
  4400: 'This page and the brain speak different protocol versions. Reload the page; if that does not help, restart the brain so both come from the same version.',
  4401: 'The brain rejected the access token, or the page did not say hello in time. Open the exact URL the brain printed at start (it ends with #t=...).',
  4403: 'The brain refused this page because of its address. Open it as http://localhost:PORT/ or http://127.0.0.1:PORT/, not under another host name.',
  4409: 'Another Jarvis tab or client took over this session. Close the other one and reload this page to take it back.',
});

/**
 * handlers: onStatus(status, detail), onJson(message), onFrame(frame), onRtt(ms), onSocketLost(wasWelcomed).
 * Status values passed to onStatus:
 *   "connecting"   opening the first socket
 *   "open"         welcome received; detail is the welcome message
 *   "reconnecting" socket lost, retrying; detail is {inMs}
 *   "failed"       given up; detail is the user-facing message
 */
export class Connection {
  constructor({ url, token, version, micRates, handlers, WebSocketImpl = globalThis.WebSocket, nowMs = () => performance.now() }) {
    this.url = url;
    this.token = token;
    this.version = version;
    this.micRates = micRates;
    this.handlers = handlers;
    this.WebSocketImpl = WebSocketImpl;
    this.nowMs = nowMs;
    this.sessionId = null;
    this.welcome = null;
    this._ws = null;
    this._pingTimer = null;
    this._retryTimer = null;
    this._attempt = 0;
    this._deadline = null;
    this._failed = false;
  }

  /** The socket when it is open and welcomed, else null. */
  get socket() {
    return this.welcome !== null && this._ws !== null && this._ws.readyState === this.WebSocketImpl.OPEN ? this._ws : null;
  }

  start() {
    this.handlers.onStatus('connecting', null);
    this._open();
  }

  /** Retire the socket and its callbacks before requesting a new protocol session. */
  newSession() {
    const old = this._ws;
    this._ws = null;
    clearInterval(this._pingTimer);
    clearTimeout(this._retryTimer);
    this.welcome = null;
    this.sessionId = null;
    this._deadline = null;
    this._attempt = 0;
    old?.close();
    this.handlers.onSocketLost(true);
    this.start();
  }

  /** Send one JSON message. Returns false when there is no welcomed socket to send it on. */
  sendJson(message) {
    const ws = this.socket;
    if (ws === null) return false;
    ws.send(JSON.stringify(message));
    return true;
  }

  _open() {
    const ws = new this.WebSocketImpl(this.url);
    ws.binaryType = 'arraybuffer';
    this._ws = ws;
    ws.onopen = () => {
      if (ws !== this._ws) return;
      const hello = {
        type: 'hello',
        v: PROTOCOL_VERSION,
        token: this.token,
        client: { kind: 'web', version: this.version, tools: [] },
        mic_rates: this.micRates,
      };
      if (this.sessionId !== null) hello.session_id = this.sessionId;
      ws.send(JSON.stringify(hello));
    };
    ws.onmessage = (event) => {
      if (ws !== this._ws) return;
      if (typeof event.data === 'string') this._onText(event.data);
      else this._onBinary(event.data);
    };
    ws.onclose = (event) => {
      if (ws === this._ws) this._onClose(event.code, event.reason);
    };
    // A failed socket fires "error" and then "close"; only the close handler is needed.
  }

  _onText(text) {
    let message;
    try {
      message = JSON.parse(text);
    } catch (err) {
      console.error('brain sent text that is not JSON:', err.message);
      return;
    }
    if (message === null || typeof message !== 'object' || typeof message.type !== 'string') {
      console.error('brain sent a JSON value without a string "type":', message);
      return;
    }
    if (message.type === 'welcome') {
      this.welcome = message;
      this.sessionId = message.session_id;
      this._attempt = 0;
      this._deadline = null;
      this._startPing();
      this.handlers.onStatus('open', message);
      return;
    }
    if (message.type === 'pong') {
      this.handlers.onRtt((this.nowMs() * 1000 - message.t_us) / 1000);
      return;
    }
    this.handlers.onJson(message);
  }

  _onBinary(data) {
    let frame;
    try {
      frame = decodeFrame(data);
    } catch (err) {
      if (!(err instanceof FramingError)) throw err;
      console.error('brain sent a bad binary frame:', err.message);
      return;
    }
    this.handlers.onFrame(frame);
  }

  _startPing() {
    clearInterval(this._pingTimer);
    this._pingTimer = setInterval(() => {
      this.sendJson({ type: 'ping', t_us: Math.round(this.nowMs() * 1000) });
    }, PING_INTERVAL_MS);
  }

  _onClose(code, reason) {
    clearInterval(this._pingTimer);
    this._pingTimer = null;
    const wasWelcomed = this.welcome !== null;
    this.welcome = null;
    this._ws = null;
    this.handlers.onSocketLost(wasWelcomed);
    if (this._failed) return;
    const fatal = FATAL_CLOSE_MESSAGES[code];
    if (fatal !== undefined) {
      this._fail(reason ? `${fatal} (brain said: ${reason})` : fatal);
      return;
    }
    const now = this.nowMs();
    if (this._deadline === null) this._deadline = now + RECONNECT_WINDOW_MS;
    const delay = Math.min(BACKOFF_FIRST_MS * 2 ** this._attempt, BACKOFF_MAX_MS);
    if (now + delay > this._deadline) {
      this._fail('Lost the connection to the brain for 60 s. Check that the brain is running, then reload the page.');
      return;
    }
    this._attempt += 1;
    this.handlers.onStatus('reconnecting', { inMs: delay, code });
    this._retryTimer = setTimeout(() => {
      this._retryTimer = null;
      this._open();
    }, delay);
  }

  _fail(message) {
    this._failed = true;
    clearTimeout(this._retryTimer);
    this.handlers.onStatus('failed', message);
  }
}
