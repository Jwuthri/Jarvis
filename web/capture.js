// Screen sharing (design section 3, "Frames and snapshots"): one window or browser tab from
// getDisplayMedia, a change gate on a 32x18 grayscale thumbnail, JPEG frames at about 1024 px on the long
// edge, and native-resolution snapshots for look_closely. The brain sets the pace (capture.pace); this
// module never sends faster than screen_fps and sends nothing when it is 0. Image bytes stay in memory
// and are never logged.
//
// The decision logic (scaledSize, thumbnailLuma, lumaDifference, nextFrameId, FrameGate, imageType,
// encodeSnapshot) is pure and takes its clock or encoder as an argument, so node can test it.
// ScreenShare is the browser part.
import { U16_MAX } from './framing.js';

export const GATE_INTERVAL_MS = 250;
export const THUMB_WIDTH = 32;
export const THUMB_HEIGHT = 18;
// Mean absolute luma difference from the last sent frame, as a fraction of full scale, above which the
// screen counts as changed.
export const CHANGE_THRESHOLD = 0.015;
// Measured on 2026-12-19: every image costs the same 323 tokens whatever its size, and 1024 px is the
// smallest long edge at which 14-16 px UI text is read reliably; larger frames only add bytes.
export const LONG_EDGE = 1024;
export const JPEG_QUALITY = 0.6;
// The brain measures the gap between frames when the last piece arrives, so queueing and network jitter
// can make two frames sent exactly 1/screen_fps apart arrive closer than that and be dropped. Keeping
// 10% above the minimum gap absorbs that jitter.
export const PACE_MARGIN = 1.1;
// Snapshots (look_closely) are read by a vision model that needs every pixel of small code text, so they
// keep the native resolution up to this long edge. PNG is lossless; above SNAPSHOT_PNG_MAX_BYTES the
// snapshot is re-encoded as JPEG. SNAPSHOT_MAX_BYTES is what the sender (2 pieces of 8 KB per 20 ms tick)
// can upload within the brain's transfer window (x-binary kind 5 limits.transfer_s) with room to spare;
// a larger image would only time out, so it is refused at once.
export const SNAPSHOT_LONG_EDGE = 3072;
export const SNAPSHOT_PNG_MAX_BYTES = 4 * 1024 * 1024;
export const SNAPSHOT_JPEG_QUALITY = 0.9;
export const SNAPSHOT_MAX_BYTES = 5 * 1000 * 1000;
// The gate samples at 4 Hz, so asking the capturer for more than 5 fps only costs CPU.
const CAPTURE_MAX_FPS = 5;
// Without a size constraint Chrome caps display capture below the native size of a large Retina window
// and scales the frames down; snapshots need the native pixels.
const CAPTURE_MAX_EDGE = 4096;
// The options for getDisplayMedia. Exported so node can check them.
export const DISPLAY_MEDIA_OPTIONS = Object.freeze({
  video: { displaySurface: 'window', frameRate: { max: CAPTURE_MAX_FPS }, width: { max: CAPTURE_MAX_EDGE }, height: { max: CAPTURE_MAX_EDGE } },
  audio: false,
  monitorTypeSurfaces: 'exclude',
  // Sharing the Jarvis tab itself would only show the model its own transcript.
  selfBrowserSurface: 'exclude',
  // The label and the surface check are taken once, at start; switching sources mid-share would bypass
  // both.
  surfaceSwitching: 'exclude',
});
const SHAREABLE_SURFACES = new Set(['window', 'browser']);

/** Output size for a source of width x height: long edge at most longEdge, aspect kept, never upscaled. */
export function scaledSize(width, height, longEdge = LONG_EDGE) {
  if (!(width > 0 && height > 0)) throw new RangeError(`source size ${width}x${height} must be positive`);
  const scale = Math.min(1, longEdge / Math.max(width, height));
  return { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)) };
}

/** Rec. 601 luma (0..255) of each pixel of RGBA bytes, as getImageData returns them. */
export function thumbnailLuma(rgba) {
  if (rgba.length === 0 || rgba.length % 4 !== 0) throw new RangeError(`RGBA data of ${rgba.length} bytes is not whole pixels`);
  const luma = new Float32Array(rgba.length / 4);
  for (let i = 0; i < luma.length; i++) {
    const p = i * 4;
    luma[i] = 0.299 * rgba[p] + 0.587 * rgba[p + 1] + 0.114 * rgba[p + 2];
  }
  return luma;
}

/** Mean absolute difference of two luma thumbnails as a fraction of full scale (0..1). */
export function lumaDifference(a, b) {
  if (a.length !== b.length || a.length === 0) throw new RangeError(`thumbnails of ${a.length} and ${b.length} pixels cannot be compared`);
  let sum = 0;
  for (let i = 0; i < a.length; i++) sum += Math.abs(a[i] - b[i]);
  return sum / (a.length * 255);
}

/** The frame id after id: a u16 that wraps from 65535 to 0. */
export function nextFrameId(id) {
  return (id + 1) & U16_MAX;
}

/**
 * When to send a screen frame. Times are milliseconds on one monotonic clock, passed in by the caller.
 * Use: if wantsThumbnail(now), draw a thumbnail and ask reason(now, thumb); if a reason comes back,
 * encode and queue the frame, then call markSent with the time it was queued and the same thumbnail.
 */
export class FrameGate {
  constructor() {
    this._fps = 0;
    this._heartbeatMs = Infinity;
    this._lastSentAt = null;
    this._lastThumb = null;
    this._lastCheckAt = -Infinity;
    // One forced frame when sharing starts.
    this._forced = true;
  }

  /** Apply a capture.pace (or welcome.sync.pace). When frames resume after a pause, the next one is forced. */
  setPace({ screen_fps: fps, heartbeat_s: heartbeatS }) {
    if (!(fps >= 0) || !(heartbeatS > 0)) throw new RangeError(`bad pace: screen_fps ${fps}, heartbeat_s ${heartbeatS}`);
    // The model may have missed what happened on screen while frames were paused (halt, reconnect,
    // a new live run), so it gets the current view as soon as frames are allowed again.
    if (this._fps === 0 && fps > 0) this._forced = true;
    this._fps = fps;
    this._heartbeatMs = heartbeatS * 1000;
  }

  /** Make the next allowed frame a forced one, whatever the screen did. */
  force() {
    this._forced = true;
  }

  /**
   * True when a thumbnail check is due: the pace allows a frame now and GATE_INTERVAL_MS passed since
   * the last check. A true answer counts as a check.
   */
  wantsThumbnail(nowMs) {
    if (this._fps <= 0) return false;
    if (this._lastSentAt !== null && nowMs - this._lastSentAt < (PACE_MARGIN * 1000) / this._fps) return false;
    if (nowMs - this._lastCheckAt < GATE_INTERVAL_MS) return false;
    this._lastCheckAt = nowMs;
    return true;
  }

  /** Why a frame with this thumbnail should be sent now ("start", "change", "heartbeat"), or null. */
  reason(nowMs, thumb) {
    if (this._forced) return 'start';
    if (lumaDifference(thumb, this._lastThumb) > CHANGE_THRESHOLD) return 'change';
    if (nowMs - this._lastSentAt >= this._heartbeatMs) return 'heartbeat';
    return null;
  }

  markSent(nowMs, thumb) {
    this._lastSentAt = nowMs;
    this._lastThumb = thumb;
    this._forced = false;
  }
}

/** "image/png" or "image/jpeg" from the leading magic bytes, or null for anything else. */
export function imageType(bytes) {
  const png = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
  if (bytes.length >= png.length && png.every((b, i) => bytes[i] === b)) return 'image/png';
  if (bytes.length >= 3 && bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) return 'image/jpeg';
  return null;
}

/**
 * Encode a snapshot already drawn at its final size. encode(type, quality) returns the image bytes.
 * PNG first; JPEG at SNAPSHOT_JPEG_QUALITY when the PNG is over SNAPSHOT_PNG_MAX_BYTES.
 * @returns {Promise<{type: string, bytes: Uint8Array}>}
 * @throws {SnapshotFailed} when the result is still over SNAPSHOT_MAX_BYTES.
 */
export async function encodeSnapshot(encode) {
  let type = 'image/png';
  let bytes = await encode(type);
  if (bytes.byteLength > SNAPSHOT_PNG_MAX_BYTES) {
    type = 'image/jpeg';
    bytes = await encode(type, SNAPSHOT_JPEG_QUALITY);
  }
  if (bytes.byteLength > SNAPSHOT_MAX_BYTES) {
    throw new SnapshotFailed(`the snapshot is too large to send (${bytes.byteLength} bytes)`);
  }
  return { type, bytes };
}

/** Encode a canvas, and check that the browser produced the requested format. */
export async function canvasBytes(canvas, type, quality) {
  const blob = await canvas.convertToBlob(quality === undefined ? { type } : { type, quality });
  const bytes = new Uint8Array(await blob.arrayBuffer());
  const found = imageType(bytes);
  if (blob.type !== type || found !== type) throw new Error(`the browser encoded "${blob.type}" (${found ?? 'unknown'} bytes), not ${type}`);
  return bytes;
}

/** A snapshot could not be taken. The message is short and plain, because the voice model may say it. */
export class SnapshotFailed extends Error {
  constructor(message) {
    super(message);
    this.name = 'SnapshotFailed';
  }
}

/** The user picked something this phase does not share (a whole screen), or the browser cannot share. */
export class ShareRefused extends Error {
  constructor(message) {
    super(message);
    this.name = 'ShareRefused';
  }
}

/**
 * One shared window or tab. Frames are read from the track with MediaStreamTrackProcessor rather than
 * drawn from a <video> element, because the Jarvis tab is usually hidden while the user works in the
 * shared window, and a hidden page's video element is not a reliable frame source.
 */
export class ScreenShare {
  /**
   * Ask the user for a window. Must run from a click. Rejects with ShareRefused when the user picked
   * a whole screen, and with the browser's error when the picker was cancelled or capture failed.
   * @param {{onEnded: () => void, onError: (err: Error) => void}} handlers
   *   onEnded: the user stopped sharing from Chrome's own bar, or the source closed.
   *   onError: reading or encoding frames failed; the share is unusable and must be stopped.
   */
  static async open(handlers) {
    if (typeof MediaStreamTrackProcessor === 'undefined' || typeof OffscreenCanvas === 'undefined') {
      throw new ShareRefused('This browser cannot read frames from a shared window. Use Chrome on desktop.');
    }
    const stream = await navigator.mediaDevices.getDisplayMedia(DISPLAY_MEDIA_OPTIONS);
    const [track] = stream.getVideoTracks();
    const settings = track.getSettings();
    if (!SHAREABLE_SURFACES.has(settings.displaySurface)) {
      for (const t of stream.getTracks()) t.stop();
      const what = settings.displaySurface === 'monitor' ? 'a whole screen' : `a source of type "${settings.displaySurface}"`;
      throw new ShareRefused(`Only a window or a browser tab may be shared in this phase. You picked ${what}, so nothing was shared.`);
    }
    try {
      return new ScreenShare(track, settings, handlers);
    } catch (err) {
      track.stop();
      throw err;
    }
  }

  constructor(track, settings, { onEnded, onError }) {
    this._track = track;
    this._onError = onError;
    this.surface = settings.displaySurface;
    this.label = track.label || (this.surface === 'browser' ? 'browser tab' : 'window');
    // The source size in pixels, for media.state; Chrome reports it for display capture.
    this.width = Number.isInteger(settings.width) && settings.width > 0 ? settings.width : null;
    this.height = Number.isInteger(settings.height) && settings.height > 0 ? settings.height : null;
    this._gate = new FrameGate();
    this._frameId = 0;
    this._latest = null;
    this._encoding = false;
    this._stopped = false;
    // Not willReadFrequently: that makes a CPU canvas, onto which the browser would first copy the whole
    // full-resolution frame. A GPU canvas scales on the GPU and reads back only the 32x18 thumbnail.
    this._thumbContext = new OffscreenCanvas(THUMB_WIDTH, THUMB_HEIGHT).getContext('2d');
    this._thumbContext.imageSmoothingQuality = 'high';
    this._canvas = new OffscreenCanvas(1, 1);
    this._context = this._canvas.getContext('2d', { alpha: false });
    this._onEndedEvent = () => {
      if (!this._stopped) onEnded();
    };
    track.addEventListener('ended', this._onEndedEvent);
    this._reader = new MediaStreamTrackProcessor({ track }).readable.getReader();
    this._pump();
  }

  setPace(pace) {
    this._gate.setPace(pace);
  }

  forceFrame() {
    this._gate.force();
  }

  /**
   * Run the change gate once; call it often (every mic chunk). When a frame is due it is encoded and
   * passed to offer(frameId, jpegBytes), which returns true if it queued the frame for sending.
   */
  poll(offer) {
    const now = performance.now();
    if (this._stopped || this._encoding || this._latest === null || !this._gate.wantsThumbnail(now)) return;
    const frame = this._latest;
    this._thumbContext.drawImage(frame, 0, 0, THUMB_WIDTH, THUMB_HEIGHT);
    const thumb = thumbnailLuma(this._thumbContext.getImageData(0, 0, THUMB_WIDTH, THUMB_HEIGHT).data);
    if (this._gate.reason(now, thumb) === null) return;
    const { width, height } = scaledSize(frame.displayWidth, frame.displayHeight);
    if (this._canvas.width !== width || this._canvas.height !== height) {
      this._canvas.width = width;
      this._canvas.height = height;
      // Resizing resets the context state.
      this._context.imageSmoothingQuality = 'high';
    }
    this._context.drawImage(frame, 0, 0, width, height);
    this._encoding = true;
    this._encode().then(
      (jpeg) => {
        this._encoding = false;
        if (this._stopped || !offer(this._frameId, jpeg)) return;
        this._gate.markSent(performance.now(), thumb);
        this._frameId = nextFrameId(this._frameId);
      },
      (err) => {
        this._encoding = false;
        if (!this._stopped) this._onError(err);
      },
    );
  }

  /**
   * The newest frame of the shared window at native resolution (long edge capped at SNAPSHOT_LONG_EDGE),
   * encoded by encodeSnapshot. Rejects with SnapshotFailed when there is nothing to snapshot, and with
   * the browser's error when drawing or encoding failed.
   * @returns {Promise<{type: string, bytes: Uint8Array, width: number, height: number}>}
   */
  async snapshot() {
    if (this._stopped) throw new SnapshotFailed('window sharing has stopped');
    const frame = this._latest;
    if (frame === null) throw new SnapshotFailed('the shared window has not sent a picture yet');
    const { width, height } = scaledSize(frame.displayWidth, frame.displayHeight, SNAPSHOT_LONG_EDGE);
    // A canvas of its own, dropped after encoding: at native size it holds tens of megabytes.
    const canvas = new OffscreenCanvas(width, height);
    const context = canvas.getContext('2d', { alpha: false });
    context.imageSmoothingQuality = 'high';
    // drawImage copies synchronously, so _pump closing this frame afterwards cannot affect the snapshot.
    context.drawImage(frame, 0, 0, width, height);
    const { type, bytes } = await encodeSnapshot((format, quality) => canvasBytes(canvas, format, quality));
    return { type, bytes, width, height };
  }

  stop() {
    if (this._stopped) return;
    this._stopped = true;
    this._track.removeEventListener('ended', this._onEndedEvent);
    this._reader.cancel().catch((err) => console.warn('closing the screen frame reader failed:', err.message));
    this._latest?.close();
    this._latest = null;
    this._track.stop();
  }

  _encode() {
    return canvasBytes(this._canvas, 'image/jpeg', JPEG_QUALITY);
  }

  /** Keep only the newest frame from the track; every older one is closed at once to free its buffer. */
  async _pump() {
    try {
      for (;;) {
        const { value, done } = await this._reader.read();
        if (done) return;
        if (this._stopped) {
          value.close();
          return;
        }
        this._latest?.close();
        this._latest = value;
      }
    } catch (err) {
      if (!this._stopped) this._onError(err);
    }
  }
}
