import Foundation

/// The line protocol between the brain and the speech helper `jarvis-speech`.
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

    /// Why the stream cannot be read on: the helper answers with a fatal error.
    public struct StreamError: Error, Equatable, Sendable {
        public let message: String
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
                if buffer.count > SpeechHelperProtocol.maxLineBytes { throw .init(message: "a line is longer than 64 KiB") }
                break
            }
            let line = Data(buffer[buffer.startIndex..<newline])
            buffer.removeSubrange(buffer.startIndex...newline)
            guard line.count <= SpeechHelperProtocol.maxLineBytes else { throw .init(message: "a line is longer than 64 KiB") }
            if let input = try parse(line) { inputs.append(input) }
        }
        return inputs
    }

    private mutating func parse(_ line: Data) throws(SpeechHelperProtocol.StreamError) -> SpeechHelperProtocol.Input? {
        guard let object = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any],
              let type = object["type"] as? String, let id = object["id"] as? String, !id.isEmpty else {
            throw .init(message: "a line is not a message with a type and an id")
        }
        switch type {
        case "audio":
            guard let bytes = object["bytes"] as? Int, bytes >= 0, bytes <= SpeechHelperProtocol.maxAudioBytes, bytes % 2 == 0 else {
                throw .init(message: "an audio message needs an even byte count of at most 1048576")
            }
            if bytes == 0 { return .audio(id: id, pcm: Data()) }
            audio = (id, bytes)
            return nil
        case "end": return .end(id: id)
        case "cancel": return .cancel(id: id)
        default: throw .init(message: "unknown message type \(type)")
        }
    }
}

/// The audio of the utterances not yet ended, by id, kept to the 30 s an utterance may last.
public struct SpeechUtterances: Sendable {
    public let maxBytes: Int
    private var audio: [String: Data] = [:]
    private var tooLong: Set<String> = []

    public init(rate: Int) {
        maxBytes = rate * 2 * SpeechHelperProtocol.maxUtteranceSeconds
    }

    public mutating func append(_ id: String, _ pcm: Data) {
        guard !tooLong.contains(id) else { return }
        var data = audio[id, default: Data()]
        data.append(pcm)
        if data.count > maxBytes {
            audio[id] = nil
            tooLong.insert(id)
        } else {
            audio[id] = data
        }
    }

    /// The whole utterance at its end, or the error to answer instead.
    public mutating func end(_ id: String) -> Result<Data, SpeechHelperProtocol.StreamError> {
        defer {
            audio[id] = nil
            tooLong.remove(id)
        }
        if tooLong.contains(id) { return .failure(.init(message: "the utterance is longer than 30 s")) }
        return .success(audio[id] ?? Data())
    }

    public mutating func cancel(_ id: String) {
        audio[id] = nil
        tooLong.remove(id)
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
