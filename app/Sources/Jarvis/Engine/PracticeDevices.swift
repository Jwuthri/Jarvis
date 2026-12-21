import Foundation
import JarvisCore
import os

/// Stands in for the microphone and the speaker while the practice option is on (PracticeAudio): no
/// device is opened and the microphone is not asked for.
///
/// A timer on its own queue keeps both sides in real time from the start. Every 10 ms it gives the hub the
/// microphone samples that came due, through the same call the engine's sink node makes, and takes out of
/// the hub the voice that would have played meanwhile, as the engine's source node does, and drops it. So
/// the player reports its responses done as a speaker would, and the levels follow the audio. Nothing
/// reaches a speaker, so there is no echo: no played reference goes to the brain.
final class PracticeDevices: @unchecked Sendable {
    /// The microphone's rate: a common rate of Mac microphones, so the hub converts it as it would one.
    static let micRate = 48_000.0
    private static let interval = DispatchTimeInterval.milliseconds(10)
    /// The most a tick hands over on each side, in seconds.
    private static let catchUp = 0.1

    private let hub: MediaHub
    private let queue = DispatchQueue(label: "jarvis.practice", qos: .userInteractive)
    private let log = Logger(subsystem: BrainSettings.defaultsDomain, category: "audio")
    // Read and written on the queue only.
    private var timer: DispatchSourceTimer?
    private var startedAt: UInt64 = 0
    private var voiceRate = 0.0
    private var micSent = 0
    private var voiceTaken = 0
    private var voice: [Float] = []

    init(hub: MediaHub) {
        self.hub = hub
    }

    /// Starts both sides, as the engine's start does; a running practice source is left as it is.
    func start() {
        let running = queue.sync { timer != nil }
        guard !running else { return }
        hub.setPlayedReference(false)
        hub.playerStarted(latencyMs: 0)
        let voiceRate = Double(hub.rates.outRate)
        queue.sync {
            startedAt = DispatchTime.now().uptimeNanoseconds
            self.voiceRate = voiceRate
            micSent = 0
            voiceTaken = 0
            let timer = DispatchSource.makeTimerSource(flags: .strict, queue: queue)
            timer.schedule(deadline: .now() + Self.interval, repeating: Self.interval, leeway: .milliseconds(1))
            timer.setEventHandler { [weak self] in self?.tick() }
            self.timer = timer
            timer.resume()
        }
        hub.startTicks()
        let message = String(
            format: "practice audio: no microphone and no speaker are used; the microphone hears a tone of %g Hz for %g s, %g s after the start, which stands for speech; voice at %ld Hz is taken in real time and not played",
            PracticeAudio.toneHz, PracticeAudio.toneSeconds, PracticeAudio.toneStart, Int(voiceRate)
        )
        log.notice("\(message, privacy: .public)")
    }

    /// Stops both sides, as the engine's stop does: every response not played to its end is reported
    /// flushed where it stopped.
    func stop() {
        hub.stopTicks()
        let wasRunning = queue.sync { () -> Bool in
            defer { timer = nil }
            timer?.cancel()
            return timer != nil
        }
        hub.playerLost()
        if wasRunning { log.notice("practice audio stopped") }
    }

    /// The samples that came due since the last tick, on both sides. After a stall of the queue, both
    /// sides skip all but the last `catchUp` seconds, as a device skips the time it missed.
    private func tick() {
        let elapsed = Double(DispatchTime.now().uptimeNanoseconds - startedAt) / 1_000_000_000
        let micDue = PracticeAudio.samplesDue(after: elapsed, rate: Self.micRate)
        let voiceDue = PracticeAudio.samplesDue(after: elapsed, rate: voiceRate)
        let micLimit = PracticeAudio.samplesDue(after: Self.catchUp, rate: Self.micRate)
        if micDue - micSent > micLimit {
            let behindMs = (micDue - micSent) * 1000 / Int(Self.micRate)
            log.notice("practice audio fell \(behindMs, privacy: .public) ms behind; all but the last \(Int(Self.catchUp * 1000), privacy: .public) ms are skipped")
            micSent = micDue - micLimit
            voiceTaken = max(voiceTaken, voiceDue - PracticeAudio.samplesDue(after: Self.catchUp, rate: voiceRate))
        }
        if micDue > micSent {
            let samples = PracticeAudio.samples(at: micSent, count: micDue - micSent, rate: Self.micRate)
            samples.withUnsafeBufferPointer { buffer in
                hub.capture(buffer.baseAddress!, frames: buffer.count, stride: 1, sampleRate: Self.micRate)
            }
            micSent = micDue
        }
        if voiceDue > voiceTaken {
            let count = voiceDue - voiceTaken
            if voice.count < count { voice = [Float](repeating: 0, count: count) }
            voice.withUnsafeMutableBufferPointer { buffer in
                hub.render(into: buffer.baseAddress!, count: count)
            }
            voiceTaken = voiceDue
        }
    }
}
