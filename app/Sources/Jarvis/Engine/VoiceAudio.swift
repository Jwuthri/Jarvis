import AVFoundation
import JarvisCore
import os

/// Microphone and voice through one AVAudioEngine. Jarvis must not hear itself from the speakers:
///
/// - With a brain that cancels the echo (welcome.audio.echo_cancel), the engine runs without voice
///   processing and the hub sends what the speakers play next to the mic audio; the brain runs WebRTC AEC3.
///   Apple's voice processing measured too weak for a USB webcam mic with the built-in speakers: bursts of
///   echo 5 to 15 dB under the raw mic came through and opened the brain's echo guard
///   (app/scripts/echo-check.swift measures it).
/// - Otherwise Apple's voice processing (echo cancellation and noise suppression) runs on the input.
///
/// What either leaves, the brain's echo guard handles.
///
/// The input goes to a sink node that copies the first channel to the media hub; the voice comes from a
/// source node at the brain's output rate, which the engine converts to the device rate. Both blocks run
/// on the audio thread and only copy samples under a short lock.
@MainActor
final class VoiceAudio {
    enum Failure: LocalizedError {
        case microphoneDenied
        case noInput
        case badFormat(Int)

        var errorDescription: String? {
            switch self {
            case .microphoneDenied:
                "Jarvis may not use the microphone. Allow it in System Settings > Privacy & Security > Microphone, then click Start again."
            case .noInput: "No microphone was found."
            case .badFormat(let rate): "The audio engine cannot play voice at \(rate) Hz."
            }
        }
    }

    private let hub: MediaHub
    private let log = Logger(subsystem: BrainSettings.defaultsDomain, category: "audio")
    private var engine: AVAudioEngine?
    private var configurationObserver: NSObjectProtocol?
    private var pendingRebuild: DispatchWorkItem?
    /// A rebuild failed once and is to be tried again.
    private var wanted = false
    static let rebuildDelay = 0.3
    /// Called when the engine could not be restarted after a device change.
    var onFailure: (@MainActor (String) -> Void)?

    /// The running engine was built for the brain's canceller (no voice processing).
    private var brainCancels = false

    init(hub: MediaHub) {
        self.hub = hub
        hub.echoModeChanged.with { $0 = { [weak self] in
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.echoModeChanged() } }
        } }
    }

    /// A welcome changed who cancels the echo: rebuild a running engine for it.
    private func echoModeChanged() {
        guard engine != nil, brainCancels != hub.brainCancelsEcho else { return }
        log.info("the brain \(self.hub.brainCancelsEcho ? "cancels" : "does not cancel", privacy: .public) the echo; rebuilding the engine")
        scheduleRebuild()
    }

    var isRunning: Bool { engine?.isRunning == true }

    /// Ask for the microphone (the system asks the user the first time), then start the engine.
    func start() async throws {
        guard engine == nil else { return }
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            break
        case .notDetermined:
            guard await AVCaptureDevice.requestAccess(for: .audio) else { throw Failure.microphoneDenied }
        default:
            throw Failure.microphoneDenied
        }
        try build()
        hub.startTicks()
    }

    func stop() {
        pendingRebuild?.cancel()
        pendingRebuild = nil
        wanted = false
        hub.stopTicks()
        teardown()
        hub.playerLost()
    }

    private func build() throws {
        let engine = AVAudioEngine()
        // The output side must exist before voice processing is turned on: otherwise the engine builds a
        // voice unit with no speaker, and start() fails with -10875 (kAudioUnitErr_FailedInitialization).
        // Reproduced on a Mac with a USB microphone and the built-in speakers; touching the mixer fixes it.
        _ = engine.mainMixerNode
        let input = engine.inputNode
        let brainCancels = hub.brainCancelsEcho
        if brainCancels {
            log.info("voice processing off: the brain cancels the echo from what the speakers play")
        } else {
            // Voice processing must be on before the engine starts; it also applies to the output, which is
            // how the echo canceller knows what Jarvis is saying.
            try logged("enabling voice processing") { try input.setVoiceProcessingEnabled(true) }
            // Set after voice processing is on (the property reads false before). Gain control raises the
            // echo the canceller leaves while nobody talks and makes its level wander, which the brain's echo
            // guard then takes for speech; so it is off unless the user turns it on.
            let agc = VoiceSettings.agcEnabled(defaults: UserDefaults.standard.dictionaryRepresentation())
            input.isVoiceProcessingAGCEnabled = agc
            log.info("voice processing on, automatic gain control \(agc ? "on" : "off", privacy: .public) (\(VoiceSettings.agcKey, privacy: .public))")
            // Other apps' audio is lowered as little as the voice processor allows.
            input.voiceProcessingOtherAudioDuckingConfiguration = .init(enableAdvancedDucking: false, duckingLevel: .min)
        }
        let inputFormat = input.outputFormat(forBus: 0)
        guard inputFormat.sampleRate > 0, inputFormat.channelCount > 0 else { throw Failure.noInput }
        log.info("microphone: \(inputFormat.sampleRate) Hz, \(inputFormat.channelCount) channels")

        let sink = Self.sinkNode(hub: hub, sampleRate: inputFormat.sampleRate)
        engine.attach(sink)
        engine.connect(input, to: sink, format: inputFormat)

        let outRate = hub.rates.outRate
        guard let voiceFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: Double(outRate), channels: 1, interleaved: false) else {
            throw Failure.badFormat(outRate)
        }
        let source = Self.sourceNode(hub: hub, format: voiceFormat)
        engine.attach(source)
        engine.connect(source, to: engine.mainMixerNode, format: voiceFormat)

        engine.prepare()
        hub.setPlayedReference(brainCancels)
        try logged("starting the audio engine") { try engine.start() }
        self.engine = engine
        self.brainCancels = brainCancels
        let latency = engine.outputNode.presentationLatency
        let latencyMs = Playback.latencyMs(seconds: latency)
        hub.playerStarted(latencyMs: latencyMs)
        if let latencyMs {
            log.info("voice: \(outRate) Hz, output latency \(latencyMs) ms")
        } else {
            log.error("voice: \(outRate) Hz, the engine gives no usable output latency (\(latency) s); playback reports go without one")
        }

        // A new device (headphones, a display's speakers) stops the engine. The engine must not be stopped
        // or freed inside this notification (AVAudioEngine.h), and the device may still be switching, so
        // the rebuild runs a moment later, once for a burst of notifications.
        configurationObserver = NotificationCenter.default.addObserver(
            forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.scheduleRebuild() }
        }
    }

    /// Runs one audio call and logs its error with the call, domain and code, so a failure is readable in
    /// Console (subsystem dev.jarvis.app, category audio).
    private func logged(_ step: String, _ body: () throws -> Void) throws {
        do {
            try body()
        } catch {
            let ns = error as NSError
            log.error("\(step, privacy: .public) failed: \(ns.domain, privacy: .public) \(ns.code) (\(ns.localizedDescription, privacy: .public))")
            throw error
        }
    }

    private func scheduleRebuild() {
        pendingRebuild?.cancel()
        let work = DispatchWorkItem { [weak self] in MainActor.assumeIsolated { self?.rebuild(retry: true) } }
        pendingRebuild = work
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.rebuildDelay, execute: work)
    }

    private func rebuild(retry: Bool) {
        pendingRebuild = nil
        guard engine != nil else { return }  // stopped meanwhile
        log.info("audio device changed; rebuilding the engine")
        hub.playerLost()
        teardown()
        do {
            try build()
        } catch where retry {
            log.error("rebuilding audio failed (\(error.localizedDescription, privacy: .public)); trying once more")
            // build() failed before it kept an engine, so mark one as wanted for the retry.
            wanted = true
            DispatchQueue.main.asyncAfter(deadline: .now() + Self.rebuildDelay) { [weak self] in
                MainActor.assumeIsolated { self?.retryBuild() }
            }
        } catch {
            hub.stopTicks()
            onFailure?("Audio stopped after a device change: \(error.localizedDescription)")
        }
    }

    private func retryBuild() {
        guard wanted, engine == nil else { return }
        wanted = false
        do {
            try build()
        } catch {
            hub.stopTicks()
            onFailure?("Audio stopped after a device change: \(error.localizedDescription)")
        }
    }

    // MARK: - Audio-thread blocks

    // Built outside the main actor on purpose: a block created on the main actor would carry its
    // isolation, and Swift 6 would stop the app when the audio thread calls it.

    /// Copies the first channel of every input buffer to the hub.
    private nonisolated static func sinkNode(hub: MediaHub, sampleRate: Double) -> AVAudioSinkNode {
        AVAudioSinkNode { @Sendable _, frameCount, bufferList in
            let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: bufferList))
            guard let first = buffers.first, let data = first.mData else { return noErr }
            // With several channels in one buffer they are interleaved: take every n-th sample.
            hub.capture(data.assumingMemoryBound(to: Float.self), frames: Int(frameCount), stride: Int(max(1, first.mNumberChannels)), sampleRate: sampleRate)
            return noErr
        }
    }

    /// Fills every output buffer from the hub's player.
    private nonisolated static func sourceNode(hub: MediaHub, format: AVAudioFormat) -> AVAudioSourceNode {
        AVAudioSourceNode(format: format) { @Sendable isSilence, _, frameCount, bufferList in
            let buffers = UnsafeMutableAudioBufferListPointer(bufferList)
            guard let first = buffers.first, let data = first.mData else { return noErr }
            hub.render(into: data.assumingMemoryBound(to: Float.self), count: Int(frameCount))
            isSilence.pointee = false
            return noErr
        }
    }

    private func teardown() {
        hub.setPlayedReference(false)
        if let configurationObserver { NotificationCenter.default.removeObserver(configurationObserver) }
        configurationObserver = nil
        engine?.stop()
        engine = nil
    }
}
