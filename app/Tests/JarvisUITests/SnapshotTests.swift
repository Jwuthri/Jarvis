import AppKit
import AVFoundation
import Foundation
import ImageIO
import JarvisCore
import Metal
import SwiftUI
import Testing
import UniformTypeIdentifiers
@testable import JarvisUI

// Renders the main views to PNG files with fixed sample data and the still orb, so the design can be
// checked without launching the app. The files go to $JARVIS_SNAPSHOT_DIR (CI uploads that folder as
// the ui-snapshots artifact), else to a temporary folder.

/// The platform side of a session, doing nothing: the sample session never touches a device.
@MainActor
private final class QuietEffects: SessionEffects {
    func send(_ message: ClientMessage) -> Bool { true }
    func silenceVoice() {}
    func gateChanged(_ gate: LiveGate) {}
    func paceChanged(_ pace: CapturePace) {}
    func dropFrames(_ kind: FrameKind) {}
    func dropSnapshot(id: UInt16) -> Bool { false }
    func dropSnapshots() -> [UInt16] { [] }
    func enqueueSnapshot(id: UInt16, image: Data) {}
    func forceScreenFrame() {}
    func takeSnapshot(id: UInt16, ticket: SnapshotTicket) {}
    func startAudio() async throws {}
    func stopAudio() async {}
    func openShare() async throws -> ShareInfo? { ShareInfo(label: "Notes", width: 1512, height: 982) }
    func closeShare() {}
    func openCamera() async throws -> String { "Camera" }
    func closeCamera() {}
    func cursorChanged(_ cursor: JarvisCursor?) {}
}

@MainActor
private final class QuietCommands: AppCommands {
    func restartBrain() {}
    func reconnect() {}
    func showTranscript() {}
    func showSettings() {}
    func showDiagnostics() {}
    func toggleConsole() {}
    func openConsole() {}
    func closeConsole() {}
    var cameraSession: AVCaptureSession? { nil }
}

/// A session in the middle of things: a finished read job, a background job in Notes with its pointer,
/// costs and an approval.
@MainActor
private struct Sample {
    static let start = 1_800_000_000.0
    let effects = QuietEffects()
    let commands = QuietCommands()
    let ui = UIState()
    let levels = LiveLevels()
    let model: SessionModel
    /// The moment every picture shows: 42 s into the Notes job.
    let now = start + 60

    init(controlRunning: Bool = true) async {
        let clock = Clock()
        model = SessionModel(effects: effects, now: { clock.value })
        func receive(_ json: String) { model.receive(try! MessageCoding.decode(json)) }
        let welcome = """
        {"type":"welcome","v":1,"session_id":"s-1","resumed":false,"provider":"openai","model":"gpt-realtime","voice":"marin",
         "audio":{"in_rate":24000,"out_rate":24000},"caps":{"video":"images","max_fps":1},
         "sync":{"confirms":[],"questions":[],"jobs":[],"halted":false,"pace":{"screen_fps":1,"camera_fps":0,"heartbeat_s":30}}}
        """
        guard case .welcome(let w) = try! MessageCoding.decode(welcome) else { fatalError("bad welcome") }
        model.linkChanged(.open, welcome: w)
        receive(#"{"type":"state","live":"listening","worker":"idle","halted":false}"#)
        await model.start()
        await model.startSharing()
        receive(#"{"type":"transcript","role":"user","text":"What is on my calendar on Friday?","final":true,"turn":1}"#)
        receive(#"{"type":"task","job_id":"job-1","phase":"started","text":"Looked in Calendar","cost_usd":0,"access":"read"}"#)
        clock.value = Sample.start + 18
        receive(#"{"type":"task","job_id":"job-1","phase":"done","text":"Two events on Friday.","cost_usd":0.02}"#)
        receive(#"{"type":"transcript","role":"model","text":"Friday has two things: a design review at ten and lunch with Sam at half past twelve.","final":true,"turn":2}"#)
        receive(#"{"type":"transcript","role":"user","text":"Add milk to my shopping list.","final":true,"turn":3}"#)
        receive(#"{"type":"transcript","role":"model","text":"I will add it in Notes.","final":true,"turn":4}"#)
        receive(#"{"type":"usage","usd_session":0.42,"usd_hour":0.9,"usd_today":3.2,"cap_hour_usd":2,"cap_day_usd":5,"estimated":false}"#)
        if controlRunning {
            receive(#"{"type":"approvals","approvals":[{"access":"control","until":"brain_stop","text":"work in Notes","app":"Notes"}]}"#)
            receive(#"{"type":"task","job_id":"job-9","phase":"started","text":"Add milk to Shopping","cost_usd":0,"access":"control","app":"Notes","approval":"session"}"#)
            for note in ["Find the app Notes", "Open the list Shopping", "Click at 512, 300", "Type 4 characters"] {
                receive(#"{"type":"task","job_id":"job-9","phase":"note","text":"\#(note)","cost_usd":0.01}"#)
            }
            receive(#"""
            {"type":"cursor","job_id":"job-9","phase":"begin","mode":"background","x":812.0,"y":380.0,"label":"type 4 characters","window":{"id":4711,"app":"Notes","bundle_id":"com.apple.Notes","x":300.0,"y":80.0,"w":900.0,"h":640.0}}
            """#)
            receive(#"{"type":"state","live":"listening","worker":"running","halted":false}"#)
        }
    }

    /// A permission card as the brain asks for a background job.
    static func askingCard() -> ConfirmCard {
        let model = SessionModel(effects: QuietEffects(), now: { start })
        let welcome = """
        {"type":"welcome","v":1,"session_id":"s-2","resumed":false,"provider":"fake","model":"parrot","voice":"none",
         "audio":{"in_rate":24000,"out_rate":24000},"caps":{"video":"images","max_fps":1},
         "sync":{"confirms":[],"questions":[],"jobs":[],"halted":false,"pace":{"screen_fps":1,"camera_fps":0,"heartbeat_s":30}}}
        """
        guard case .welcome(let w) = try! MessageCoding.decode(welcome) else { fatalError("bad welcome") }
        model.linkChanged(.open, welcome: w)
        model.receive(try! MessageCoding.decode(#"{"type":"task","job_id":"job-9","phase":"waiting","text":"add milk","cost_usd":0,"access":"control","app":"Notes"}"#))
        model.receive(try! MessageCoding.decode(#"""
        {"type":"confirm.request","confirm_id":"c-1","job_id":"job-9","action":"worker.control","detail":"add milk","question":"I see only the Notes window. Your mouse and keyboard stay yours.","tier":"click","expires_ms":60000,"options":["once","session"]}
        """#))
        return model.confirms[0]
    }
}

@MainActor
private final class Clock {
    var value = Sample.start
}

@MainActor
@Suite(.serialized) struct SnapshotTests {
    static var folder: URL {
        if let path = ProcessInfo.processInfo.environment["JARVIS_SNAPSHOT_DIR"], !path.isEmpty {
            return URL(fileURLWithPath: path, isDirectory: true)
        }
        return FileManager.default.temporaryDirectory.appending(path: "jarvis-ui-snapshots", directoryHint: .isDirectory)
    }

    /// The sample's choices, in a defaults suite of their own: background control, speakers.
    private static let choices: UserDefaults = {
        let defaults = UserDefaults(suiteName: "dev.jarvis.app.snapshots")!
        defaults.set(ControlChoice.background.rawValue, forKey: BrainSettings.controlKey)
        defaults.set(EchoChoice.speakers.rawValue, forKey: BrainSettings.echoKey)
        return defaults
    }()

    private func framed(_ view: some View, width: CGFloat, height: CGFloat?) -> some View {
        view
            .padding(24)
            .frame(width: width, height: height, alignment: .topLeading)
            .background(Palette.background)
            .environment(\.jarvisAnimates, false)
            .environment(\.colorScheme, .dark)
            .defaultAppStorage(Self.choices)
    }

    /// Renders `view` at 2x on the app's background and writes `name`.png.
    private func render(_ name: String, width: CGFloat, height: CGFloat? = nil, @ViewBuilder _ view: () -> some View) throws {
        let renderer = ImageRenderer(content: framed(view(), width: width, height: height))
        renderer.scale = 2
        let image = try #require(renderer.cgImage, "\(name) did not render")
        #expect(image.width >= Int(width) * 2)
        try Self.write(image, name)
    }

    /// Renders through an offscreen window, for views with AppKit parts (a scroll view, text fields)
    /// that ImageRenderer leaves out.
    private func renderInWindow(_ name: String, width: CGFloat, height: CGFloat, @ViewBuilder _ view: () -> some View) throws {
        let host = NSHostingView(rootView: framed(view(), width: width, height: height))
        let frame = NSRect(x: 0, y: 0, width: width, height: height)
        let window = NSWindow(contentRect: frame, styleMask: [.borderless], backing: .buffered, defer: false)
        // Swift owns the window; closing it must not release it a second time.
        window.isReleasedWhenClosed = false
        window.appearance = NSAppearance(named: .darkAqua)
        window.contentView = host
        host.frame = frame
        host.layoutSubtreeIfNeeded()
        // Let SwiftUI finish its first passes before the picture is taken.
        RunLoop.main.run(until: Date().addingTimeInterval(0.5))
        let bitmap = try #require(host.bitmapImageRepForCachingDisplay(in: host.bounds), "\(name) has no bitmap")
        host.cacheDisplay(in: host.bounds, to: bitmap)
        let image = try #require(bitmap.cgImage, "\(name) did not render")
        try Self.write(image, name)
        window.close()
    }

    static func write(_ image: CGImage, _ name: String) throws {
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let url = folder.appending(path: "\(name).png")
        let destination = try #require(CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil))
        CGImageDestinationAddImage(destination, image, nil)
        #expect(CGImageDestinationFinalize(destination), "\(name).png was not written")
    }

    private func capsule(_ state: CapsuleState, now: Double = Sample.start + 42) -> CapsuleView {
        var history = LevelHistory()
        for index in 0..<history.count { history.push(0.25 + 0.6 * abs(sin(Double(index) * 0.9))) }
        return CapsuleView(
            state: state, level: 0.5, history: history, now: now, connected: true,
            stopJob: {}, answer: { _, _, _ in }, perform: { _ in }, open: {}
        )
    }

    @Test func capsuleStates() throws {
        let states: [(String, CapsuleState)] = [
            ("capsule-standby", .standby("Standby. Say something.")),
            ("capsule-listening", .listening),
            ("capsule-speaking", .speaking(caption: Caption.live("Friday has two things: a design review at ten and lunch with Sam at half past twelve."))),
            ("capsule-working", .working(jobId: "job-9", app: "Notes", step: "Type 4 characters", startedAt: Sample.start, elapsedS: 0, stopping: false)),
            ("capsule-paused", .paused("Stopped. Nothing runs.", action: .resume)),
        ]
        for (name, state) in states {
            try render(name, width: 520) { capsule(state) }
        }
    }

    @Test func permissionCard() throws {
        let card = Sample.askingCard()
        try render("capsule-asking", width: 520) { capsule(.asking(card), now: Sample.start + 2) }
    }

    @Test func console() async throws {
        let sample = await Sample()
        try render("console", width: 420) { ConsoleView(model: sample.model, commands: sample.commands, ui: sample.ui) }
    }

    @Test func calmConsoleAndTranscript() async throws {
        let sample = await Sample(controlRunning: false)
        try render("console-calm", width: 420) { ConsoleView(model: sample.model, commands: sample.commands, ui: sample.ui) }
        try renderInWindow("transcript-calm", width: 1100, height: 820) {
            TranscriptLayoutView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui, now: sample.now)
                .padding(-24)
        }
        try render("diagnostics", width: 560) { DiagnosticsView(model: sample.model).padding(-24) }
        // Jarvis speaking: the Interrupt pill is live.
        sample.model.receive(try MessageCoding.decode(#"{"type":"transcript","role":"model","text":"It is on your list now, next to eggs and","final":false,"turn":6}"#))
        sample.model.receive(try MessageCoding.decode(#"{"type":"state","live":"speaking","worker":"idle","halted":false}"#))
        #expect(sample.model.canInterrupt)
        try renderInWindow("transcript-speaking", width: 1100, height: 820) {
            TranscriptLayoutView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui, now: sample.now)
                .padding(-24)
        }
    }

    @Test func meterAndScope() async throws {
        let sample = await Sample()
        let reading = MeterReading(try #require(sample.model.usage))
        try render("meter", width: 420) { MeterView(reading: reading).padding(18).card() }
        let scope = try #require(ScopeReading.reading(job: sample.model.job, cursor: sample.model.cursor))
        try render("scope", width: 420) { ScopeView(reading: scope).padding(18).card() }
    }

    @Test func orbMoods() throws {
        try render("orb", width: 760) {
            HStack(spacing: 28) {
                ForEach(OrbMood.allCases, id: \.self) { mood in
                    VStack(spacing: 10) {
                        OrbView(mood: mood, size: 110)
                        Text(mood.rawValue).sectionLabel()
                    }
                }
            }
            .padding(24)
        }
        try render("orb-hero", width: 320) { OrbView(mood: .listening, size: Metrics.heroOrb).padding(26) }
    }

    @Test func agreement() throws {
        let draft = AgreementDraft()
        draft.reload(BrainSettings(repository: nil, backend: "openai", extraArguments: [], control: .background, echo: .speakers, ask: .session, memory: true, dayCap: 5))
        let page = URL(string: "x-apple.systempreferences:com.apple.preference.security")!
        let senses = [
            Sense(title: "Hear", permission: "Microphone", state: .allowed, settingsURL: page),
            Sense(title: "See", permission: "Screen Recording", state: .off, settingsURL: page),
            Sense(title: "Act", permission: "Accessibility", state: .off, settingsURL: page),
        ]
        let keys = [KeyRow(label: "OpenAI", status: "In your Keychain", ready: true), KeyRow(label: "Anthropic", status: "Not added yet", ready: false)]
        // Native pickers and switches are AppKit views: only a window draws them.
        try renderInWindow("agreement", width: 760, height: 1520) {
            AgreementView(
                draft: draft, senses: senses, keys: keys, reportedDayCap: 10, locked: false,
                status: nil, changed: false, speech: nil, speechAction: { _ in },
                openSense: { _ in }, manageKeys: {}, agree: {}, dryRunFirst: {}, showLeaves: true
            )
            .padding(-24)
        }
    }

    /// The work on this Mac: the brain's report with Ollama, Apple speech waiting for its helper, offline on.
    private static let localSettings = #"""
    {"type":"settings","revision":3,"values":{"language":"en-US","limits":{"offline":true}},
     "catalog":{"local":{
       "server":{"url":"http://127.0.0.1:11434/v1","reachable":true,"kind":"ollama","version":"0.13.5",
                 "models":["qwen3:4b-instruct-2507","qwen3-vl:4b-instruct","qwen3:8b"],"refused":["gpt-oss:120b-cloud"],"reason":null},
       "speech":[{"engine":"apple-speech","ready":true}]}},
     "running":[{"role":"voice","state":"ready","provider":"local","model":"apple-speech"},
                {"role":"worker","state":"unavailable","provider":"local","model":"qwen3:8b","reason":"the model qwen3:8b is not on the local server at 127.0.0.1:11434: run ollama pull qwen3:8b, or load it in LM Studio"}],
     "egress":{"offline":true,"nothing_leaves":true,
       "lines":["Jarvis connects only to programs on this Mac: 127.0.0.1:11434 (Ollama); and it runs the speech helper /Applications/Jarvis.app/Contents/Helpers/jarvis-speech.",
                "Jarvis cannot see whether those programs send anything on.",
                "Jarvis refuses the Ollama cloud models it can see, but does not check Ollama's own cloud setting: set OLLAMA_NO_CLOUD=1."]}}
    """#

    @Test func onThisMac() async throws {
        let sample = await Sample(controlRunning: false)
        sample.model.receive(try MessageCoding.decode(Self.localSettings))
        try render("console-local", width: 420) { ConsoleView(model: sample.model, commands: sample.commands, ui: sample.ui) }

        let draft = AgreementDraft()
        draft.reload(BrainSettings(repository: nil, backend: "local", extraArguments: [], control: .dryRun, echo: .speakers, offline: true))
        let page = URL(string: "x-apple.systempreferences:com.apple.preference.security")!
        let senses = [
            Sense(title: "Hear", permission: "Microphone", state: .allowed, settingsURL: page),
            Sense(title: "See", permission: "Screen Recording", state: .allowed, settingsURL: page),
            Sense(title: "Act", permission: "Accessibility", state: .off, settingsURL: page),
        ]
        let keys = [KeyRow(label: "OpenAI", status: "Not added yet", ready: false), KeyRow(label: "Anthropic", status: "Not added yet", ready: false)]
        for (name, model, status) in [
            ("agreement-this-mac", SpeechSetup.Model.notInstalled, sample.model.brainStatus),
            ("agreement-this-mac-ready", SpeechSetup.Model.installed, sample.model.brainStatus),
        ] {
            try renderInWindow(name, width: 760, height: 1520) {
                AgreementView(
                    draft: draft, senses: senses, keys: keys, reportedDayCap: nil, locked: false,
                    status: status, changed: false,
                    speech: SpeechSetup(language: "English (United States)", model: model, permission: .notNeeded), speechAction: { _ in },
                    openSense: { _ in }, manageKeys: {}, agree: {}, dryRunFirst: {}
                )
                .padding(-24)
            }
        }
    }

    @Test func transcriptWindow() async throws {
        let sample = await Sample()
        try renderInWindow("transcript", width: 1100, height: 820) {
            TranscriptLayoutView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui, now: sample.now)
                .padding(-24)
        }
        try renderInWindow("transcript-wide", width: 1600, height: 820) {
            TranscriptLayoutView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui, now: sample.now)
                .padding(-24)
        }
    }

    /// The smallest window, stopped: STOP is grey, Resume leads, nothing clips.
    @Test func transcriptNarrowStopped() async throws {
        let sample = await Sample(controlRunning: false)
        sample.model.halt(reason: "test")
        #expect(sample.model.showsResume)
        try renderInWindow("transcript-narrow-stopped", width: 760, height: 600) {
            TranscriptLayoutView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui, now: sample.now)
                .padding(-24)
        }
    }
}

@Suite struct OrbShaderTests {
    /// The shader is compiled from source at run time, so a mistake in it shows only here.
    @Test(.enabled(if: MTLCreateSystemDefaultDevice() != nil, "this machine has no Metal device"))
    func shaderCompiles() throws {
        let device = try #require(MTLCreateSystemDefaultDevice())
        let pipeline = try OrbGPU.pipeline(device: device)
        #expect(pipeline.device === device)
    }

    /// The live orb as the shader draws it, one picture per mood at a fixed time, so its look can be
    /// checked without the app.
    @MainActor
    @Test(.enabled(if: MTLCreateSystemDefaultDevice() != nil, "this machine has no Metal device"))
    func liveOrbPictures() throws {
        let device = try #require(MTLCreateSystemDefaultDevice())
        let pipeline = try OrbGPU.pipeline(device: device)
        let queue = try #require(device.makeCommandQueue())
        let side = 440
        for mood in OrbMood.allCases {
            let descriptor = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .bgra8Unorm, width: side, height: side, mipmapped: false)
            descriptor.usage = [.renderTarget, .shaderRead]
            descriptor.storageMode = .shared
            let texture = try #require(device.makeTexture(descriptor: descriptor))
            let pass = MTLRenderPassDescriptor()
            pass.colorAttachments[0].texture = texture
            pass.colorAttachments[0].loadAction = .clear
            pass.colorAttachments[0].clearColor = MTLClearColor(red: 0.039, green: 0.039, blue: 0.043, alpha: 1)
            pass.colorAttachments[0].storeAction = .store
            let commands = try #require(queue.makeCommandBuffer())
            let encoder = try #require(commands.makeRenderCommandEncoder(descriptor: pass))
            var uniforms = OrbShader.style(mood)
            uniforms.time = 7.5
            uniforms.level = mood == .listening || mood == .speaking ? 0.7 : 0
            uniforms.size = SIMD2(Float(side), Float(side))
            encoder.setRenderPipelineState(pipeline)
            encoder.setFragmentBytes(&uniforms, length: MemoryLayout<OrbShader.Uniforms>.stride, index: 0)
            encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
            encoder.endEncoding()
            commands.commit()
            commands.waitUntilCompleted()
            var bytes = [UInt8](repeating: 0, count: side * side * 4)
            texture.getBytes(&bytes, bytesPerRow: side * 4, from: MTLRegionMake2D(0, 0, side, side), mipmapLevel: 0)
            #expect(bytes.contains { $0 > 0 }, "the \(mood) orb drew nothing")
            let info = CGBitmapInfo(rawValue: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)
            let provider = try #require(CGDataProvider(data: Data(bytes) as CFData))
            let image = try #require(CGImage(
                width: side, height: side, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: side * 4,
                space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: info, provider: provider,
                decode: nil, shouldInterpolate: false, intent: .defaultIntent
            ))
            try SnapshotTests.write(image, "orb-live-\(mood.rawValue)")
        }
    }

    @Test func uniformsMatchTheShaderLayout() {
        // OrbUniforms: eight floats, then a float2 aligned to 8 bytes.
        #expect(MemoryLayout<OrbShader.Uniforms>.stride == 40)
        #expect(MemoryLayout<OrbShader.Uniforms>.offset(of: \.size) == 32)
    }

    @Test func moodsDifferAndChangesFlow() {
        let styles = OrbMood.allCases.map(OrbShader.style)
        #expect(Set(styles.map { "\($0.speed) \($0.exposure) \($0.glow) \($0.wave) \($0.ripple) \($0.core)" }).count == OrbMood.allCases.count)
        let standby = OrbShader.style(.standby), working = OrbShader.style(.working)
        let step = OrbShader.approach(standby, working, rate: 0.5)
        #expect(step.speed == (standby.speed + working.speed) / 2)
        #expect(OrbShader.style(.speaking).ripple > 0 && OrbShader.style(.standby).ripple == 0)
        #expect(OrbShader.style(.working).wave > 0 && OrbShader.style(.asking).core > OrbShader.style(.listening).core)
        #expect(OrbShader.style(.standby).exposure < OrbShader.style(.listening).exposure, "standby is darker")
    }
}

@MainActor
@Suite struct AgreementTests {
    private func defaults() -> UserDefaults {
        let name = "dev.jarvis.app.agreement-tests"
        UserDefaults().removePersistentDomain(forName: name)
        return UserDefaults(suiteName: name)!
    }

    @Test func agreeingWritesTheChoicesAndSaysWhenTheBrainMustRestart() {
        let current = BrainSettings(repository: nil, backend: "openai", extraArguments: [])
        let draft = AgreementDraft()
        draft.reload(current)
        let store = defaults()
        #expect(!draft.save(to: store, current: current), "nothing changed, no restart")
        #expect(store.bool(forKey: BrainSettings.agreedKey))
        draft.control = .dryRun
        draft.dayCap = 5
        draft.memory = false
        #expect(draft.save(to: store, current: current))
        let saved = BrainSettings.load(defaults: store.dictionaryRepresentation(), infoPlist: [:])
        #expect(saved.control == .dryRun && saved.dayCap == 5 && !saved.memory && saved.backend == "openai")
        draft.backend = .local
        draft.offline = true
        #expect(draft.save(to: store, current: saved))
        let local = BrainSettings.load(defaults: store.dictionaryRepresentation(), infoPlist: [:])
        #expect(local.backend == "local" && local.offline)
        draft.dayCap = nil
        _ = draft.save(to: store, current: saved)
        #expect(store.object(forKey: BrainSettings.dayCapKey) == nil, "the cap goes back to the brain's settings")
    }

    @Test func theLetterSaysWhereThingsGo() {
        #expect(AgreementView.leaves(.openai).hasPrefix("your voice and the shared window go to OpenAI."))
        #expect(AgreementView.leaves(.fake).hasPrefix("the test voice runs on this Mac"))
        #expect(AgreementView.leaves(.local).hasPrefix("your voice stays on this Mac."))
        #expect(Set(VoiceBackend.allCases.map(AgreementView.backendTitle)).count == VoiceBackend.allCases.count)
        #expect(Set(AskChoice.allCases.map(AgreementView.askTitle)).count == AskChoice.allCases.count)
    }
}
