import AVFoundation
import CoreVideo
import Foundation
import JarvisCore
import os

/// The real-time side: voice playback accounting, the microphone stream, and the send queue for mic
/// audio, window frames, camera frames and snapshots.
///
/// One I/O tick every 10 ms (only while audio runs) drains the microphone, cuts it into 20 ms chunks at
/// the brain's rate, and for each chunk runs one send-scheduler tick: the chunk first, then image pieces.
/// The same tick reports finished responses and checks whether a window or camera frame is due; frames
/// are encoded off this queue, so images never delay audio.
final class MediaHub: BrainLink.Voice, @unchecked Sendable {
    struct Callbacks {
        /// A playback report to send (done or flushed), from the voice path.
        var playback: @Sendable (Playback) -> Void
        /// Player statistics for the stats line, about 4 times a second.
        var stats: @Sendable (_ underruns: Int, _ bufferedMs: Int) -> Void
        /// A frame was queued for sending.
        var frameQueued: @Sendable (FrameKind) -> Void
        /// Mic audio was uploaded (for the mic light), at most 10 times a second.
        var micActive: @Sendable () -> Void
        /// Encoding a frame failed: the source is unusable.
        var frameFailed: @Sendable (FrameKind, String) -> Void
    }

    /// Voice routing and the player share one lock with the audio thread's render call.
    struct Voice {
        var router = VoiceRouter()
        var player: ResponsePlayer?
        var running = false
        var halted = false
        /// The output delay after the player, in ms (the engine's presentation latency); nil when the engine
        /// gave no usable value.
        var latencyMs: Int?
        /// RMS of the last output buffer, for the orb while Jarvis speaks.
        var level: Float = 0
    }

    private struct Send {
        var sender = Sender()
        var gate = LiveGate()
        var pace = CapturePace.paused
        var frameGate = FrameGate()
        var cameraPacer = CameraPacer()
        var screenFrameId: UInt16 = 0
        var cameraFrameId: UInt16 = 0
        var screen: CVPixelBuffer?
        var camera: CVPixelBuffer?
        var encodingScreen = false
        var encodingCamera = false
        var sharing = false
        /// A shared screen with an app on the deny list in front: no frame is kept or sent.
        var screenPaused = false
        var cameraOn = false
        var inRate = 24000
        var outRate = 24000
        /// The brain cancels the echo from what the speakers played (welcome.audio.echo_cancel).
        var brainCancelsEcho = false
    }

    /// What the speakers played, for the brain's echo canceller: the render thread appends, the tick
    /// drains. Only filled while the engine runs without Apple's voice processing.
    private struct Played {
        static let limit = 48_000
        var on = false
        var samples: [Float] = {
            var samples: [Float] = []
            samples.reserveCapacity(2 * limit)
            return samples
        }()
    }

    /// The microphone stream between the audio input thread and the I/O tick.
    private struct Mic {
        static let limit = 96_000
        var samples: [Float] = {
            var samples: [Float] = []
            samples.reserveCapacity(2 * limit)
            return samples
        }()
        var sampleRate: Double = 0
        var lastLightAt = 0.0
        /// RMS of the last input buffer, for the capsule's waveform and the orb.
        var level: Float = 0
    }

    let voice = Locked(Voice())
    private let send = Locked(Send())
    private let mic = Locked(Mic())
    private let played = Locked(Played())
    /// Played audio drained by the tick that waits for the next mic chunk (I/O queue only).
    private var playedPending: [Float] = []
    /// Called (on any queue) when a welcome changes whether the brain cancels the echo.
    let echoModeChanged = Locked<(@Sendable () -> Void)?>(nil)
    private let queue = DispatchQueue(label: "jarvis.io", qos: .userInteractive)
    private let encoder = DispatchQueue(label: "jarvis.encode", qos: .userInitiated)
    private var timer: DispatchSourceTimer?
    private var converter: MicConverter?
    private var statsCountdown = 0
    private let log = Logger(subsystem: BrainSettings.defaultsDomain, category: "media")
    private let callbacks: Callbacks
    /// The socket the tick sends on; replaced when the brain restarts.
    let link = Locked<BrainLink?>(nil)

    init(callbacks: Callbacks) {
        self.callbacks = callbacks
    }

    var rates: AudioRates { send.with { AudioRates(inRate: $0.inRate, outRate: $0.outRate) } }

    // MARK: - Voice path (socket queue)

    /// Whether the brain cancels the echo itself, so the engine should run without voice processing.
    var brainCancelsEcho: Bool { send.with { $0.brainCancelsEcho } }

    func welcomed(_ welcome: Welcome) {
        let changed = send.with { state -> Bool in
            state.inRate = welcome.audio.inRate
            state.outRate = welcome.audio.outRate
            let cancels = welcome.audio.echoCancel == true
            defer { state.brainCancelsEcho = cancels }
            return state.brainCancelsEcho != cancels
        }
        if changed { echoModeChanged.with { $0 }?() }
        let reports = voice.with { voice -> [Playback] in
            if !welcome.resumed {
                voice.router.reset()
                if voice.player != nil { voice.player = ResponsePlayer(rate: welcome.audio.outRate) }
            }
            guard let player = voice.player, player.rate != welcome.audio.outRate else { return [] }
            // A brain with another output rate: the old responses cannot continue.
            let reports = Self.dropPlayer(&voice)
            voice.player = ResponsePlayer(rate: welcome.audio.outRate)
            return reports
        }
        reports.forEach(callbacks.playback)
    }

    func voiceMessage(_ message: BrainMessage) {
        var report: Playback?
        voice.with { voice in
            switch message {
            case .audioBegin(let ref):
                switch voice.router.begin(ref.response, halted: voice.halted, playerRunning: voice.running) {
                case .drop:
                    break
                case .reply(let playback):
                    report = playback
                case .play:
                    do { try voice.player?.begin(ref.response) } catch { log.error("audio.begin: \(String(describing: error), privacy: .public)") }
                }
            case .audioEnd(let end):
                guard voice.router.accepts(end.response, halted: voice.halted, playerRunning: voice.running) else { return }
                do {
                    let received = try voice.player?.end(end.response)
                    if let received, received != end.totalSamples {
                        log.error("audio.end for response \(end.response) says \(end.totalSamples) samples, \(received) arrived")
                    }
                } catch { log.error("audio.end: \(String(describing: error), privacy: .public)") }
            case .audioFlush(let ref):
                switch voice.router.flush(ref.response, playerRunning: voice.running) {
                case .reply(let playback):
                    report = playback
                case .flushPlayer:
                    if let record = try? voice.player?.flush(ref.response, latencyMs: voice.latencyMs ?? 0) {
                        report = Playback(
                            response: record.response, playedMs: record.playedMs, state: "flushed",
                            underruns: record.underruns, latencyMs: voice.latencyMs
                        )
                    }
                }
            default:
                break
            }
        }
        if let report { callbacks.playback(report) }
    }

    func voiceFrame(_ frame: Frame) {
        let response = Int(frame.stream)
        guard let samples = try? PCM.floats(fromPCM16LE: frame.payload) else {
            log.error("voice frame of \(frame.payload.count) bytes is not whole samples")
            return
        }
        voice.with { voice in
            guard voice.router.acceptsFrame(response, halted: voice.halted, playerRunning: voice.running) else { return }
            do { try voice.player?.write(response, samples) } catch { log.error("voice: \(String(describing: error), privacy: .public)") }
        }
    }

    /// Silence the player without telling the brain (STOP, a lost socket).
    func silence() {
        voice.with { voice in
            guard let response = voice.router.silence() else { return }
            _ = try? voice.player?.flush(response, latencyMs: voice.latencyMs ?? 0)
        }
    }

    // MARK: - Audio engine side

    /// The audio engine started: a fresh player at the brain's output rate.
    func playerStarted(latencyMs: Int?) {
        let rate = send.with { $0.outRate }
        voice.with { voice in
            voice.player = ResponsePlayer(rate: rate)
            voice.running = true
            voice.latencyMs = latencyMs
        }
    }

    /// The audio engine stopped or is being rebuilt: every response it had not finished is reported
    /// flushed where it stopped.
    func playerLost() {
        let reports = voice.with { voice -> [Playback] in
            let reports = Self.dropPlayer(&voice)
            voice.running = false
            voice.player = nil
            return reports
        }
        reports.forEach(callbacks.playback)
    }

    /// The reports for a player that is replaced or gone: responses that finished in the last moments are
    /// done, every other one it had begun is flushed where it stopped. Nothing of them sounds any more,
    /// so the reports carry no output latency.
    private static func dropPlayer(_ voice: inout Voice) -> [Playback] {
        let done = voice.player?.takeDone() ?? []
        for record in done { voice.router.done(record.response) }
        if let position = voice.player?.position { voice.router.lastPlaying = position }
        let finished = done.map { Playback(response: $0.response, playedMs: $0.playedMs, state: "done", underruns: $0.underruns) }
        return finished + voice.router.playerLost(latencyMs: voice.latencyMs ?? 0)
    }

    /// Called on the audio thread for every output buffer.
    func render(into out: UnsafeMutablePointer<Float>, count: Int) {
        voice.with { voice in
            if voice.player == nil {
                out.update(repeating: 0, count: count)
                voice.level = 0
            } else {
                voice.player!.render(into: out, count: count)
                var sum: Float = 0
                for i in 0..<count { sum += out[i] * out[i] }
                voice.level = count > 0 ? (sum / Float(count)).squareRoot() : 0
            }
        }
        played.with { played in
            guard played.on else { return }
            // A stalled tick loses the oldest audio, never blocks.
            let overflow = played.samples.count + count - Played.limit
            if overflow > 0 { played.samples.removeFirst(min(overflow, played.samples.count)) }
            played.samples.append(contentsOf: UnsafeBufferPointer(start: out, count: count))
        }
    }

    /// The engine runs without voice processing (`on`): send what the speakers play as the echo reference.
    func setPlayedReference(_ on: Bool) {
        played.with { played in
            played.on = on
            played.samples.removeAll(keepingCapacity: true)
        }
    }

    /// The last input and output levels (RMS), read by the UI a few times a second.
    func levels() -> (mic: Float, voice: Float) {
        (mic.with { $0.level }, voice.with { $0.level })
    }

    /// Called on the audio thread with each input buffer: copies every `stride`-th sample (the first
    /// channel) and returns. The buffer has room for 2 s at 48 kHz, so this does not allocate.
    func capture(_ samples: UnsafePointer<Float>, frames: Int, stride: Int, sampleRate: Double) {
        mic.with { mic in
            if mic.sampleRate != sampleRate {
                mic.samples.removeAll(keepingCapacity: true)
                mic.sampleRate = sampleRate
            }
            // The tick drains it every 10 ms; a stalled tick loses the oldest audio, never blocks.
            let overflow = mic.samples.count + frames - Mic.limit
            if overflow > 0 { mic.samples.removeFirst(min(overflow, mic.samples.count)) }
            var sum: Float = 0
            for i in 0..<frames {
                let sample = samples[i * stride]
                mic.samples.append(sample)
                sum += sample * sample
            }
            mic.level = frames > 0 ? (sum / Float(frames)).squareRoot() : 0
        }
    }

    func startTicks() {
        queue.async { [weak self] in
            guard let self, self.timer == nil else { return }
            self.mic.with { $0.samples.removeAll(keepingCapacity: true) }
            let timer = DispatchSource.makeTimerSource(flags: .strict, queue: self.queue)
            timer.schedule(deadline: .now(), repeating: .milliseconds(10), leeway: .milliseconds(1))
            timer.setEventHandler { [weak self] in self?.tick() }
            self.timer = timer
            timer.resume()
        }
    }

    func stopTicks() {
        queue.sync {
            timer?.cancel()
            timer = nil
            converter = nil
        }
    }

    // MARK: - Send queue (main thread)

    func gateChanged(_ gate: LiveGate) {
        voice.with { $0.halted = gate.halted }
        send.with { $0.gate = gate }
    }

    func paceChanged(_ pace: CapturePace) {
        send.with { state in
            state.pace = pace
            state.frameGate.setPace(pace)
            state.cameraPacer.setPace(pace)
        }
    }

    func dropFrames(_ kind: FrameKind) { send.with { $0.sender.dropFrames(kind) } }
    func dropSnapshot(id: UInt16) -> Bool { send.with { $0.sender.dropSnapshot(id: id) } }
    func dropSnapshots() -> [UInt16] { send.with { $0.sender.dropSnapshots() } }
    func enqueueSnapshot(id: UInt16, image: Data) { send.with { $0.sender.enqueueSnapshot(id: id, image: image) } }
    func forceScreenFrame() { send.with { $0.frameGate.force() } }

    /// Sharing started or stopped. A new share starts with a forced frame.
    func setSharing(_ on: Bool) {
        send.with { state in
            state.sharing = on
            state.screenPaused = false
            state.screen = nil
            state.frameGate = FrameGate()
            state.frameGate.setPace(state.pace)
            if !on { state.sender.dropFrames(.screen) }
        }
    }

    func setCamera(_ on: Bool) {
        send.with { state in
            state.cameraOn = on
            state.camera = nil
            state.cameraPacer = CameraPacer()
            state.cameraPacer.setPace(state.pace)
            if !on { state.sender.dropFrames(.camera) }
        }
    }

    /// The newest frame of the shared window (BGRA, native size), from the capture queue.
    func screenFrame(_ buffer: CVPixelBuffer) { send.with { if $0.sharing && !$0.screenPaused { $0.screen = buffer } } }

    /// Stop keeping and sending screen frames (and drop the ones held), or go on.
    func setScreenPaused(_ paused: Bool) {
        send.with { state in
            state.screenPaused = paused
            if paused {
                state.screen = nil
                state.sender.dropFrames(.screen)
            }
        }
    }

    /// The newest frame of the shared window, for a snapshot.
    func latestScreenFrame() -> CVPixelBuffer? { send.with { $0.sharing && !$0.screenPaused ? $0.screen : nil } }

    /// The newest camera frame (BGRA, any size), from the capture queue.
    func cameraFrame(_ buffer: CVPixelBuffer) { send.with { if $0.cameraOn { $0.camera = buffer } } }

    // MARK: - The tick (I/O queue)

    private func tick() {
        // Copy out, then empty in place: the buffer stays unique, so the input thread never reallocates it.
        let (samples, sampleRate) = mic.with { mic -> ([Float], Double) in
            let copy = Array(mic.samples)
            mic.samples.removeAll(keepingCapacity: true)
            return (copy, mic.sampleRate)
        }
        playedPending += played.with { played -> [Float] in
            let copy = Array(played.samples)
            played.samples.removeAll(keepingCapacity: true)
            return copy
        }
        if playedPending.count > Played.limit { playedPending.removeFirst(playedPending.count - Played.limit) }
        let inRate = send.with { $0.inRate }
        var chunks: [Data] = []
        if !samples.isEmpty, sampleRate > 0 {
            if converter == nil || converter?.inputRate != sampleRate || converter?.outputRate != inRate {
                converter = MicConverter(inputRate: sampleRate, outputRate: inRate)
                if converter == nil { log.error("no converter from \(sampleRate) Hz to \(inRate) Hz") }
            }
            chunks = converter?.convert(samples) ?? []
        }
        // One scheduler tick per 20 ms mic chunk, as the protocol's sender model says: audio first, then
        // at most 2 image pieces.
        // What the speakers played since the last chunk goes with the next chunk, just before it, so the
        // brain's canceller gets both streams in step.
        if let link = link.with({ $0 }), link.isWelcomed {
            for chunk in chunks {
                let playedPCM = playedPending.isEmpty ? nil : PCM.pcm16LE(playedPending)
                playedPending.removeAll(keepingCapacity: true)
                sendTick(link: link, mic: chunk, played: playedPCM)
            }
        } else {
            playedPending.removeAll(keepingCapacity: true)
        }
        reportFinished()
        pollFrames()
    }

    private func sendTick(link: BrainLink, mic chunk: Data, played playedPCM: Data?) {
        let buffered = link.bufferedBytes
        let messages = send.with { state -> [Data] in
            let upload = state.gate.upload ? chunk : nil
            guard upload != nil || state.sender.queuedPieces > 0 else { return [] }
            return state.sender.tick(micPCM: upload, playedPCM: playedPCM, bufferedBytes: buffered, nowUs: UInt64(BrainLink.monotonicMicros()))
        }
        guard !messages.isEmpty else { return }
        link.send(frames: messages)
        if send.with({ $0.gate.upload }) {
            let now = Date().timeIntervalSince1970
            let light = mic.with { mic -> Bool in
                guard now - mic.lastLightAt >= 0.1 else { return false }
                mic.lastLightAt = now
                return true
            }
            if light { callbacks.micActive() }
        }
    }

    private func reportFinished() {
        let (done, latencyMs, stats) = voice.with { voice -> ([PlaybackRecord], Int?, (Int, Int)?) in
            guard voice.player != nil else { return ([], nil, nil) }
            let done = voice.player!.takeDone()
            for record in done { voice.router.done(record.response) }
            voice.router.lastPlaying = voice.player!.position
            return (done, voice.latencyMs, (voice.player!.underruns, voice.player!.bufferedMs))
        }
        for record in done {
            callbacks.playback(Playback(
                response: record.response, playedMs: record.playedMs, state: "done",
                underruns: record.underruns, latencyMs: latencyMs
            ))
        }
        statsCountdown -= 1
        if statsCountdown <= 0, let stats {
            statsCountdown = 25
            callbacks.stats(stats.0, stats.1)
        }
    }

    /// Start encoding a window or camera frame when one is due.
    private func pollFrames() {
        let now = ProcessInfo.processInfo.systemUptime
        // Pixel buffers are handed to the encoder queue and not touched here again.
        enum Job: @unchecked Sendable { case screen(CVPixelBuffer, [Float], UInt16), camera(CVPixelBuffer, UInt16) }
        let jobs = send.with { state -> [Job] in
            guard state.gate.frames else { return [] }
            var jobs: [Job] = []
            if state.sharing, !state.encodingScreen, let frame = state.screen, state.frameGate.wantsThumbnail(now: now) {
                if let thumb = try? ImageCoding.thumbnail(frame), state.frameGate.reason(now: now, thumb: thumb) != nil {
                    state.encodingScreen = true
                    jobs.append(.screen(frame, thumb, state.screenFrameId))
                }
            }
            if state.cameraOn, !state.encodingCamera, let frame = state.camera, state.cameraPacer.due(now: now) {
                state.encodingCamera = true
                jobs.append(.camera(frame, state.cameraFrameId))
            }
            return jobs
        }
        for job in jobs {
            encoder.async { [self] in
                switch job {
                case .screen(let frame, let thumb, let id):
                    encodeFrame(.screen, frame: frame, id: id) { state, now in state.frameGate.markSent(now: now, thumb: thumb) }
                case .camera(let frame, let id):
                    encodeFrame(.camera, frame: frame, id: id) { state, now in state.cameraPacer.markSent(now: now) }
                }
            }
        }
    }

    private func encodeFrame(_ kind: FrameKind, frame: CVPixelBuffer, id: UInt16, markSent: (inout Send, Double) -> Void) {
        let result = Result { try ImageCoding.frameJPEG(frame) }
        let queued = send.with { state -> Bool in
            if kind == .screen { state.encodingScreen = false } else { state.encodingCamera = false }
            guard case .success(let jpeg) = result else { return false }
            // Sharing, the session, the pace or the socket may have ended while it was encoding.
            let on = kind == .screen ? state.sharing && !state.screenPaused : state.cameraOn
            let fps = kind == .screen ? state.pace.screenFps : state.pace.cameraFps
            guard on, state.gate.frames, fps > 0, link.with({ $0?.isWelcomed }) == true else { return false }
            state.sender.enqueueFrame(kind, id: id, jpeg: jpeg)
            markSent(&state, ProcessInfo.processInfo.systemUptime)
            if kind == .screen { state.screenFrameId = Capture.nextFrameId(id) } else { state.cameraFrameId = Capture.nextFrameId(id) }
            return true
        }
        if case .failure(let error) = result {
            callbacks.frameFailed(kind, "\(error)")
        } else if queued {
            callbacks.frameQueued(kind)
        }
    }
}

/// Microphone samples (mono float at the device rate) to 20 ms PCM16 LE chunks at the brain's rate.
final class MicConverter {
    let inputRate: Double
    let outputRate: Int
    private let converter: AVAudioConverter
    private let inputFormat: AVAudioFormat
    private let outputFormat: AVAudioFormat
    private var chunker: Chunker

    init?(inputRate: Double, outputRate: Int) {
        guard let chunk = PCM.chunkSamples(rate: outputRate),
              let input = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: inputRate, channels: 1, interleaved: false),
              let output = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: Double(outputRate), channels: 1, interleaved: false),
              let converter = AVAudioConverter(from: input, to: output)
        else { return nil }
        self.inputRate = inputRate
        self.outputRate = outputRate
        self.converter = converter
        // A high-quality band-limited resampler: speech for the model, not music, but no aliasing.
        converter.sampleRateConverterQuality = AVAudioQuality.high.rawValue
        inputFormat = input
        outputFormat = output
        chunker = Chunker(size: chunk)
    }

    func convert(_ samples: [Float]) -> [Data] {
        guard !samples.isEmpty,
              let input = AVAudioPCMBuffer(pcmFormat: inputFormat, frameCapacity: AVAudioFrameCount(samples.count)) else { return [] }
        input.frameLength = AVAudioFrameCount(samples.count)
        samples.withUnsafeBufferPointer { input.floatChannelData![0].update(from: $0.baseAddress!, count: samples.count) }
        let capacity = AVAudioFrameCount(Double(samples.count) * outputFormat.sampleRate / inputFormat.sampleRate) + 64
        guard let output = AVAudioPCMBuffer(pcmFormat: outputFormat, frameCapacity: capacity) else { return [] }
        // The converter can request input more than once. Hand this buffer over exactly once.
        let pending = Locked<AVAudioPCMBuffer?>(input)
        var error: NSError?
        let status = converter.convert(to: output, error: &error) { _, inputStatus in
            pending.with { buffer in
                inputStatus.pointee = buffer == nil ? .noDataNow : .haveData
                defer { buffer = nil }
                return buffer
            }
        }
        guard status != .error, let channel = output.floatChannelData?[0] else { return [] }
        let converted = UnsafeBufferPointer(start: channel, count: Int(output.frameLength))
        return chunker.push(converted).map { PCM.pcm16LE($0) }
    }
}
