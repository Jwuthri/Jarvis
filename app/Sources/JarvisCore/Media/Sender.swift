import Foundation

/// Audio-priority send scheduler (the port of sender.js). Every 20 ms tick sends the mic chunk first,
/// then at most 2 queued image pieces, each only while the socket's unsent bytes are under 24 KB.
/// Snapshot pieces go before frame pieces. A newer frame replaces a queued frame of the same kind that
/// has not started sending; a frame already partly sent is finished first, so the brain never sees a
/// frame without its LAST piece unless frames are dropped on purpose. Audio is never dropped or delayed
/// by images. seq is assigned at send time, so a replaced frame leaves no gap that would look like loss.
public struct Sender: Sendable {
    public static let maxPiecesPerTick = 2
    public static let maxPieceBytes = 8192  // whole binary message, header included
    public static let maxBufferedBytes = 24 * 1024
    static let maxPiecePayload = maxPieceBytes - Frame.headerSize

    private struct Job: Sendable {
        var kind: FrameKind
        var stream: UInt16
        var data: Data
        var offset = 0

        var started: Bool { offset > 0 }
        var remainingPieces: Int { (data.count - offset + Sender.maxPiecePayload - 1) / Sender.maxPiecePayload }
    }

    private var seq = SeqCounter()
    private var snapshots: [Job] = []
    private var frames: [Job] = []

    public init() {}

    public var queuedPieces: Int { (snapshots + frames).reduce(0) { $0 + $1.remainingPieces } }

    /// Queue a screen or camera JPEG. It replaces a queued frame of the same kind that has not started.
    public mutating func enqueueFrame(_ kind: FrameKind, id: UInt16, jpeg: Data) {
        precondition(kind == .screen || kind == .camera, "frame kind \(kind) is not screen or camera")
        precondition(!jpeg.isEmpty, "image is empty")
        let job = Job(kind: kind, stream: id, data: jpeg)
        if let waiting = frames.indices.first(where: { frames[$0].kind == kind && !($0 == 0 && frames[$0].started) }) {
            frames[waiting] = job
        } else {
            frames.append(job)
        }
    }

    /// Forget every queued frame of this kind, including one partly sent (sharing stopped, STOP, or the
    /// socket they were meant for is gone). The brain discards an unfinished frame when a piece of
    /// another frame id arrives.
    public mutating func dropFrames(_ kind: FrameKind) {
        frames.removeAll { $0.kind == kind }
    }

    /// Queue a snapshot image. Snapshots are never replaced and go before frames.
    public mutating func enqueueSnapshot(id: UInt16, image: Data) {
        precondition(!image.isEmpty, "image is empty")
        snapshots.append(Job(kind: .snapshot, stream: id, data: image))
    }

    /// Forget the queued snapshot with this id, even if partly sent. Returns whether one was queued.
    @discardableResult
    public mutating func dropSnapshot(id: UInt16) -> Bool {
        let before = snapshots.count
        snapshots.removeAll { $0.stream == id }
        return snapshots.count != before
    }

    /// Forget every queued snapshot and return their ids, so the brain can be told (snapshot.failed).
    public mutating func dropSnapshots() -> [UInt16] {
        let ids = snapshots.map(\.stream)
        snapshots.removeAll()
        return ids
    }

    /// One tick: the binary messages to send now, in order. `playedPCM` (what the speakers played, the
    /// brain's echo reference) and then `micPCM` go first when given; `bufferedBytes` is what the socket
    /// has not sent yet.
    public mutating func tick(micPCM: Data?, playedPCM: Data? = nil, bufferedBytes: Int, nowUs: UInt64) -> [Data] {
        var out: [Data] = []
        var buffered = bufferedBytes
        if let playedPCM, micPCM != nil {
            let frame = Frame(kind: .played, seq: seq.take(.played), tUs: nowUs, payload: playedPCM)
            out.append(try! frame.encoded())  // flags are 0
            buffered += Frame.headerSize + playedPCM.count
        }
        if let micPCM {
            let frame = Frame(kind: .mic, seq: seq.take(.mic), tUs: nowUs, payload: micPCM)
            out.append(try! frame.encoded())  // flags are 0
            buffered += Frame.headerSize + micPCM.count
        }
        var pieces = 0
        while pieces < Self.maxPiecesPerTick && buffered < Self.maxBufferedBytes {
            let fromSnapshots = !snapshots.isEmpty
            guard var job = fromSnapshots ? snapshots.first : frames.first else { break }
            let end = min(job.offset + Self.maxPiecePayload, job.data.count)
            var flags: UInt8 = 0
            if job.offset == 0 { flags |= FrameFlag.first }
            if end == job.data.count { flags |= FrameFlag.last }
            let payload = job.data.subdata(in: job.data.startIndex + job.offset..<job.data.startIndex + end)
            let frame = Frame(kind: job.kind, flags: flags, stream: job.stream, seq: seq.take(job.kind), tUs: nowUs, payload: payload)
            let bytes = try! frame.encoded()  // flags are FIRST and LAST only
            out.append(bytes)
            buffered += bytes.count
            pieces += 1
            job.offset = end
            let finished = end == job.data.count
            if fromSnapshots {
                if finished { snapshots.removeFirst() } else { snapshots[0] = job }
            } else {
                if finished { frames.removeFirst() } else { frames[0] = job }
            }
        }
        return out
    }
}
