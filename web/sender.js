// Audio-priority send scheduler (design section 3). Every 20 ms tick, driven by the mic worklet's chunks,
// sends the mic chunk first, then at most 2 queued image pieces, each only while the socket's
// bufferedAmount is under 24 KB. Snapshot pieces go before frame pieces. A newer frame replaces a queued
// frame of the same kind that has not started sending; a frame already partly sent is finished first,
// so the brain never sees a frame without its LAST piece unless the caller drops frames on purpose
// (dropFrames). Audio is never dropped or delayed by images.
//
// The sender assigns seq at send time, so a replaced frame leaves no gap that would look like loss.
import { FLAG_FIRST, FLAG_LAST, HEADER_SIZE, Kind, SeqCounter, U16_MAX, encodeFrame, monotonicMicros } from './framing.js';

export const MAX_PIECES_PER_TICK = 2;
export const MAX_PIECE_BYTES = 8192; // whole binary message, header included
export const MAX_BUFFERED_BYTES = 24 * 1024;
const MAX_PIECE_PAYLOAD = MAX_PIECE_BYTES - HEADER_SIZE;
const WS_OPEN = 1;

function checkStream(name, value) {
  if (!Number.isInteger(value) || value < 0 || value > U16_MAX) throw new RangeError(`${name} ${value} must be in 0..${U16_MAX}`);
}

function splitImage(kind, stream, bytes) {
  const data = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  if (data.byteLength === 0) throw new RangeError('image is empty');
  const pieces = [];
  for (let offset = 0; offset < data.byteLength; offset += MAX_PIECE_PAYLOAD) {
    const end = Math.min(offset + MAX_PIECE_PAYLOAD, data.byteLength);
    const flags = (offset === 0 ? FLAG_FIRST : 0) | (end === data.byteLength ? FLAG_LAST : 0);
    pieces.push({ flags, payload: data.subarray(offset, end) });
  }
  return { kind, stream, pieces, next: 0 };
}

export class Sender {
  /** @param {{nowUs?: () => bigint}} options  nowUs is the monotonic clock for frame headers. */
  constructor({ nowUs = monotonicMicros } = {}) {
    this._nowUs = nowUs;
    this._seq = new SeqCounter();
    this._snapshots = [];
    this._frames = [];
  }

  /** Number of image pieces still queued. */
  get queuedPieces() {
    let n = 0;
    for (const job of [...this._snapshots, ...this._frames]) n += job.pieces.length - job.next;
    return n;
  }

  /** Queue a screen or camera JPEG. It replaces a queued frame of the same kind that has not started. */
  enqueueFrame(kind, frameId, jpeg) {
    if (kind !== Kind.SCREEN && kind !== Kind.CAMERA) throw new RangeError(`frame kind ${kind} is not SCREEN or CAMERA`);
    checkStream('frame id', frameId);
    const job = splitImage(kind, frameId, jpeg);
    const waiting = this._frames.findIndex((queued, index) => queued.kind === kind && !(index === 0 && queued.next > 0));
    if (waiting === -1) this._frames.push(job);
    else this._frames[waiting] = job;
  }

  /**
   * Forget every queued frame of this kind, including one partly sent. Used when its pieces must not
   * reach the brain any more: sharing stopped, STOP, or the socket they were meant for is gone. The
   * brain discards an unfinished frame when a piece of another frame id arrives.
   */
  dropFrames(kind) {
    if (kind !== Kind.SCREEN && kind !== Kind.CAMERA) throw new RangeError(`frame kind ${kind} is not SCREEN or CAMERA`);
    this._frames = this._frames.filter((queued) => queued.kind !== kind);
  }

  /** Queue a snapshot image. Snapshots are never replaced and go before frames. */
  enqueueSnapshot(snapshotId, image) {
    checkStream('snapshot id', snapshotId);
    this._snapshots.push(splitImage(Kind.SNAPSHOT, snapshotId, image));
  }

  /** Forget the queued snapshot with this id, even if partly sent. Returns whether one was queued. */
  dropSnapshot(snapshotId) {
    const before = this._snapshots.length;
    this._snapshots = this._snapshots.filter((job) => job.stream !== snapshotId);
    return this._snapshots.length !== before;
  }

  /**
   * Forget every queued snapshot, including one partly sent, and return their ids so the caller can
   * tell the brain (snapshot.failed) instead of letting it wait for the LAST piece.
   */
  dropSnapshots() {
    const ids = this._snapshots.map((job) => job.stream);
    this._snapshots = [];
    return ids;
  }

  /**
   * One scheduler tick on an open socket. micPcm (ArrayBuffer of PCM16 LE) is sent first when given.
   * @returns {{audio: boolean, pieces: number}} what was sent.
   */
  tick(socket, micPcm) {
    if (socket.readyState !== WS_OPEN) throw new Error('Sender.tick needs an open socket');
    let audio = false;
    if (micPcm !== null) {
      socket.send(encodeFrame(Kind.MIC, micPcm, { seq: this._seq.next(Kind.MIC), tUs: this._nowUs() }));
      audio = true;
    }
    let pieces = 0;
    while (pieces < MAX_PIECES_PER_TICK && socket.bufferedAmount < MAX_BUFFERED_BYTES) {
      const queue = this._snapshots.length > 0 ? this._snapshots : this._frames;
      const job = queue[0];
      if (job === undefined) break;
      const piece = job.pieces[job.next];
      job.next += 1;
      if (job.next === job.pieces.length) queue.shift();
      socket.send(
        encodeFrame(job.kind, piece.payload, {
          stream: job.stream,
          flags: piece.flags,
          seq: this._seq.next(job.kind),
          tUs: this._nowUs(),
        }),
      );
      pieces += 1;
    }
    return { audio, pieces };
  }
}
