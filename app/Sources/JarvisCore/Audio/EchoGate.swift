import Foundation

/// Mutes the microphone's quiet sound while Jarvis speaks, so echo the voice processor leaves behind
/// does not reach the brain's speech detection and interrupt Jarvis.
///
/// While voice played in the last `tail` seconds, a mic block passes only if it is at least
/// `thresholdDb` loud; one loud block keeps the mic open for `hold` seconds so the user's words are not
/// chopped. With no voice playing, everything passes.
/// ponytail: one fixed threshold, not adaptive to the speaker volume. Tune it with
/// `defaults write dev.jarvis.app echoGateDb -30` (higher: less echo, louder barge-in needed).
public struct EchoGate: Sendable {
    public static let defaultThresholdDb: Float = -32
    public var thresholdDb: Float
    public var tail = 0.3
    public var hold = 0.6
    private var playingUntil = -Double.infinity
    private var openUntil = -Double.infinity

    public init(thresholdDb: Float = EchoGate.defaultThresholdDb) {
        self.thresholdDb = thresholdDb
    }

    /// Call for every output buffer with whether it held sound.
    public mutating func played(audible: Bool, at now: Double) {
        if audible { playingUntil = now + tail }
    }

    /// Whether a mic block of this level, captured now, may go to the brain.
    public mutating func passes(levelDb: Float, at now: Double) -> Bool {
        guard now < playingUntil else { return true }
        if levelDb >= thresholdDb { openUntil = now + hold }
        return now < openUntil
    }

    /// RMS level in dBFS of every `stride`-th sample.
    public static func levelDb(_ samples: UnsafePointer<Float>, frames: Int, stride: Int) -> Float {
        guard frames > 0 else { return -.infinity }
        var sum: Float = 0
        for i in 0..<frames { let v = samples[i * stride]; sum += v * v }
        return 10 * log10(max(sum / Float(frames), 1e-12))
    }
}
