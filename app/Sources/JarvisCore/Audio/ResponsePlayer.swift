import Foundation

/// The player's account of one response: how much of it was played.
public struct PlaybackRecord: Sendable, Equatable {
    public enum State: String, Sendable { case done, flushed }

    public var response: Int
    public var state: State
    public var playedMs: Int
    public var underruns: Int

    public init(response: Int, state: State, playedMs: Int, underruns: Int) {
        self.response = response
        self.state = state
        self.playedMs = playedMs
        self.underruns = underruns
    }
}

/// What is playing now, for when the player itself is lost and cannot answer a flush.
public struct PlaybackPosition: Sendable, Equatable {
    public var response: Int
    public var playedMs: Int
    public var underruns: Int
}

public enum PlayerError: Error, Equatable {
    case badResponse(Int)
    case alreadyFinished(Int)
    case previousNotEnded(new: Int, previous: Int)
    case notNewer(new: Int, previous: Int)
    case notStreaming(Int)
    case badLatency
}

/// Voice playout with per-response accounting (the port of dsp.js ResponsePlayer).
///
/// Samples arrive at `rate` (welcome.audio.out_rate) and are rendered at the same rate; the audio engine
/// converts to the device rate after this point. Each response is a segment of one ring. A response
/// starts playing once `prebufferMs` of it is buffered or it has ended. When the reader passes the last
/// sample of an ended response, it is reported done. Running dry inside a response that has not ended
/// counts one underrun per dry spell. Response numbers are the u16 wire values.
///
/// `render` is meant for the real-time audio thread: it does not allocate as long as fewer than
/// `doneCapacity` responses finish between two `takeDone()` calls. Everything else runs elsewhere, under
/// the same lock as `render`.
public struct ResponsePlayer: Sendable {
    public let rate: Int
    public let prebufferSamples: Int
    public private(set) var underruns = 0

    private struct Segment: Sendable {
        var response: Int
        var start: Int
        var written = 0
        var ended = false
        var started = false
        var underruns = 0
        var dry = false
    }

    private var ring: Ring
    private var segments: [Segment] = []
    private var records: [PlaybackRecord] = []  // oldest first, at most recordsKept
    private var pendingDone: [PlaybackRecord] = []
    private static let recordsKept = 32
    private static let doneCapacity = 64

    public init(rate: Int, prebufferMs: Int = 80) {
        precondition(rate >= 8000 && rate <= 192_000, "rate \(rate) is outside 8000...192000 Hz")
        self.rate = rate
        prebufferSamples = (prebufferMs * rate + 500) / 1000
        // 30 s: the brain streams faster than real time, and growing the ring under the render lock clicks.
        ring = Ring(capacity: rate * 30)
        segments.reserveCapacity(8)
        pendingDone.reserveCapacity(Self.doneCapacity)
    }

    public var bufferedMs: Int { ms(ring.available) }

    public var playedSamples: Int { ring.readCount }

    /// The response being played and how much of it was read out, or nil when nothing plays.
    public var position: PlaybackPosition? {
        guard let seg = segments.first, seg.started else { return nil }
        let played = min(max(ring.readCount - seg.start, 0), seg.written)
        return PlaybackPosition(response: seg.response, playedMs: ms(played), underruns: seg.underruns)
    }

    public mutating func begin(_ response: Int) throws {
        try check(response)
        if record(for: response) != nil { throw PlayerError.alreadyFinished(response) }
        if let last = segments.last {
            if !last.ended { throw PlayerError.previousNotEnded(new: response, previous: last.response) }
            if !ResponseNumber.newer(response, than: last.response) {
                throw PlayerError.notNewer(new: response, previous: last.response)
            }
        }
        segments.append(Segment(response: response, start: ring.writeCount))
    }

    /// Append samples of the response that is streaming now.
    public mutating func write(_ response: Int, _ samples: [Float]) throws {
        let index = try streaming(response)
        ring.write(samples)
        segments[index].written += samples.count
    }

    /// Mark the end of a response. Returns how many samples arrived, to compare with audio.end.total_samples.
    @discardableResult
    public mutating func end(_ response: Int) throws -> Int {
        let index = try streaming(response)
        segments[index].ended = true
        return segments[index].written
    }

    /// Drop the queued audio of this response and of every older one. Flushing a response twice, or one
    /// that already finished, returns the stored record. A response never seen counts as 0 ms played.
    /// `latencyMs` is the output delay after this player (the engine's presentation latency): audio read
    /// out within that time was not heard yet, so it is not counted as played for the segments cut here.
    public mutating func flush(_ response: Int, latencyMs: Int = 0) throws -> PlaybackRecord {
        try check(response)
        guard latencyMs >= 0 else { throw PlayerError.badLatency }
        let unheard = (latencyMs * rate + 500) / 1000
        while let seg = segments.first, !ResponseNumber.newer(seg.response, than: response) {
            segments.removeFirst()
            let read = min(max(ring.readCount - seg.start, 0), seg.written)
            ring.discard(seg.start + seg.written - ring.readCount)
            let played = max(0, read - unheard)
            remember(PlaybackRecord(response: seg.response, state: .flushed, playedMs: ms(played), underruns: seg.underruns))
        }
        if let known = record(for: response) {
            return PlaybackRecord(response: response, state: .flushed, playedMs: known.playedMs, underruns: known.underruns)
        }
        let record = PlaybackRecord(response: response, state: .flushed, playedMs: 0, underruns: 0)
        remember(record)
        return record
    }

    /// Fill `count` samples at `out`. Responses whose last sample is read here become pending done records.
    public mutating func render(into out: UnsafeMutablePointer<Float>, count: Int) {
        var i = 0
        while i < count, !segments.isEmpty {
            var avail = segments[0].start + segments[0].written - ring.readCount
            if !segments[0].started {
                if avail < prebufferSamples && !segments[0].ended { break }
                segments[0].started = true
            }
            if avail > 0 {
                let k = ring.read(into: out + i, count: min(avail, count - i))
                i += k
                avail -= k
                segments[0].dry = false
            }
            if avail > 0 { continue }
            if segments[0].ended {
                let seg = segments.removeFirst()
                pendingDone.append(PlaybackRecord(response: seg.response, state: .done, playedMs: ms(seg.written), underruns: seg.underruns))
                continue
            }
            if i < count && !segments[0].dry {
                segments[0].dry = true
                segments[0].underruns += 1
                underruns += 1
            }
            break
        }
        if i < count { (out + i).update(repeating: 0, count: count - i) }
    }

    /// The responses that finished playing since the last call, oldest first. Not for the audio thread.
    public mutating func takeDone() -> [PlaybackRecord] {
        guard !pendingDone.isEmpty else { return [] }
        let done = pendingDone
        pendingDone.removeAll(keepingCapacity: true)
        for record in done { remember(record) }
        return done
    }

    // MARK: - Private

    private func check(_ response: Int) throws {
        guard (0...0xFFFF).contains(response) else { throw PlayerError.badResponse(response) }
    }

    private func streaming(_ response: Int) throws -> Int {
        try check(response)
        guard let index = segments.indices.last, segments[index].response == response, !segments[index].ended else {
            throw PlayerError.notStreaming(response)
        }
        return index
    }

    private func record(for response: Int) -> PlaybackRecord? {
        pendingDone.last { $0.response == response } ?? records.last { $0.response == response }
    }

    private mutating func remember(_ record: PlaybackRecord) {
        records.removeAll { $0.response == record.response }
        records.append(record)
        if records.count > Self.recordsKept { records.removeFirst(records.count - Self.recordsKept) }
    }

    private func ms(_ samples: Int) -> Int { samples * 1000 / rate }
}

/// A growable ring of float samples with total read and write counters. It never drops samples on
/// write: when full it grows (outside the audio thread, since only `write` grows it).
struct Ring: Sendable {
    private var data: [Float]
    private(set) var readCount = 0
    private(set) var writeCount = 0

    init(capacity: Int) {
        precondition(capacity > 0)
        data = [Float](repeating: 0, count: capacity)
    }

    var capacity: Int { data.count }
    var available: Int { writeCount - readCount }

    mutating func write(_ samples: [Float]) {
        let n = samples.count
        if available + n > data.count { grow(to: max(available + n, 2 * data.count)) }
        let cap = data.count
        data.withUnsafeMutableBufferPointer { buffer in
            for (offset, sample) in samples.enumerated() {
                buffer[(writeCount + offset) % cap] = sample
            }
        }
        writeCount += n
    }

    /// Copy up to `count` samples to `out`. Returns the number copied.
    mutating func read(into out: UnsafeMutablePointer<Float>, count: Int) -> Int {
        let n = min(count, available)
        guard n > 0 else { return 0 }
        let cap = data.count
        let start = readCount % cap
        let first = min(n, cap - start)
        data.withUnsafeBufferPointer { buffer in
            out.update(from: buffer.baseAddress! + start, count: first)
            if first < n { (out + first).update(from: buffer.baseAddress!, count: n - first) }
        }
        readCount += n
        return n
    }

    @discardableResult
    mutating func discard(_ count: Int) -> Int {
        let n = max(0, min(count, available))
        readCount += n
        return n
    }

    private mutating func grow(to newCapacity: Int) {
        var grown = [Float](repeating: 0, count: newCapacity)
        for i in readCount..<writeCount { grown[i % newCapacity] = data[i % data.count] }
        data = grown
    }
}
