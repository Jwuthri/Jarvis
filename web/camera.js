// The camera: one video track from getUserMedia, JPEG frames with a long edge of at most LONG_EDGE px
// sent as kind 3 at the brain's camera_fps, and the stream itself for the page's small preview. The
// camera is off until the user turns it on; nothing is kept between uses. Frames stay in memory and are
// never logged.
//
// CameraPacer is pure and takes its clock as an argument. Camera takes the browser parts it uses (a
// "platform") as an argument, so node can drive it with a fake getUserMedia, frame reader and encoder.
import { JPEG_QUALITY, LONG_EDGE, PACE_MARGIN, canvasBytes, nextFrameId, scaledSize } from './capture.js';

// The pacer runs at the mic chunk rate and the brain shares at most a few frames per second between the
// sources, so asking the camera for more than 5 fps only costs CPU. 1280 x 720 is above the 1024 px long
// edge the frames are scaled to; "ideal" lets a camera that cannot do it open at its own size.
export const CAMERA_CONSTRAINTS = Object.freeze({
  video: { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { max: 5 } },
  audio: false,
});

/**
 * When to send a camera frame: at most one per 1/camera_fps (with the jitter margin of the screen gate),
 * none while camera_fps is 0. A camera image changes with every frame (noise, light), so there is no
 * change gate. Times are milliseconds on one monotonic clock, passed in by the caller.
 */
export class CameraPacer {
  constructor() {
    this._fps = 0;
    this._lastSentAt = null;
  }

  /** Apply a capture.pace (or welcome.sync.pace); only camera_fps is used. */
  setPace({ camera_fps: fps }) {
    if (!(fps >= 0)) throw new RangeError(`bad pace: camera_fps ${fps}`);
    this._fps = fps;
  }

  due(nowMs) {
    if (this._fps <= 0) return false;
    return this._lastSentAt === null || nowMs - this._lastSentAt >= (PACE_MARGIN * 1000) / this._fps;
  }

  markSent(nowMs) {
    this._lastSentAt = nowMs;
  }
}

/** The camera cannot be used in this browser, or it gave no video track. The message is for the user. */
export class CameraRefused extends Error {
  constructor(message) {
    super(message);
    this.name = 'CameraRefused';
  }
}

/** An encoder that draws a VideoFrame at width x height on one reused canvas and returns JPEG bytes. */
function canvasJpegEncoder() {
  const canvas = new OffscreenCanvas(1, 1);
  const context = canvas.getContext('2d', { alpha: false });
  return async (frame, width, height) => {
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
      // Resizing resets the context state.
      context.imageSmoothingQuality = 'high';
    }
    // drawImage copies synchronously, before the first await, so the frame may be closed afterwards.
    context.drawImage(frame, 0, 0, width, height);
    return canvasBytes(canvas, 'image/jpeg', JPEG_QUALITY);
  };
}

/** The real browser parts. Frames are read with MediaStreamTrackProcessor, as for the shared window. */
export const BROWSER_CAMERA = Object.freeze({
  available: () => typeof MediaStreamTrackProcessor !== 'undefined' && typeof OffscreenCanvas !== 'undefined'
    && typeof navigator.mediaDevices?.getUserMedia === 'function',
  getUserMedia: (constraints) => navigator.mediaDevices.getUserMedia(constraints),
  frameReader: (track) => new MediaStreamTrackProcessor({ track }).readable.getReader(),
  jpegEncoder: canvasJpegEncoder,
  now: () => performance.now(),
});

/** One open camera. */
export class Camera {
  /**
   * Open the default camera. Must run from a click. Rejects with CameraRefused when this browser cannot
   * read camera frames or gave no video track, and with the browser's error when the user or the system
   * refused the camera.
   * @param {{onEnded: () => void, onError: (err: Error) => void}} handlers
   *   onEnded: the camera went away (unplugged, or taken by the system).
   *   onError: reading or encoding frames failed; the camera is unusable and must be stopped.
   */
  static async open(handlers, platform = BROWSER_CAMERA) {
    if (!platform.available()) throw new CameraRefused('This browser cannot read camera frames. Use Chrome on desktop.');
    const stream = await platform.getUserMedia(CAMERA_CONSTRAINTS);
    const [track] = stream.getVideoTracks();
    if (track === undefined) {
      for (const t of stream.getTracks()) t.stop();
      throw new CameraRefused('The browser opened no camera picture, so the camera stays off.');
    }
    try {
      return new Camera(stream, track, handlers, platform);
    } catch (err) {
      for (const t of stream.getTracks()) t.stop();
      throw err;
    }
  }

  constructor(stream, track, { onEnded, onError }, platform) {
    // The page shows this stream in its preview while the camera is on.
    this.stream = stream;
    this._track = track;
    this._onError = onError;
    this._now = platform.now;
    this.label = track.label || 'camera';
    this._pacer = new CameraPacer();
    this._encode = platform.jpegEncoder();
    this._frameId = 0;
    this._latest = null;
    this._encoding = false;
    this._stopped = false;
    this._onEndedEvent = () => {
      if (!this._stopped) onEnded();
    };
    track.addEventListener('ended', this._onEndedEvent);
    this._reader = platform.frameReader(track);
    this._pump();
  }

  setPace(pace) {
    this._pacer.setPace(pace);
  }

  /**
   * Send a frame when the pace allows one; call it often (every mic chunk). The newest frame is encoded
   * and passed to offer(frameId, jpegBytes), which returns true if it queued the frame for sending.
   */
  poll(offer) {
    const now = this._now();
    if (this._stopped || this._encoding || this._latest === null || !this._pacer.due(now)) return;
    const frame = this._latest;
    const { width, height } = scaledSize(frame.displayWidth, frame.displayHeight);
    this._encoding = true;
    this._encode(frame, width, height).then(
      (jpeg) => {
        this._encoding = false;
        if (this._stopped || !offer(this._frameId, jpeg)) return;
        this._pacer.markSent(this._now());
        this._frameId = nextFrameId(this._frameId);
      },
      (err) => {
        this._encoding = false;
        if (!this._stopped) this._onError(err);
      },
    );
  }

  /** Turn the camera off: the reader, the newest frame and every track of the stream are released. */
  stop() {
    if (this._stopped) return;
    this._stopped = true;
    this._track.removeEventListener('ended', this._onEndedEvent);
    this._reader.cancel().catch((err) => console.warn('closing the camera frame reader failed:', err.message));
    this._latest?.close();
    this._latest = null;
    for (const track of this.stream.getTracks()) track.stop();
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
