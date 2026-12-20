import AVFoundation
import JarvisCore
import os

/// Microphone and voice through one AVAudioEngine with Apple's voice processing (echo cancellation,
/// noise suppression, gain control) on its input, so Jarvis does not hear itself.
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
    /// Called when the engine could not be restarted after a device change.
    var onFailure: (@MainActor (String) -> Void)?

    init(hub: MediaHub) {
        self.hub = hub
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
        hub.stopTicks()
        teardown()
        hub.playerLost()
    }

    private func build() throws {
        let engine = AVAudioEngine()
        let input = engine.inputNode
        // Voice processing must be on before the engine starts; it also applies to the output, which is
        // how the echo canceller knows what Jarvis is saying.
        try input.setVoiceProcessingEnabled(true)
        // Other apps' audio is lowered as little as the voice processor allows.
        input.voiceProcessingOtherAudioDuckingConfiguration = .init(enableAdvancedDucking: false, duckingLevel: .min)
        let inputFormat = input.outputFormat(forBus: 0)
        guard inputFormat.sampleRate > 0, inputFormat.channelCount > 0 else { throw Failure.noInput }
        log.info("microphone: \(inputFormat.sampleRate) Hz, \(inputFormat.channelCount) channels")

        let hub = self.hub
        let inputRate = inputFormat.sampleRate
        let sink = AVAudioSinkNode { _, frameCount, bufferList in
            // The first channel only: with voice processing it carries the processed voice.
            let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: bufferList))
            guard let first = buffers.first, let data = first.mData else { return noErr }
            let channels = Int(max(1, first.mNumberChannels))
            let samples = data.assumingMemoryBound(to: Float.self)
            if channels == 1 {
                hub.capture(UnsafeBufferPointer(start: samples, count: Int(frameCount)), sampleRate: inputRate)
            } else {
                // Interleaved: take every channels-th sample. Rare; the copy stays on the stack's budget.
                var mono = [Float](repeating: 0, count: Int(frameCount))
                for i in 0..<Int(frameCount) { mono[i] = samples[i * channels] }
                mono.withUnsafeBufferPointer { hub.capture($0, sampleRate: inputRate) }
            }
            return noErr
        }
        engine.attach(sink)
        engine.connect(input, to: sink, format: inputFormat)

        let outRate = hub.rates.outRate
        guard let voiceFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: Double(outRate), channels: 1, interleaved: false) else {
            throw Failure.badFormat(outRate)
        }
        let source = AVAudioSourceNode(format: voiceFormat) { isSilence, _, frameCount, bufferList in
            let buffers = UnsafeMutableAudioBufferListPointer(bufferList)
            guard let first = buffers.first, let data = first.mData else { return noErr }
            hub.render(into: data.assumingMemoryBound(to: Float.self), count: Int(frameCount))
            isSilence.pointee = false
            return noErr
        }
        engine.attach(source)
        engine.connect(source, to: engine.mainMixerNode, format: voiceFormat)

        engine.prepare()
        try engine.start()
        self.engine = engine
        let latencyMs = Int((engine.outputNode.presentationLatency * 1000).rounded())
        hub.playerStarted(latencyMs: latencyMs)
        log.info("voice: \(outRate) Hz, output latency \(latencyMs) ms")

        // A new device (headphones, a display's speakers) stops the engine: rebuild it, after telling the
        // brain where playback stopped.
        configurationObserver = NotificationCenter.default.addObserver(
            forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.rebuild() }
        }
    }

    private func rebuild() {
        log.info("audio device changed; rebuilding the engine")
        hub.playerLost()
        teardown()
        do {
            try build()
        } catch {
            hub.stopTicks()
            onFailure?("Audio stopped after a device change: \(error.localizedDescription)")
        }
    }

    private func teardown() {
        if let configurationObserver { NotificationCenter.default.removeObserver(configurationObserver) }
        configurationObserver = nil
        engine?.stop()
        engine = nil
    }
}
