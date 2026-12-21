import Foundation
import Testing
@testable import JarvisCore

private let quantum = 128

private func tone(_ n: Int, amplitude: Float = 0.5) -> [Float] {
    (0..<n).map { amplitude * sin(2 * .pi * 440 * Float($0) / 24000) }
}

/// Render `quanta` quanta of 128 samples. Returns each quantum's samples and the done records with the
/// quantum in which they were taken.
private func render(_ player: inout ResponsePlayer, _ quanta: Int) -> (outputs: [[Float]], done: [(PlaybackRecord, Int)]) {
    var outputs: [[Float]] = []
    var done: [(PlaybackRecord, Int)] = []
    for q in 0..<quanta {
        var out = [Float](repeating: .nan, count: quantum)
        out.withUnsafeMutableBufferPointer { player.render(into: $0.baseAddress!, count: quantum) }
        outputs.append(out)
        done += player.takeDone().map { ($0, q) }
    }
    return (outputs, done)
}

private func silent(_ out: [Float]) -> Bool { out.allSatisfy { $0 == 0 } }

@Suite struct PCMTests {
    @Test func pcmRoundTripAndClipping() throws {
        let data = PCM.pcm16LE([0, 0.5, -1, 1.5, -1.5])
        #expect([UInt8](data) == [0x00, 0x00, 0x00, 0x40, 0x00, 0x80, 0xFF, 0x7F, 0x00, 0x80])
        #expect(try PCM.floats(fromPCM16LE: data) == [0, 0.5, -1, Float(32767) / 32768, -1] as [Float])
        #expect(throws: PCM.Error.oddLength(3)) { try PCM.floats(fromPCM16LE: Data([1, 2, 3])) }
    }

    @Test func chunkSamplesNeedsWholeNumbers() {
        #expect(PCM.chunkSamples(rate: 24000) == 480)
        #expect(PCM.chunkSamples(rate: 16000) == 320)
        #expect(PCM.chunkSamples(rate: 22050) == 441)
        #expect(PCM.chunkSamples(rate: 11025, ms: 20) == nil)
    }

    @Test func chunkerCarriesTheRemainder() {
        var chunker = Chunker(size: 4)
        #expect(chunker.push([1, 2, 3]).isEmpty)
        #expect(chunker.push([4, 5, 6, 7, 8, 9]) == [[1, 2, 3, 4], [5, 6, 7, 8]])
        #expect(chunker.push([10, 11, 12]) == [[9, 10, 11, 12]])
    }

    @Test func rms() {
        #expect(PCM.rms([Float]()) == 0)
        #expect(PCM.rms([0.5, -0.5]) == 0.5)
    }
}

@Suite struct ResponsePlayerTests {
    @Test func doneOnlyAfterTheLastSampleWasPlayed() throws {
        var player = ResponsePlayer(rate: 24000)
        try player.begin(1)
        for _ in 0..<5 { try player.write(1, tone(480)) }
        #expect(try player.end(1) == 2400)
        let (outputs, done) = render(&player, 20)
        // 2400 samples are 18.75 quanta: the last one is read in quantum 18.
        #expect(done.count == 1)
        #expect(done[0].0 == PlaybackRecord(response: 1, state: .done, playedMs: 100, underruns: 0))
        #expect(done[0].1 == 18)
        #expect(player.playedSamples == 2400)
        #expect(!silent(outputs[0]))
        #expect(outputs[18][96...].allSatisfy { $0 == 0 }, "the rest of the last quantum is silence")
        #expect(outputs.allSatisfy { $0.allSatisfy { !$0.isNaN } }, "every sample is written")
    }

    @Test func noDoneWithoutEndAndOneUnderrunPerDrySpell() throws {
        var player = ResponsePlayer(rate: 24000)
        try player.begin(1)
        try player.write(1, tone(2400))
        #expect(render(&player, 100).done.isEmpty)
        #expect(player.underruns == 1)
    }

    @Test func waitsForThePrebuffer() throws {
        var player = ResponsePlayer(rate: 24000)
        #expect(player.prebufferSamples == 1920)
        try player.begin(1)
        try player.write(1, tone(1000))
        #expect(render(&player, 10).outputs.allSatisfy(silent))
        #expect(player.underruns == 0, "waiting for the prebuffer is not an underrun")
        try player.write(1, tone(960))
        #expect(!silent(render(&player, 1).outputs[0]))
    }

    @Test func shortResponsePlaysOnceEnded() throws {
        var player = ResponsePlayer(rate: 24000)
        try player.begin(1)
        try player.write(1, tone(240))
        #expect(render(&player, 3).outputs.allSatisfy(silent))
        try player.end(1)
        let (outputs, done) = render(&player, 5)
        #expect(!silent(outputs[0]))
        #expect(done.map { [$0.0.response, $0.0.playedMs] } == [[1, 10]])
    }

    @Test func underrunsOnlyInsideAnOpenResponse() throws {
        var player = ResponsePlayer(rate: 24000)
        try player.begin(1)
        try player.write(1, tone(2400))
        _ = render(&player, 30)
        #expect(player.underruns == 1)
        try player.write(1, tone(480))
        _ = render(&player, 10)
        #expect(player.underruns == 2)
        try player.write(1, tone(480))
        try player.end(1)
        let done = render(&player, 10).done
        #expect(player.underruns == 2, "silence after the end is not an underrun")
        #expect(done.first?.0.underruns == 2)
        #expect(done.first?.0.playedMs == 140)
    }

    @Test func flushEmptiesAndReports() throws {
        var player = ResponsePlayer(rate: 24000)
        try player.begin(3)
        try player.write(3, tone(4800))
        _ = render(&player, 15)  // 1920 samples = 80 ms
        let result = try player.flush(3)
        #expect(result == PlaybackRecord(response: 3, state: .flushed, playedMs: 80, underruns: 0))
        let after = render(&player, 5)
        #expect(after.outputs.allSatisfy(silent))
        #expect(after.done.isEmpty, "a flushed response never reports done")
        #expect(player.bufferedMs == 0)
        #expect(throws: PlayerError.notStreaming(3)) { try player.write(3, tone(10)) }
        #expect(throws: PlayerError.notStreaming(3)) { try player.end(3) }
        #expect(try player.flush(3) == result, "flushing again returns the stored record")
        #expect(throws: PlayerError.alreadyFinished(3)) { try player.begin(3) }
    }

    @Test func flushDoesNotCountUnheardOutput() throws {
        var player = ResponsePlayer(rate: 24000)
        try player.begin(3)
        try player.write(3, tone(4800))
        _ = render(&player, 15)
        #expect(try player.flush(3, latencyMs: 25).playedMs == 55)
        #expect(try player.flush(3, latencyMs: 25).playedMs == 55, "the stored record is not reduced again")
        try player.begin(4)
        try player.write(4, tone(4800))
        _ = render(&player, 16)
        #expect(try player.flush(4, latencyMs: 500).playedMs == 0, "clamped at 0")
        #expect(throws: PlayerError.badLatency) { try player.flush(5, latencyMs: -1) }
    }

    @Test func position() throws {
        var player = ResponsePlayer(rate: 24000)
        #expect(player.position == nil)
        try player.begin(6)
        try player.write(6, tone(4800))
        #expect(player.position == nil, "not started before the prebuffer is played from")
        _ = render(&player, 15)
        #expect(player.position == PlaybackPosition(response: 6, playedMs: 80, underruns: 0))
        _ = try player.flush(6)
        #expect(player.position == nil)
    }

    @Test func flushOfAFinishedOrUnknownResponse() throws {
        var player = ResponsePlayer(rate: 24000)
        try player.begin(1)
        try player.write(1, tone(2400))
        try player.end(1)
        // Rendered but the done record not taken yet: the flush still knows it finished.
        var out = [Float](repeating: 0, count: 2400)
        out.withUnsafeMutableBufferPointer { player.render(into: $0.baseAddress!, count: 2400) }
        #expect(try player.flush(1).playedMs == 100)
        #expect(player.takeDone().map(\.response) == [1], "the done report is not lost")
        #expect(try player.flush(9) == PlaybackRecord(response: 9, state: .flushed, playedMs: 0, underruns: 0))
    }

    @Test func flushDropsTheNamedResponseAndOlderOnly() throws {
        var player = ResponsePlayer(rate: 24000)
        for r in [1, 2] {
            try player.begin(r)
            try player.write(r, tone(2400))
            try player.end(r)
        }
        try player.begin(3)
        try player.write(3, tone(2400))
        _ = render(&player, 5)
        #expect(try player.flush(2).playedMs == 0)
        let next = render(&player, 10)
        #expect(next.done.isEmpty, "response 3 has not ended")
        #expect(!silent(next.outputs[0]), "response 3 plays right after the flush")
        try player.end(3)
        #expect(render(&player, 20).done.map(\.0.response) == [3])
    }

    @Test func beginRules() throws {
        var player = ResponsePlayer(rate: 24000)
        try player.begin(5)
        #expect(throws: PlayerError.previousNotEnded(new: 6, previous: 5)) { try player.begin(6) }
        try player.end(5)
        #expect(throws: PlayerError.notNewer(new: 4, previous: 5)) { try player.begin(4) }
        #expect(throws: PlayerError.badResponse(70000)) { try player.begin(70000) }
        try player.begin(6)
    }

    @Test func responseNumbersWrap() throws {
        var player = ResponsePlayer(rate: 24000)
        try player.begin(65535)
        try player.write(65535, tone(100))
        try player.end(65535)
        try player.begin(0)
        try player.write(0, tone(100))
        try player.end(0)
        #expect(render(&player, 5).done.map(\.0.response) == [65535, 0])
    }

    @Test func ringGrowsWithoutLosingSamples() throws {
        var player = ResponsePlayer(rate: 8000)  // ring of 30 s = 240000 samples
        try player.begin(1)
        try player.write(1, [Float](repeating: 0.25, count: 300_000))
        try player.end(1)
        var out = [Float](repeating: 0, count: 300_000)
        out.withUnsafeMutableBufferPointer { player.render(into: $0.baseAddress!, count: 300_000) }
        #expect(out.allSatisfy { $0 == 0.25 })
        #expect(player.takeDone().first?.playedMs == 37500)
    }
}

@Suite struct VoiceRouterTests {
    /// audio.begin with the engine running and not halted: true when the player begins it.
    private func begin(_ router: inout VoiceRouter, _ response: Int) -> Bool {
        router.begin(response, halted: false, playerRunning: true) == .play
    }

    @Test func dropsVoiceWhileHalted() {
        var router = VoiceRouter()
        let whileHalted = router.begin(1, halted: true, playerRunning: true)
        let normal = begin(&router, 1)
        #expect(whileHalted == .drop && normal)
        #expect(router.acceptsFrame(1, halted: false, playerRunning: true))
        #expect(!router.acceptsFrame(2, halted: false, playerRunning: true), "no audio.begin for 2")
    }

    @Test func beginWithoutPlayerIsReportedFlushedAtOnce() {
        var router = VoiceRouter()
        let action = router.begin(3, halted: false, playerRunning: false)
        #expect(action == .reply(Playback(response: 3, playedMs: 0, state: "flushed", underruns: 0)))
        #expect(router.isFlushed(3) && router.unfinished.isEmpty)
        #expect(!router.accepts(3, halted: false, playerRunning: true), "later audio of 3 is dropped")
        let again = router.begin(3, halted: false, playerRunning: true)
        #expect(again == .drop, "3 was reported once")
        #expect(begin(&router, 4))
    }

    @Test func flushDropsLaterVoiceOfOlderResponses() {
        var router = VoiceRouter()
        _ = begin(&router, 7)
        let action = router.flush(7, playerRunning: true)
        #expect(action == .flushPlayer)
        #expect(!router.acceptsFrame(7, halted: false, playerRunning: true))
        let older = begin(&router, 6)
        let newer = begin(&router, 8)
        #expect(!older && newer)
        #expect(router.unfinished == [8])
    }

    @Test func flushWithoutPlayerRepliesZero() {
        var router = VoiceRouter()
        let action = router.flush(3, playerRunning: false)
        #expect(action == .reply(Playback(response: 3, playedMs: 0, state: "flushed", underruns: 0)))
    }

    @Test func silenceFlushesTheNewest() {
        var router = VoiceRouter()
        let nothing = router.silence()
        _ = begin(&router, 2)
        let flushed = router.silence()
        #expect(nothing == nil && flushed == 2)
        #expect(router.unfinished.isEmpty)
        #expect(router.isFlushed(2))
    }

    @Test func playerLostReportsEveryUnfinishedResponseOldestFirst() {
        var router = VoiceRouter()
        _ = begin(&router, 4)
        _ = begin(&router, 5)
        router.lastPlaying = PlaybackPosition(response: 4, playedMs: 900, underruns: 1)
        let reports = router.playerLost(latencyMs: 40)
        #expect(reports == [
            Playback(response: 4, playedMs: 860, state: "flushed", underruns: 1),
            Playback(response: 5, playedMs: 0, state: "flushed", underruns: 0),
        ])
        #expect(router.unfinished.isEmpty)
        #expect(router.lastPlaying == nil)
        let again = begin(&router, 5)
        #expect(!again, "5 counts as flushed")
    }

    @Test func doneAndReset() {
        var router = VoiceRouter()
        _ = begin(&router, 1)
        router.done(1)
        #expect(router.unfinished.isEmpty)
        _ = router.flush(1, playerRunning: true)
        router.reset()
        let fresh = begin(&router, 1)
        #expect(fresh, "a new brain session starts from 1 again")
    }
}

@Suite struct PracticeAudioTests {
    private let rate = 48_000.0

    /// The options read from defaults of their own that hold only `values`; the defaults are removed after.
    private func enabled(_ values: [String: Any]) -> Bool {
        let name = "dev.jarvis.app.tests.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: name)!
        defer { defaults.removePersistentDomain(forName: name) }
        for (key, value) in values { defaults.set(value, forKey: key) }
        return PracticeAudio.enabled(defaults)
    }

    /// A launch argument such as "-JarvisPracticeAudio YES" reaches the defaults as the text YES.
    @Test func offUnlessSetAndALaunchArgumentTurnsItOn() {
        #expect(!enabled([:]))
        #expect(enabled(["JarvisPracticeAudio": true]))
        #expect(enabled(["JarvisPracticeAudio": "YES"]))
        #expect(!enabled(["JarvisPracticeAudio": "NO"]))
    }

    @Test func samplesComeDueInRealTime() {
        #expect(PracticeAudio.samplesDue(after: 0, rate: rate) == 0)
        #expect(PracticeAudio.samplesDue(after: -1, rate: rate) == 0)
        #expect(PracticeAudio.samplesDue(after: 0.01, rate: rate) == 480)
        #expect(PracticeAudio.samplesDue(after: 1.000_01, rate: 24_000) == 24_000)
    }

    @Test func silenceThenOneToneOfThreeSecondsTwoSecondsAfterTheStart() {
        let start = Int(PracticeAudio.toneStart * rate), end = start + Int(PracticeAudio.toneSeconds * rate)
        #expect(PracticeAudio.samples(at: 0, count: start, rate: rate).allSatisfy { $0 == 0 })
        #expect(PracticeAudio.samples(at: end, count: Int(rate), rate: rate).allSatisfy { $0 == 0 })
        let tone = PracticeAudio.samples(at: start, count: end - start, rate: rate)
        #expect(tone.allSatisfy { abs($0) <= PracticeAudio.amplitude })
        #expect(abs(PCM.rms(tone) - PracticeAudio.amplitude / Float(2).squareRoot()) < 0.001)
        // Well above the test voice's speech threshold of 500 on 16-bit samples.
        #expect(PCM.rms(tone) * 32768 > 5000)
        // 440 Hz: 1320 rising zero crossings in 3 s.
        let rising = zip(tone, tone.dropFirst()).filter { $0 < 0 && $1 >= 0 }.count
        #expect(abs(rising - 1320) <= 1)
    }

    @Test func piecesJoinIntoTheSameStream() {
        let start = Int(PracticeAudio.toneStart * rate)
        let whole = PracticeAudio.samples(at: start - 300, count: 1000, rate: rate)
        let pieces = PracticeAudio.samples(at: start - 300, count: 480, rate: rate) + PracticeAudio.samples(at: start + 180, count: 520, rate: rate)
        #expect(pieces == whole)
        #expect(whole[299] == 0 && whole[301] != 0)
        #expect(PracticeAudio.samples(at: 10, count: 0, rate: rate).isEmpty)
    }
}
