import AVFoundation
import Foundation
import JarvisCore
import Speech

// jarvis-speech: speech to text on this Mac for the brain's voice on this Mac.
//
//   jarvis-speech --rate 16000 --language en-US
//
// PCM comes on stdin and results go to stdout, in the line protocol of `SpeechHelperProtocol`. It uses
// Apple's on-device recognition only: SpeechAnalyzer on macOS 26 and later, else SFSpeechRecognizer with
// on-device recognition required. It never opens the microphone, never downloads a model (the Mac app
// installs Apple's model on the user's click) and never uses server recognition. Stderr carries short
// diagnostics only: never recognised text, never audio.

/// Writes whole lines to stdout and stderr, one at a time, from any thread.
final class Lines: @unchecked Sendable {
    static let shared = Lines()
    private let lock = NSLock()

    func send(_ output: SpeechHelperProtocol.Output) {
        lock.lock()
        defer { lock.unlock() }
        FileHandle.standardOutput.write(output.line)
    }

    func note(_ text: String) {
        lock.lock()
        defer { lock.unlock() }
        FileHandle.standardError.write(Data("jarvis-speech: \(text)\n".utf8))
    }

    /// A fatal error: answered with id null, then the helper exits non-zero.
    func fail(_ code: SpeechHelperProtocol.ErrorCode, _ message: String) -> Never {
        send(.error(id: nil, code: code, message: message))
        exit(1)
    }
}

/// Turns one utterance into text.
protocol Recognizer: Sendable {
    var engine: String { get }
    func transcribe(_ pcm: Data) async throws -> String
}

/// SFSpeechRecognizer with on-device recognition required, for systems before macOS 26. The recogniser
/// is only read after it is made, and its results arrive on its own queue.
final class OnDeviceRecognizer: Recognizer, @unchecked Sendable {
    let engine = "sf-speech"
    let recognizer: SFSpeechRecognizer
    let rate: Double

    init(recognizer: SFSpeechRecognizer, rate: Double) {
        self.recognizer = recognizer
        self.rate = rate
    }

    func transcribe(_ pcm: Data) async throws -> String {
        guard !pcm.isEmpty else { return "" }
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition = true
        request.shouldReportPartialResults = false
        request.append(try Audio.buffer(pcm, rate: rate))
        request.endAudio()
        let once = Once()
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<String, Error>) in
                let task = recognizer.recognitionTask(with: request) { result, error in
                    if let result, result.isFinal {
                        once.run { continuation.resume(returning: result.bestTranscription.formattedString) }
                    } else if let error {
                        // "No speech detected" is an empty utterance, not a failure.
                        let nsError = error as NSError
                        if nsError.domain == "kAFAssistantErrorDomain", nsError.code == 1110 {
                            once.run { continuation.resume(returning: "") }
                        } else {
                            once.run { continuation.resume(throwing: error) }
                        }
                    }
                }
                once.keep(task)
            }
        } onCancel: {
            once.cancel()
        }
    }
}

#if compiler(>=6.2)
/// SpeechAnalyzer with a SpeechTranscriber, on macOS 26 and later: recognition on this Mac by design.
@available(macOS 26, *)
struct AnalyzerRecognizer: Recognizer {
    let engine = "speech-analyzer"
    let locale: Locale
    let rate: Double

    func transcribe(_ pcm: Data) async throws -> String {
        guard !pcm.isEmpty else { return "" }
        let transcriber = SpeechTranscriber(locale: locale, preset: .transcription)
        let analyzer = SpeechAnalyzer(modules: [transcriber])
        let source = try Audio.buffer(pcm, rate: rate)
        let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [transcriber]) ?? source.format
        let input = try Audio.convert(source, to: format)
        let collector = Task {
            var text = ""
            for try await result in transcriber.results where result.isFinal {
                text += String(result.text.characters)
            }
            return text
        }
        let (stream, continuation) = AsyncStream<AnalyzerInput>.makeStream()
        continuation.yield(AnalyzerInput(buffer: input))
        continuation.finish()
        do {
            try await analyzer.start(inputSequence: stream)
            try await analyzer.finalizeAndFinishThroughEndOfInput()
        } catch {
            collector.cancel()
            throw error
        }
        return try await collector.value.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// The recogniser for `language`, or the fatal error that stops the helper.
    static func make(language: String, rate: Double) async -> AnalyzerRecognizer {
        guard let supported = await SpeechTranscriber.supportedLocale(equivalentTo: Locale(identifier: language)) else {
            Lines.shared.fail(.localeUnsupported, "Apple speech does not support \(language)")
        }
        let transcriber = SpeechTranscriber(locale: supported, preset: .transcription)
        guard await AssetInventory.status(forModules: [transcriber]) == .installed else {
            Lines.shared.fail(.assetsMissing, "Apple's speech model for \(language) is not installed")
        }
        return AnalyzerRecognizer(locale: supported, rate: rate)
    }
}
#endif

/// The SFSpeechRecognizer path, or the fatal error that stops the helper.
func onDeviceRecognizer(language: String, rate: Double) -> OnDeviceRecognizer {
    guard let recognizer = SFSpeechRecognizer(locale: Locale(identifier: language)) else {
        Lines.shared.fail(.localeUnsupported, "Apple speech does not support \(language)")
    }
    guard recognizer.supportsOnDeviceRecognition else {
        Lines.shared.fail(.noOnDevice, "on-device recognition is not available for \(language)")
    }
    // The helper never asks: the Mac app asks the user once. Whether its permission reaches this helper is
    // for the system to decide; when it does not, this says so.
    guard SFSpeechRecognizer.authorizationStatus() == .authorized else {
        Lines.shared.fail(.notAuthorized, "speech recognition is not allowed for Jarvis: allow it in the Mac app")
    }
    return OnDeviceRecognizer(recognizer: recognizer, rate: rate)
}

/// Calls a continuation once, and keeps the recognition task so a cancel can stop it.
final class Once: @unchecked Sendable {
    private let lock = NSLock()
    private var done = false
    private var task: SFSpeechRecognitionTask?

    func run(_ body: () -> Void) {
        lock.lock()
        let first = !done
        done = true
        lock.unlock()
        if first { body() }
    }

    func keep(_ task: SFSpeechRecognitionTask) {
        lock.lock()
        self.task = task
        lock.unlock()
    }

    func cancel() {
        lock.lock()
        let task = self.task
        lock.unlock()
        task?.cancel()
    }
}

enum Audio {
    enum Failure: Error, LocalizedError {
        case format
        case convert(String)

        var errorDescription: String? {
            switch self {
            case .format: "the audio could not be prepared"
            case .convert(let reason): "the audio could not be converted: \(reason)"
            }
        }
    }

    /// PCM16 LE mono at `rate` as a float buffer.
    static func buffer(_ pcm: Data, rate: Double) throws -> AVAudioPCMBuffer {
        let samples = SpeechPCM.floats(pcm)
        guard let format = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: rate, channels: 1, interleaved: false),
              let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(samples.count)),
              let channel = buffer.floatChannelData?[0] else { throw Failure.format }
        samples.withUnsafeBufferPointer { channel.update(from: $0.baseAddress!, count: samples.count) }
        buffer.frameLength = AVAudioFrameCount(samples.count)
        return buffer
    }

    /// The buffer in `format`, converted when it differs.
    static func convert(_ buffer: AVAudioPCMBuffer, to format: AVAudioFormat) throws -> AVAudioPCMBuffer {
        guard buffer.format != format else { return buffer }
        guard let converter = AVAudioConverter(from: buffer.format, to: format) else { throw Failure.convert("no converter") }
        let capacity = AVAudioFrameCount((Double(buffer.frameLength) * format.sampleRate / buffer.format.sampleRate).rounded(.up)) + 1
        guard let output = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity) else { throw Failure.format }
        let fed = Fed(buffer)
        var problem: NSError?
        let status = converter.convert(to: output, error: &problem) { _, inputStatus in
            guard let input = fed.take() else {
                inputStatus.pointee = .endOfStream
                return nil
            }
            inputStatus.pointee = .haveData
            return input
        }
        if status == .error { throw Failure.convert(problem?.localizedDescription ?? "unknown") }
        return output
    }

    /// Hands the one input buffer to the converter once. The converter calls its input block on the
    /// calling thread, during `convert`.
    private final class Fed: @unchecked Sendable {
        private var buffer: AVAudioPCMBuffer?
        init(_ buffer: AVAudioPCMBuffer) { self.buffer = buffer }
        func take() -> AVAudioPCMBuffer? {
            defer { buffer = nil }
            return buffer
        }
    }
}

/// Runs the session's actions in the order they came: answers wait behind the utterances before them,
/// so the lines go out in the order of the brain's messages.
actor Dispatcher {
    private enum Job {
        case recognize(id: String, pcm: Data)
        case send(SpeechHelperProtocol.Output)
    }

    private let recognizer: any Recognizer
    private var queue: [Job] = []
    private var current: (id: String, task: Task<Void, Never>)?
    private var cancelled: Set<String> = []

    init(recognizer: any Recognizer) {
        self.recognizer = recognizer
    }

    func handle(_ action: SpeechSession.Action) {
        switch action {
        case .recognize(let id, let pcm):
            queue.append(.recognize(id: id, pcm: pcm))
        case .send(let output):
            queue.append(.send(output))
        case .cancel(let id):
            queue.removeAll { if case .recognize(id, _) = $0 { true } else { false } }
            if let current, current.id == id {
                cancelled.insert(id)
                current.task.cancel()
            }
        }
        runNext()
    }

    private func runNext() {
        while current == nil, !queue.isEmpty {
            switch queue.removeFirst() {
            case .send(let output):
                Lines.shared.send(output)
            case .recognize(let id, let pcm):
                let recognizer = self.recognizer
                let task = Task {
                    let output: SpeechHelperProtocol.Output
                    do {
                        output = .final(id: id, text: try await recognizer.transcribe(pcm))
                    } catch {
                        output = .error(id: id, code: .failed, message: String(error.localizedDescription.prefix(200)))
                    }
                    self.finished(id, output)
                }
                current = (id, task)
            }
        }
    }

    private func finished(_ id: String, _ output: SpeechHelperProtocol.Output) {
        if cancelled.remove(id) == nil { Lines.shared.send(output) }
        current = nil
        runNext()
    }
}

@main
struct SpeechHelper {
    static func main() async {
        let arguments = Array(CommandLine.arguments.dropFirst())
        func value(_ name: String) -> String? {
            arguments.firstIndex(of: name).flatMap { $0 + 1 < arguments.count ? arguments[$0 + 1] : nil }
        }
        guard let rateText = value("--rate"), let rate = Int(rateText), (8000...48000).contains(rate), let language = value("--language"), !language.isEmpty else {
            Lines.shared.note("usage: jarvis-speech --rate 8000..48000 --language TAG")
            Lines.shared.fail(.badInput, "usage: jarvis-speech --rate 8000..48000 --language TAG")
        }

        let recognizer: any Recognizer
        #if compiler(>=6.2)
        if #available(macOS 26, *) {
            recognizer = await AnalyzerRecognizer.make(language: language, rate: Double(rate))
        } else {
            recognizer = onDeviceRecognizer(language: language, rate: Double(rate))
        }
        #else
        recognizer = onDeviceRecognizer(language: language, rate: Double(rate))
        #endif

        let dispatcher = Dispatcher(recognizer: recognizer)
        let (actions, sink) = AsyncStream<SpeechSession.Action>.makeStream()
        Lines.shared.send(.ready(engine: recognizer.engine, locale: language))
        Lines.shared.note("ready (\(recognizer.engine), \(language))")

        // stdin is read on its own thread, in order; at its end the helper exits at once.
        Thread.detachNewThread {
            var session = SpeechSession(rate: rate)
            while true {
                let data = FileHandle.standardInput.availableData
                do throws(SpeechHelperProtocol.StreamError) {
                    if data.isEmpty {
                        try session.finish()
                        exit(0)
                    }
                    for action in try session.feed(data) { sink.yield(action) }
                } catch {
                    Lines.shared.fail(.badInput, error.message)
                }
            }
        }
        for await action in actions { await dispatcher.handle(action) }
    }
}
