import Foundation
import Testing
@testable import JarvisCore

/// A settings message as a brain with the work on this Mac sends it (only the parts the app reads, plus
/// one it does not).
private let localSettings = #"""
{"type":"settings","revision":3,"file":"/Users/me/.jarvis/settings.json",
 "values":{"language":"en-US","limits":{"offline":true,"memory":true}},
 "catalog":{"roles":[],"local":{
   "server":{"url":"http://127.0.0.1:11434/v1","reachable":true,"kind":"ollama","version":"0.13.5",
             "models":["qwen3:4b-instruct-2507","qwen3-vl:4b-instruct"],"refused":["gpt-oss:120b-cloud"],"reason":null},
   "speech":[{"engine":"whisper-server","ready":true},
             {"engine":"apple-speech","ready":false,"reason":"no Apple speech helper is set: start Jarvis from the Mac app, or give --speech-helper PATH"}]}},
 "running":[{"role":"voice","state":"ready","provider":"local","model":"apple-speech"},
            {"role":"worker","state":"unavailable","provider":"local","model":"qwen3:8b","reason":"the model qwen3:8b is not on the local server at 127.0.0.1:11434: run ollama pull qwen3:8b, or load it in LM Studio"},
            {"role":"control","state":"off","reason":"control jobs are not allowed"}],
 "egress":{"offline":true,"nothing_leaves":true,
   "lines":["Jarvis connects only to programs on this Mac: 127.0.0.1:11434 (Ollama).","Jarvis cannot see whether those programs send anything on."]}}
"""#

@Suite struct BrainStatusTests {
    private func status(_ json: String) throws -> BrainStatus {
        guard case .settings(let message) = try MessageCoding.decode(json) else {
            Issue.record("not a settings message")
            return BrainStatus(.null)
        }
        return message.status
    }

    @Test func readsWhatRunsOnThisMac() throws {
        let status = try status(localSettings)
        #expect(status.server?.kind == "ollama" && status.server?.models.count == 2)
        #expect(status.serverLine == "Ollama 0.13.5 at 127.0.0.1:11434: 2 models.")
        #expect(status.refusedLine == "Refused 1 model that runs outside this Mac: gpt-oss:120b-cloud.")
        #expect(status.appleSpeech?.ready == false && status.appleSpeech?.reason?.hasPrefix("no Apple speech helper is set") == true)
        #expect(status.unavailableRoles.map(\.role) == ["worker"])
        #expect(status.offline == true && status.language == "en-US")
        #expect(status.rolesOffThisMac.isEmpty, "every running role is on this Mac")
    }

    @Test func saysNothingLeavesOnlyWhenTheBrainSaysSo() throws {
        #expect(try status(localSettings).egressHeading == "What leaves your Mac: nothing (offline mode: the brain refuses other connections)")
        let online = localSettings.replacingOccurrences(of: #""egress":{"offline":true"#, with: #""egress":{"offline":false"#)
        #expect(try status(online).egressHeading == "What leaves your Mac: nothing")
        let leaving = localSettings.replacingOccurrences(of: #""nothing_leaves":true"#, with: #""nothing_leaves":false"#)
        #expect(try status(leaving).egressHeading == "What leaves your Mac:")
    }

    @Test func anOlderBrainSendsLess() throws {
        let old = #"{"type":"settings","revision":0,"values":{},"catalog":{},"running":[{"role":"voice","state":"ready","provider":"openai","model":"gpt-realtime-2.1"}]}"#
        let status = try status(old)
        #expect(status.server == nil && status.egress == nil && status.egressHeading == nil && status.offline == nil)
        #expect(status.rolesOffThisMac.map(\.role) == ["voice"], "an OpenAI voice keeps offline mode from starting")
    }

    @Test func anUnreachableServerSaysWhy() throws {
        let down = localSettings.replacingOccurrences(of: #""reachable":true"#, with: #""reachable":false"#)
            .replacingOccurrences(of: #""reason":null"#, with: #""reason":"no local server answers at 127.0.0.1:11434""#)
        #expect(try status(down).serverLine == "no local server answers at 127.0.0.1:11434")
    }

    @Test func theMessageEncodesBackAsItCame() throws {
        let message = try MessageCoding.decode(localSettings)
        let again = try JSONEncoder().encode(message)
        let original = try JSONSerialization.jsonObject(with: Data(localSettings.utf8)) as! NSDictionary
        let decoded = try JSONSerialization.jsonObject(with: again) as! NSDictionary
        #expect(original == decoded)
    }

    @Test func roleNamesAndPlaces() {
        #expect(BrainStatus.roleTitle("vision") == "Zoom" && BrainStatus.roleTitle("talk") == "Talk")
        #expect(BrainStatus.hostPort("http://127.0.0.1:1234/v1") == "127.0.0.1:1234")
        #expect(BrainStatus.hostPort("not a url") == "not a url")
    }
}

@MainActor
@Suite struct BrainStatusInSessionTests {
    @Test func theModelKeepsTheLastReportUntilTheBrainStops() throws {
        let model = SessionModel(effects: nil)
        model.receive(try MessageCoding.decode(localSettings))
        #expect(model.brainStatus?.server?.reachable == true)
        model.brainProcessChanged(.stopped("gone"))
        #expect(model.brainStatus == nil)
    }
}

@Suite struct LocalVoiceFlagTests {
    private func arguments(_ defaults: [String: Any], helper: String? = "/Applications/Jarvis.app/Contents/Helpers/jarvis-speech") -> [String] {
        BrainLaunch.arguments(BrainSettings.load(defaults: defaults, infoPlist: [:], speechHelper: helper))
    }

    @Test func theVoiceOnThisMacUsesAppleSpeechThroughTheHelper() {
        let args = arguments(["JarvisBackend": "local"])
        #expect(Array(args.prefix(11)) == [
            "-m", "jarvis", "serve", "--backend", "local", "--port", "0",
            "--model", "apple-speech", "--speech-helper", "/Applications/Jarvis.app/Contents/Helpers/jarvis-speech",
        ])
        #expect(arguments(["JarvisBackend": "openai"]).contains("--voice-from-app"), "Settings may change the voice while the brain runs")
        #expect(!arguments(["JarvisBackend": "openai"]).contains("--model"))
        #expect(arguments(["JarvisBackend": "local", "JarvisLocalSpeech": "whisper-small"]).contains("whisper-small"))
        let noHelper = arguments(["JarvisBackend": "local"], helper: nil)
        #expect(noHelper.contains("apple-speech") && !noHelper.contains("--speech-helper"), "without a helper the brain reports it")
    }

    @Test func offlineIsOneFlag() {
        #expect(arguments(["JarvisOffline": true]).contains("--offline"))
        #expect(!arguments([:]).contains("--offline") && !arguments([:]).contains("--no-offline"), "never chosen here: the settings file decides")
        #expect(arguments(["JarvisOffline": false]).contains("--no-offline"))
        #expect(VoiceBackend.local.title == "this Mac")
    }

    @Test func whatTheBrainRunsIsKeptForTheNextStart() throws {
        let name = "dev.jarvis.app.remember-tests"
        UserDefaults().removePersistentDomain(forName: name)
        let store = try #require(UserDefaults(suiteName: name))
        func status(_ provider: String, _ model: String, offline: Bool) throws -> BrainStatus {
            let json = #"{"values":{"roles":{"voice":{"provider":"\#(provider)","model":"\#(model)"}},"limits":{"offline":\#(offline)}}}"#
            return BrainStatus(try JSONDecoder().decode(JSONValue.self, from: Data(json.utf8)))
        }
        #expect(try !BrainSettings.remember(status("openai", "gpt-realtime-2.1", offline: false), in: store))
        #expect(try BrainSettings.remember(status("local", "qwen3-asr-0.6b", offline: true), in: store))
        let kept = BrainLaunch.arguments(BrainSettings.load(defaults: store.dictionaryRepresentation(), infoPlist: [:]))
        #expect(kept.contains("local") && kept.contains("qwen3-asr-0.6b") && kept.contains("--offline"))
        #expect(try BrainSettings.remember(status("openai", "gpt-realtime-2.1", offline: false), in: store))
        #expect(BrainSettings.load(defaults: store.dictionaryRepresentation(), infoPlist: [:]).backend == "openai")
        store.set("fake", forKey: "JarvisBackend")
        #expect(try !BrainSettings.remember(status("local", "apple-speech", offline: true), in: store), "the test voice stays")
    }

    @Test func theHelperIsFoundInsideTheApp() {
        let bundle = URL(fileURLWithPath: "/Applications/Jarvis.app")
        #expect(BrainLaunch.speechHelper(bundle: bundle, isExecutable: { $0 == "/Applications/Jarvis.app/Contents/Helpers/jarvis-speech" })
            == "/Applications/Jarvis.app/Contents/Helpers/jarvis-speech")
        #expect(BrainLaunch.speechHelper(bundle: bundle, isExecutable: { _ in false }) == nil)
    }
}

private func line(_ text: String) -> Data { Data((text + "\n").utf8) }

@Suite struct SpeechHelperProtocolTests {
    /// The brain's side of one short exchange: two audio pieces, an end, a second utterance cancelled.
    private func sample() -> Data {
        var data = Data()
        data.append(Data(#"{"type":"audio","id":"u-1","bytes":4}"#.utf8) + Data([0x0A]))
        data.append(Data([0x00, 0x40, 0x00, 0xC0]))
        data.append(Data(#"{"type":"audio","id":"u-1","bytes":2}"#.utf8) + Data([0x0A]))
        data.append(Data([0xFF, 0x7F]))
        data.append(Data(#"{"type":"end","id":"u-1"}"#.utf8) + Data([0x0A]))
        data.append(Data(#"{"type":"audio","id":"u-2","bytes":2}"#.utf8) + Data([0x0A]))
        data.append(Data([0x01, 0x00]))
        data.append(Data(#"{"type":"cancel","id":"u-2"}"#.utf8) + Data([0x0A]))
        return data
    }

    @Test func readsTheExchangeWhateverTheChunks() throws {
        let expected: [SpeechHelperProtocol.Input] = [
            .audio(id: "u-1", pcm: Data([0x00, 0x40, 0x00, 0xC0])), .audio(id: "u-1", pcm: Data([0xFF, 0x7F])), .end(id: "u-1"),
            .audio(id: "u-2", pcm: Data([0x01, 0x00])), .cancel(id: "u-2"),
        ]
        var whole = SpeechInputReader()
        #expect(try whole.feed(sample()) == expected)
        // Byte by byte: audio bytes that look like newlines are still audio.
        var bytewise = SpeechInputReader()
        var inputs: [SpeechHelperProtocol.Input] = []
        for byte in sample() { inputs += try bytewise.feed(Data([byte])) }
        #expect(inputs == expected)
    }

    @Test func aBrokenStreamIsFatalWithTheReferenceWords() {
        func problem(_ data: Data) -> String? {
            var reader = SpeechInputReader()
            do throws(SpeechHelperProtocol.StreamError) {
                _ = try reader.feed(data)
                try reader.finish()
                return nil
            } catch {
                return error.message
            }
        }
        #expect(problem(Data("not json\n".utf8)) == "a line is not JSON")
        #expect(problem(Data("\n".utf8)) == "a line is not JSON")
        #expect(problem(line(#"{"type":"end"}"#)) == "a message has no id")
        #expect(problem(line("5")) == "a message has no id")
        #expect(problem(line(#"{"type":"audio","id":"u-1","bytes":1048577}"#)) == "an audio message has a bad size")
        #expect(problem(line(#"{"type":"audio","id":"u-1","bytes":2.0}"#)) == "an audio message has a bad size")
        #expect(problem(line(#"{"type":"audio","id":"u-1","bytes":-2}"#)) == "an audio message has a bad size")
        #expect(problem(Data(repeating: 0x41, count: 65_536)) == "a line is longer than 64 KiB")
        #expect(problem(Data(#"{"type":"end","id":"u-1"}"#.utf8)) == "a line is longer than 64 KiB", "a line cut short by the end of stdin")
        var longest = Data(repeating: 0x20, count: 65_535)
        longest.append(0x0A)
        #expect(problem(longest) == "a line is not JSON", "65,536 bytes with the newline is still a line")
        var cut = line(#"{"type":"audio","id":"u-1","bytes":8}"#)
        cut.append(contentsOf: [1, 2])
        #expect(problem(cut) == nil, "audio cut short by the end of stdin ends quietly")
    }

    @Test func badMessagesThatKeepTheFramingAreAnswered() throws {
        var session = SpeechSession(rate: 16000)
        var stream = Data()
        stream.append(line(#"{"type":"stop","id":"u-1"}"#))
        stream.append(line(#"{"id":"u-2"}"#))
        stream.append(line(#"{"type":"audio","id":"u-3","bytes":3}"#))
        stream.append(Data([1, 2, 3]))
        stream.append(line(#"{"type":"end","id":"u-3"}"#))
        stream.append(line(#"{"type":"audio","id":"u-4","bytes":true}"#))
        stream.append(Data([9]))
        stream.append(line(#"{"type":"audio","id":"u-4","bytes":1}"#))
        stream.append(Data([9]))
        stream.append(line(#"{"type":"end","id":"u-4"}"#))
        let actions: [SpeechSession.Action] = try session.feed(stream)
        let expected: [SpeechSession.Action] = [
            .send(.error(id: "u-1", code: .badInput, message: "an unknown message type")),
            .send(.error(id: "u-2", code: .badInput, message: "an unknown message type")),
            .send(.error(id: "u-3", code: .badInput, message: "the audio is not PCM16 of at most 30 s")),
            .recognize(id: "u-4", pcm: Data([9, 9])),
        ]
        #expect(actions == expected)
    }

    @Test func answersAreOneLineOfJSONEach() throws {
        func object(_ output: SpeechHelperProtocol.Output) throws -> [String: Any] {
            let line = output.line
            #expect(line.last == 0x0A && line.dropLast().contains(0x0A) == false)
            return try JSONSerialization.jsonObject(with: line) as! [String: Any]
        }
        let ready = try object(.ready(engine: "sf-speech", locale: "en-US"))
        #expect(ready["type"] as? String == "ready" && ready["on_device"] as? Bool == true && ready["engine"] as? String == "sf-speech")
        let final = try object(.final(id: "u-7", text: "what time is it\nnow"))
        #expect(final["id"] as? String == "u-7" && final["text"] as? String == "what time is it\nnow")
        let fatal = try object(.error(id: nil, code: .noOnDevice, message: "on-device recognition is not available for en-US"))
        #expect(fatal["id"] is NSNull && fatal["code"] as? String == "no_on_device")
    }

    @Test func anUtteranceIsPCM16OfAtMost30Seconds() throws {
        var utterances = SpeechUtterances(rate: 10)
        #expect(utterances.maxBytes == 600)
        utterances.append("u-1", Data(repeating: 1, count: 400))
        utterances.append("u-1", Data(repeating: 2, count: 200))
        #expect(try utterances.end("u-1").get().count == 600)
        utterances.append("u-2", Data(repeating: 1, count: 602))
        guard case .failure(let problem) = utterances.end("u-2") else { Issue.record("a long utterance passed"); return }
        #expect(problem.message == "the audio is not PCM16 of at most 30 s")
        utterances.append("u-5", Data(repeating: 1, count: 3))
        #expect((try? utterances.end("u-5").get()) == nil, "an odd byte count is not PCM16")
        #expect(try utterances.end("u-3").get().isEmpty, "an end with no audio is an empty utterance")
        utterances.append("u-4", Data(repeating: 1, count: 2))
        utterances.cancel("u-4")
        #expect(try utterances.end("u-4").get().isEmpty)
    }

    @Test func samplesBecomeFloats() {
        #expect(SpeechPCM.floats(Data([0x00, 0x40, 0x00, 0xC0, 0xFF, 0x7F])) == [Float(0.5), -0.5, Float(32767) / 32768])
    }
}

/// The brain's stand-in helper is the reference for the protocol. CI records its answers to a set of
/// exchanges (app/scripts/speech_exchange.py) into $JARVIS_SPEECH_EXCHANGE; this replays the same bytes
/// through the helper's protocol code, with the stand-in's text as the recognised text, and must answer
/// with the same lines and exit code.
@Suite struct SpeechExchangeTests {
    private static let folder = ProcessInfo.processInfo.environment["JARVIS_SPEECH_EXCHANGE"]

    /// What the helper answers for `data`, read in pieces of `chunk` bytes, and its exit code.
    private func replay(_ data: Data, chunk: Int, text: String) -> (lines: [SpeechHelperProtocol.Output], exit: Int32) {
        var session = SpeechSession(rate: 16000)
        var lines: [SpeechHelperProtocol.Output] = []
        var offset = 0
        do throws(SpeechHelperProtocol.StreamError) {
            while offset < data.count {
                let piece = data.subdata(in: offset..<min(data.count, offset + chunk))
                offset += piece.count
                for action in try session.feed(piece) {
                    switch action {
                    case .recognize(let id, _): lines.append(.final(id: id, text: text))
                    case .send(let output): lines.append(output)
                    case .cancel: break
                    }
                }
            }
            try session.finish()
            return (lines, 0)
        } catch {
            lines.append(.error(id: nil, code: .badInput, message: error.message))
            return (lines, 1)
        }
    }

    @Test(.enabled(if: folder != nil, "set JARVIS_SPEECH_EXCHANGE to a folder written by app/scripts/speech_exchange.py"))
    func answersLikeTheReferenceHelper() throws {
        let folder = URL(fileURLWithPath: try #require(Self.folder), isDirectory: true)
        let names = try FileManager.default.contentsOfDirectory(atPath: folder.path).filter { $0.hasSuffix(".bin") }.sorted()
        #expect(names.count >= 20, "the exchanges were not all written")
        for name in names {
            let stem = String(name.dropLast(4))
            let input = try Data(contentsOf: folder.appending(path: name))
            let expected = try JSONSerialization.jsonObject(with: Data(contentsOf: folder.appending(path: stem + ".json"))) as! [String: Any]
            let expectedLines = expected["lines"] as! [[String: Any]]
            for chunk in [input.count, 997, 1] where chunk > 0 {
                let (lines, exit) = replay(input, chunk: chunk, text: "hello there")
                #expect(exit == (expected["exit"] as! NSNumber).int32Value, "\(stem): exit code")
                let ours = try lines.map { try JSONSerialization.jsonObject(with: $0.line) as! NSDictionary }
                #expect(ours == expectedLines.map { $0 as NSDictionary }, "\(stem) in pieces of \(chunk): \(ours) is not \(expectedLines)")
            }
        }
    }
}

/// The start flags the app builds, written for the brain's own parser to check
/// (app/scripts/check_brain_flags.py) when $JARVIS_BRAIN_ARGUMENTS names a file.
@Suite struct BrainArgumentsForTheParserTests {
    @Test(.enabled(if: ProcessInfo.processInfo.environment["JARVIS_BRAIN_ARGUMENTS"] != nil, "set JARVIS_BRAIN_ARGUMENTS to a file to write"))
    func writeTheFlagsTheAppPasses() throws {
        let path = try #require(ProcessInfo.processInfo.environment["JARVIS_BRAIN_ARGUMENTS"])
        let helper = "/Applications/Jarvis.app/Contents/Helpers/jarvis-speech"
        let cases: [(String, BrainSettings)] = [
            ("cloud-voice-defaults", BrainSettings(repository: nil, backend: "openai", extraArguments: [])),
            ("cloud-voice-background", BrainSettings(repository: nil, backend: "openai", extraArguments: [], control: .background, echo: .speakersNoTalkingOver, ask: .each, memory: false, dayCap: 5)),
            ("voice-on-this-mac", BrainSettings(repository: nil, backend: "local", extraArguments: [], control: .dryRun, echo: .headset, speechHelper: helper)),
            ("voice-on-this-mac-offline", BrainSettings(repository: nil, backend: "local", extraArguments: [], control: .off, offline: true, speechHelper: helper)),
            ("my-mouse", BrainSettings(repository: nil, backend: "gemini", extraArguments: [], control: .drive, dayCap: 0)),
        ]
        let entries = cases.map { name, settings -> [String: Any] in
            let arguments = BrainLaunch.arguments(settings)
            #expect(Array(arguments.prefix(3)) == ["-m", "jarvis", "serve"])
            return ["name": name, "argv": Array(arguments.dropFirst(2))]
        }
        try JSONSerialization.data(withJSONObject: entries, options: [.prettyPrinted, .sortedKeys]).write(to: URL(fileURLWithPath: path))
    }
}
