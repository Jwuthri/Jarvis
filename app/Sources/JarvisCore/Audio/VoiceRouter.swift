import Foundation

/// Which voice audio from the brain reaches the player, and what the brain is told about it (the voice
/// part of app.js). Pure bookkeeping: the caller owns the player and the socket, and calls this under
/// the same lock in the order the brain's messages arrive.
public struct VoiceRouter: Sendable {
    /// The newest response handed to the player.
    public private(set) var latestBegun: Int?
    /// Voice for this response or an older one is dropped.
    public private(set) var flushedResponse: Int?
    /// Responses handed to the player that it has neither finished nor flushed, oldest first.
    public private(set) var unfinished: [Int] = []
    /// The player's last reported position, for when the player itself is lost.
    public var lastPlaying: PlaybackPosition?

    public init() {}

    public func isFlushed(_ response: Int) -> Bool {
        guard let flushedResponse else { return false }
        return !ResponseNumber.newer(response, than: flushedResponse)
    }

    /// Whether voice for `response` may reach the player: not while halted, not for a flushed response,
    /// and only while the audio engine runs.
    public func accepts(_ response: Int, halted: Bool, playerRunning: Bool) -> Bool {
        !halted && !isFlushed(response) && playerRunning
    }

    /// audio.begin: true when the player should begin this response.
    public mutating func begin(_ response: Int, halted: Bool, playerRunning: Bool) -> Bool {
        guard accepts(response, halted: halted, playerRunning: playerRunning) else { return false }
        latestBegun = response
        unfinished.append(response)
        return true
    }

    /// A kind-4 frame: true when its samples go to the player.
    public func acceptsFrame(_ response: Int, halted: Bool, playerRunning: Bool) -> Bool {
        accepts(response, halted: halted, playerRunning: playerRunning) && response == latestBegun
    }

    public enum FlushAction: Equatable, Sendable {
        /// Flush the player and report what it says.
        case flushPlayer
        /// No player: report 0 ms played.
        case reply(Playback)
    }

    /// audio.flush from the brain.
    public mutating func flush(_ response: Int, playerRunning: Bool) -> FlushAction {
        markFlushed(response)
        if playerRunning { return .flushPlayer }
        return .reply(Playback(response: response, playedMs: 0, state: "flushed", underruns: 0))
    }

    /// Silence the player without telling the brain (STOP, a lost socket). Returns the response to flush
    /// in the player, or nil when nothing was begun.
    public mutating func silence() -> Int? {
        guard let latestBegun else { return nil }
        markFlushed(latestBegun)
        return latestBegun
    }

    /// The player finished a response.
    public mutating func done(_ response: Int) {
        unfinished.removeAll { $0 == response }
    }

    /// A new brain session numbers its responses from 1 again.
    public mutating func reset() {
        self = VoiceRouter()
    }

    /// The player was lost (the audio engine stopped or was rebuilt). Every response it had not finished
    /// is reported flushed where it stopped, oldest first: the last known position for the one that was
    /// playing, 0 for those queued behind it. `latencyMs` is the output delay that was not heard.
    public mutating func playerLost(latencyMs: Int) -> [Playback] {
        let dropped = unfinished
        guard let newest = dropped.last else {
            lastPlaying = nil
            return []
        }
        markFlushed(newest)
        let reports = dropped.map { response -> Playback in
            let known = lastPlaying?.response == response ? lastPlaying : nil
            return Playback(
                response: response,
                playedMs: max(0, (known?.playedMs ?? 0) - latencyMs),
                state: "flushed",
                underruns: known?.underruns ?? 0
            )
        }
        lastPlaying = nil
        latestBegun = nil
        return reports
    }

    private mutating func markFlushed(_ response: Int) {
        if flushedResponse == nil || ResponseNumber.newer(response, than: flushedResponse!) {
            flushedResponse = response
        }
        let flushed = flushedResponse!
        unfinished.removeAll { !ResponseNumber.newer($0, than: flushed) }
    }
}
