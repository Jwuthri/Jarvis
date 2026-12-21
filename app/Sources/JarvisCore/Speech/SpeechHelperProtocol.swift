import Foundation

/// The line protocol between the brain and the speech helper `jarvis-speech`. The brain's stand-in helper
/// (tests/fixtures/fake_speech_helper.py) is the reference: for the same bytes on stdin this answers with
/// the same lines and the same exit code.
///
/// Brain to helper (stdin): one JSON object per line; an `audio` line is followed at once by exactly
/// `bytes` raw bytes of PCM16 LE mono at the helper's `--rate`.
///
///     {"type":"audio","id":"u-7","bytes":32000}\n<32000 bytes>
///     {"type":"end","id":"u-7"}\n
///     {"type":"cancel","id":"u-7"}\n
///
/// Helper to brain (stdout): one JSON object per line: `ready` once, first; per `end` exactly one `final`
/// (text "" when nothing was heard) or one `error` with that id; nothing for a `cancel`. An error with id
/// null is fatal: the helper then exits non-zero. Recognised text and audio never go to stderr.
public enum SpeechHelperProtocol {
    public static let maxAudioBytes = 1_048_576
    /// The longest line, its newline included.
    public static let maxLineBytes = 65_536
    public static let maxUtteranceSeconds = 30

    public enum ErrorCode: String, Sendable {
        case notAuthorized = "not_authorized"
        case noOnDevice = "no_on_device"
        case localeUnsupported = "locale_unsupported"
        case assetsMissing = "assets_missing"
        case badInput = "bad_input"
        case failed
    }

    /// A message from the brain.
    public enum Input: Sendable, Equatable {
        case audio(id: String, pcm: Data)
        case end(id: String)
        case cancel(id: String)
        /// A message with an id but a type this protocol does not have: answered, not fatal.
        case unknown(id: String)
    }

    /// A message to the brain, as one line of JSON ending in a newline.
    public enum Output: Sendable, Equatable {
        case ready(engine: String, locale: String)
        case final(id: String, text: String)
        case error(id: String?, code: ErrorCode, message: String)

        public var line: Data {
            let object: [String: Any] = switch self {
            case .ready(let engine, let locale): ["type": "ready", "engine": engine, "locale": locale, "on_device": true]
            case .final(let id, let text): ["type": "final", "id": id, "text": text]
            case .error(let id, let code, let message): ["type": "error", "id": id.map { $0 as Any } ?? NSNull(), "code": code.rawValue, "message": message]
            }
            // Every value is a string, a bool or null, so serialization cannot fail.
            var data = try! JSONSerialization.data(withJSONObject: object, options: [.sortedKeys, .withoutEscapingSlashes])
            data.append(0x0A)
            return data
        }
    }

    /// Why the stream cannot be read on: the helper answers with a fatal bad_input error and exits 1.
    public struct StreamError: Error, Equatable, Sendable {
        public let message: String

        static let longLine = StreamError(message: "a line is longer than 64 KiB")
        static let notJSON = StreamError(message: "a line is not JSON")
        static let noId = StreamError(message: "a message has no id")
        static let badSize = StreamError(message: "an audio message has a bad size")
    }
}

/// Cuts the brain's byte stream into messages: lines, and the raw bytes that follow an audio line.
public struct SpeechInputReader: Sendable {
    private var buffer = Data()
    /// The audio message whose bytes are being read.
    private var audio: (id: String, bytes: Int)?

    public init() {}

    /// The messages that `data` completes, in order. A malformed stream throws: after it the framing is lost.
    public mutating func feed(_ data: Data) throws(SpeechHelperProtocol.StreamError) -> [SpeechHelperProtocol.Input] {
        buffer.append(data)
        var inputs: [SpeechHelperProtocol.Input] = []
        while true {
            if let pending = audio {
                guard buffer.count >= pending.bytes else { break }
                let pcm = Data(buffer.prefix(pending.bytes))
                buffer.removeFirst(pending.bytes)
                audio = nil
                inputs.append(.audio(id: pending.id, pcm: pcm))
                continue
            }
            guard let newline = buffer.firstIndex(of: 0x0A) else {
                if buffer.count >= SpeechHelperProtocol.maxLineBytes { throw .longLine }
                break
            }
            let length = buffer.distance(from: buffer.startIndex, to: newline) + 1
            guard length <= SpeechHelperProtocol.maxLineBytes else { throw .longLine }
            let line = Data(buffer[buffer.startIndex..<newline])
            buffer.removeSubrange(buffer.startIndex...newline)
            if let input = try parse(line) { inputs.append(input) }
        }
        return inputs
    }

    /// Stdin closed. Audio cut short ends quietly; a line cut short is a malformed stream.
    public func finish() throws(SpeechHelperProtocol.StreamError) {
        if audio == nil, !buffer.isEmpty { throw .longLine }
    }

    private mutating func parse(_ line: Data) throws(SpeechHelperProtocol.StreamError) -> SpeechHelperProtocol.Input? {
        guard let json = try? JSONSerialization.jsonObject(with: line, options: [.fragmentsAllowed]) else { throw .notJSON }
        guard let object = json as? [String: Any], let id = object["id"] as? String else { throw .noId }
        switch object["type"] as? String {
        case "audio":
            guard let bytes = Self.count(object["bytes"]), (0...SpeechHelperProtocol.maxAudioBytes).contains(bytes) else { throw .badSize }
            if bytes == 0 { return .audio(id: id, pcm: Data()) }
            audio = (id, bytes)
            return nil
        case "end": return .end(id: id)
        case "cancel": return .cancel(id: id)
        default: return .unknown(id: id)
        }
    }

    /// The byte count as the reference reads it: a JSON integer (true and false count as 1 and 0, as in
    /// Python), never a number with a fraction or exponent part.
    private static func count(_ value: Any?) -> Int? {
        guard let number = value as? NSNumber else { return nil }
        if CFGetTypeID(number) == CFBooleanGetTypeID() { return number.boolValue ? 1 : 0 }
        guard !CFNumberIsFloatType(number) else { return nil }
        return Int(exactly: number)
    }
}

/// The audio of the utterances not yet ended, by id.
public struct SpeechUtterances: Sendable {
    public let maxBytes: Int
    private var audio: [String: Data] = [:]

    public init(rate: Int) {
        maxBytes = rate * 2 * SpeechHelperProtocol.maxUtteranceSeconds
    }

    public mutating func append(_ id: String, _ pcm: Data) {
        audio[id, default: Data()].append(pcm)
    }

    /// The whole utterance at its end, or the error to answer instead: it must be PCM16 of at most 30 s.
    public mutating func end(_ id: String) -> Result<Data, SpeechHelperProtocol.StreamError> {
        let data = audio.removeValue(forKey: id) ?? Data()
        guard data.count % 2 == 0, data.count <= maxBytes else {
            return .failure(.init(message: "the audio is not PCM16 of at most 30 s"))
        }
        return .success(data)
    }

    public mutating func cancel(_ id: String) {
        audio[id] = nil
    }
}

/// The helper's whole protocol, without the recogniser: it reads the stream and says what to do.
public struct SpeechSession: Sendable {
    public enum Action: Sendable, Equatable {
        /// Turn this utterance into text; answer with `final` (or an `error` with the id).
        case recognize(id: String, pcm: Data)
        /// Drop this utterance if it is being recognised: no answer for it.
        case cancel(id: String)
        case send(SpeechHelperProtocol.Output)
    }

    private var reader = SpeechInputReader()
    private var utterances: SpeechUtterances

    public init(rate: Int) {
        utterances = SpeechUtterances(rate: rate)
    }

    /// What `data` asks for, in order. A malformed stream throws: answer it as fatal and exit 1.
    public mutating func feed(_ data: Data) throws(SpeechHelperProtocol.StreamError) -> [Action] {
        try reader.feed(data).compactMap { input in
            switch input {
            case .audio(let id, let pcm):
                utterances.append(id, pcm)
                return nil
            case .end(let id):
                switch utterances.end(id) {
                case .success(let pcm): return .recognize(id: id, pcm: pcm)
                case .failure(let problem): return .send(.error(id: id, code: .badInput, message: problem.message))
                }
            case .cancel(let id):
                utterances.cancel(id)
                return .cancel(id: id)
            case .unknown(let id):
                return .send(.error(id: id, code: .badInput, message: "an unknown message type"))
            }
        }
    }

    /// Stdin closed: exit 0, unless a line was cut short (fatal).
    public func finish() throws(SpeechHelperProtocol.StreamError) {
        try reader.finish()
    }
}

/// PCM16 LE mono samples as floats in -1...1.
public enum SpeechPCM {
    public static func floats(_ pcm: Data) -> [Float] {
        var samples = [Float](repeating: 0, count: pcm.count / 2)
        pcm.withUnsafeBytes { raw in
            for index in samples.indices {
                let value = Int16(littleEndian: raw.loadUnaligned(fromByteOffset: index * 2, as: Int16.self))
                samples[index] = Float(value) / 32768
            }
        }
        return samples
    }
}
