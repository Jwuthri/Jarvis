import Foundation
import Testing
@testable import JarvisCore

/// The repository root, found from this file's path (app/Tests/JarvisCoreTests/...).
let repositoryRoot = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
    .deletingLastPathComponent().deletingLastPathComponent()

private func loadJSON(_ relativePath: String) throws -> [String: Any] {
    let data = try Data(contentsOf: repositoryRoot.appendingPathComponent(relativePath))
    return try #require(try JSONSerialization.jsonObject(with: data) as? [String: Any])
}

private func schema() throws -> [String: Any] { try loadJSON("protocol/jarvis.v1.json") }

/// The message definitions named in clientMessage or brainMessage oneOf.
private func messageTypes(_ direction: String) throws -> [String] {
    let defs = try #require(try schema()["$defs"] as? [String: Any])
    let union = try #require(defs[direction] as? [String: Any])
    let refs = try #require(union["oneOf"] as? [[String: String]])
    return refs.compactMap { $0["$ref"]?.replacingOccurrences(of: "#/$defs/", with: "") }
}

private func examples(of type: String) throws -> [[String: Any]] {
    let defs = try #require(try schema()["$defs"] as? [String: Any])
    let definition = try #require(defs[type] as? [String: Any])
    return try #require(definition["examples"] as? [[String: Any]])
}

private func hex(_ data: Data) -> String { data.map { String(format: "%02x", $0) }.joined() }

private func bytes(_ hex: String) -> Data {
    var data = Data()
    var index = hex.startIndex
    while index < hex.endIndex {
        let next = hex.index(index, offsetBy: 2)
        data.append(UInt8(hex[index..<next], radix: 16)!)
        index = next
    }
    return data
}

/// JSON equality as JSONSerialization sees it (so 1 and 1.0 are equal, key order does not matter).
private func sameJSON(_ a: Data, _ b: Data) throws -> Bool {
    let left = try JSONSerialization.jsonObject(with: a) as AnyObject
    let right = try JSONSerialization.jsonObject(with: b) as AnyObject
    return left.isEqual(right)
}

@Suite struct ProtocolTests {
    @Test func swiftKnowsExactlyTheSchemaMessageTypes() throws {
        #expect(Set(try messageTypes("clientMessage")) == ClientMessage.allTypes.union(ClientMessage.unsentTypes))
        #expect(Set(try messageTypes("brainMessage")) == BrainMessage.allTypes.union(BrainMessage.ignoredTypes))
        #expect(ClientMessage.allTypes.isDisjoint(with: ClientMessage.unsentTypes))
        #expect(BrainMessage.allTypes.isDisjoint(with: BrainMessage.ignoredTypes))
    }

    /// The settings screen's messages are left alone for now: they decode as unknown, never fail.
    @Test(arguments: BrainMessage.ignoredTypes.sorted())
    func ignoredBrainMessagesDecodeAsUnknown(type: String) throws {
        for example in try examples(of: type) {
            let message = try JSONDecoder().decode(BrainMessage.self, from: try JSONSerialization.data(withJSONObject: example))
            #expect(message == .unknown(type: type))
        }
    }

    @Test func interruptAndRevokeCarryOnlyWhatIsSet() throws {
        #expect(try MessageCoding.encode(.interrupt) == #"{"type":"interrupt"}"#)
        #expect(try MessageCoding.encode(.approvalRevoke(ApprovalRevoke(access: nil))) == #"{"type":"approval.revoke"}"#)
        #expect(try MessageCoding.encode(.approvalRevoke(ApprovalRevoke(access: "control"))) == #"{"access":"control","type":"approval.revoke"}"#)
        let once = ConfirmReply(confirmId: "c-1", yes: true, via: "click")
        #expect(try !MessageCoding.encode(.confirmReply(once)).contains("remember"))
    }

    @Test func playbackCarriesTheOutputLatencyOnlyWhenKnown() throws {
        let known = Playback(response: 7, playedMs: 2340, state: "done", underruns: 0, latencyMs: 40)
        #expect(try MessageCoding.encode(.playback(known)).contains(#""latency_ms":40"#))
        let unknown = Playback(response: 8, playedMs: 610, state: "flushed", underruns: 1)
        #expect(try !MessageCoding.encode(.playback(unknown)).contains("latency_ms"))
        #expect(Playback.latencyMs(seconds: 0.0124) == 12)
        #expect(Playback.latencyMs(seconds: 0) == 0)
        #expect(Playback.latencyMs(seconds: 3) == Playback.maxLatencyMs, "the schema allows at most 1000 ms")
        #expect(Playback.latencyMs(seconds: .nan) == nil)
        #expect(Playback.latencyMs(seconds: .infinity) == nil)
        #expect(Playback.latencyMs(seconds: -0.01) == nil)
    }

    /// Every example of every client message decodes and encodes back to the same JSON, so a field the
    /// Swift types do not model (or name differently) fails here.
    @Test(arguments: ClientMessage.allTypes.sorted())
    func clientExamplesRoundTrip(type: String) throws {
        for example in try examples(of: type) {
            let original = try JSONSerialization.data(withJSONObject: example)
            let message = try JSONDecoder().decode(ClientMessage.self, from: original)
            #expect(message.type == type)
            let again = try JSONEncoder().encode(message)
            #expect(try sameJSON(original, again), "\(type): \(String(decoding: again, as: UTF8.self))")
        }
    }

    @Test(arguments: BrainMessage.allTypes.sorted())
    func brainExamplesRoundTrip(type: String) throws {
        for example in try examples(of: type) {
            let original = try JSONSerialization.data(withJSONObject: example)
            let message = try JSONDecoder().decode(BrainMessage.self, from: original)
            if case .unknown = message { Issue.record("\(type) decoded as unknown") }
            let again = try JSONEncoder().encode(message)
            #expect(try sameJSON(original, again), "\(type): \(String(decoding: again, as: UTF8.self))")
        }
    }

    @Test func unknownBrainMessageIsIgnoredNotFatal() throws {
        let message = try MessageCoding.decode(#"{"type":"settings.changed","x":1}"#)
        #expect(message == .unknown(type: "settings.changed"))
    }

    @Test func unknownFieldsAreIgnored() throws {
        let message = try MessageCoding.decode(#"{"type":"pong","t_us":5,"later_field":true}"#)
        #expect(message == .pong(Clock(tUs: 5)))
    }

    @Test func clientResultNeedsOutputEvenWhenNull() throws {
        let ok = try JSONDecoder().decode(ClientMessage.self, from: Data(#"{"type":"client.result","call_id":"c","ok":false,"output":null}"#.utf8))
        let encoded = try MessageCoding.encode(ok)
        #expect(encoded.contains(#""output":null"#))
        #expect(throws: DecodingError.self) {
            try JSONDecoder().decode(ClientMessage.self, from: Data(#"{"type":"client.result","call_id":"c","ok":false}"#.utf8))
        }
    }

    @Test func helloOmitsAbsentSessionId() throws {
        let hello = ClientMessage.hello(Hello(v: 1, token: "t", sessionId: nil, client: ClientInfo(kind: "mac", version: "0.1.0", tools: []), micRates: [24000]))
        let text = try MessageCoding.encode(hello)
        #expect(!text.contains("session_id"))
        #expect(text.contains(#""kind":"mac""#))
    }
}

@Suite struct FrameTests {
    private func check(_ entry: [String: Any]) throws {
        let kindValue = try #require(entry["kind"] as? Int)
        let kind = try #require(FrameKind(rawValue: UInt8(kindValue)))
        let tUsText = try #require(entry["t_us"] as? String)
        let flags = try #require(entry["flags"] as? Int)
        let stream = try #require(entry["stream"] as? Int)
        let seq = try #require(entry["seq"] as? Int)
        let payload = try #require(entry["payload_hex"] as? String)
        let frame = Frame(
            kind: kind, flags: UInt8(flags), stream: UInt16(stream), seq: UInt32(seq),
            tUs: try #require(UInt64(tUsText)), payload: bytes(payload)
        )
        let expected = try #require(entry["frame_hex"] as? String)
        #expect(hex(try frame.encoded()) == expected, "\(entry["name"] ?? "")")
        #expect(try Frame.decode(bytes(expected)) == frame)
    }

    @Test func protocolExamples() throws {
        let binary = try #require(try schema()["x-binary"] as? [String: Any])
        let entries = try #require(binary["examples"] as? [[String: Any]])
        #expect(entries.count >= 2)
        for entry in entries { try check(entry) }
    }

    /// The same fixtures the Python and JavaScript framing tests use.
    @Test func sharedFixtures() throws {
        let entries = try #require(try loadJSON("tests/fixtures/wire_frames.json")["frames"] as? [[String: Any]])
        #expect(entries.count >= 9)
        for entry in entries { try check(entry) }
    }

    @Test func rejectsShortUnknownAndReserved() throws {
        #expect(throws: FrameError.tooShort(15)) { try Frame.decode(Data(count: 15)) }
        var unknown = Data(count: 16)
        unknown[0] = 9
        #expect(throws: FrameError.unknownKind(9)) { try Frame.decode(unknown) }
        #expect(throws: FrameError.reservedFlags(4)) { try Frame(kind: .mic, flags: 4, seq: 0, tUs: 0, payload: Data()).encoded() }
    }

    @Test func decodeKeepsUnknownFlagsAndSlicedInput() throws {
        let raw = bytes("04ff0001000000020000000000000003abcd")
        let sliced = (Data([0, 0]) + raw).dropFirst(2)
        let frame = try Frame.decode(Data(sliced))
        #expect(frame.flags == 0xFF && frame.stream == 1 && frame.seq == 2 && frame.tUs == 3 && frame.payload == Data([0xAB, 0xCD]))
    }

    @Test func seqWrapsPerKind() {
        var counter = SeqCounter()
        #expect(counter.take(.mic) == 0)
        #expect(counter.take(.mic) == 1)
        #expect(counter.take(.screen) == 0)
    }

    @Test func responseNewerIsModular() {
        #expect(ResponseNumber.newer(1, than: 0))
        #expect(!ResponseNumber.newer(0, than: 0))
        #expect(ResponseNumber.newer(0, than: 65535))
        #expect(!ResponseNumber.newer(65535, than: 0))
        #expect(!ResponseNumber.newer(0x8000, than: 0))
    }
}

@Suite struct AudioRatesTests {
    @Test func echoCancelIsReadAndOptional() throws {
        let decoder = JSONDecoder()
        let on = try decoder.decode(AudioRates.self, from: Data(#"{"in_rate":24000,"out_rate":24000,"echo_cancel":true}"#.utf8))
        #expect(on.echoCancel == true)
        let old = try decoder.decode(AudioRates.self, from: Data(#"{"in_rate":24000,"out_rate":24000}"#.utf8))
        #expect(old.echoCancel == nil)  // a brain that cannot cancel: the app keeps Apple's voice processing
    }
}
