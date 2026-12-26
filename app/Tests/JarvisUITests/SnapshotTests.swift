import AppKit
import AVFoundation
import Foundation
import ImageIO
import JarvisCore
import Metal
import SwiftUI
import Testing
import UniformTypeIdentifiers
import WebKit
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
    func openShare(_ target: ShareTarget) async throws -> ShareInfo? {
        target == .window ? ShareInfo(label: "Notes", width: 1512, height: 982) : ShareInfo(label: "Whole screen", width: 3024, height: 1964, kind: .screen)
    }
    func shareDisplays() -> [ShareDisplay] { [ShareDisplay(id: 1, name: "Built-in Retina Display")] }
    func closeShare() {}
    func openCamera() async throws -> String { "Camera" }
    func closeCamera() {}
    func cursorChanged(_ cursor: JarvisCursor?) {}
}

@MainActor
private final class QuietCommands: AppCommands {
    func newChat(temporary: Bool) {}
    func changePermissionMode(_ mode: PermissionMode) {}
    func restartBrain() {}
    func reconnect() {}
    func showSettings() {}
    func showKey(_ provider: String) {}
    func showDiagnostics() {}
    func showMainWindow() {}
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

    /// With `session` false, the app just after launch: the brain connected, no session, no usage, no job.
    init(session: Bool = true, controlRunning: Bool = true) async {
        let clock = Clock()
        model = SessionModel(effects: effects, now: { clock.value })
        func receive(_ json: String) { model.receive(try! MessageCoding.decode(json)) }
        let welcome = """
        {"type":"welcome","v":1,"session_id":"s-1","resumed":false,"provider":"openai","model":"gpt-realtime","voice":"marin",
         "audio":{"in_rate":24000,"out_rate":24000},"caps":{"video":"images","max_fps":1,"history":true,"on_demand":true},
         "sync":{"confirms":[],"questions":[],"jobs":[],"halted":false,"pace":{"screen_fps":1,"camera_fps":0,"heartbeat_s":30}}}
        """
        guard case .welcome(let w) = try! MessageCoding.decode(welcome) else { fatalError("bad welcome") }
        model.linkChanged(.open, welcome: w)
        guard session else { return }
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
        receive(#"{"type":"usage","usd_session":0.42,"usd_hour":0.9,"usd_today":3.2,"cap_hour_usd":2,"cap_day_usd":5,"estimated":false,"usd_today_by_role":{"voice":2.16,"worker":0.64,"control":0.28,"vision":0.12}}"#)
        if controlRunning {
            receive(#"{"type":"approvals","approvals":[{"access":"control","until":"brain_stop","text":"work in Notes","app":"Notes"}]}"#)
            receive(#"{"type":"task","job_id":"job-9","phase":"started","text":"Add milk to Shopping","cost_usd":0,"access":"control","app":"Notes","approval":"session"}"#)
            for note in ["Find the app Notes", "Open the list Shopping", "Click at 512, 300", "Type 4 characters"] {
                receive(#"{"type":"task","job_id":"job-9","phase":"note","text":"\#(note)","cost_usd":0.01}"#)
            }
            // Two actions, each after a screenshot of the Notes window: a click on the list, then typing.
            let window = #""window":{"id":4711,"app":"Notes","bundle_id":"com.apple.Notes","x":300.0,"y":80.0,"w":900.0,"h":640.0}"#
            for (step, (x, y, label)) in [(372.0, 180.0, "click at 72, 100"), (640.0, 272.0, "type 4 characters")].enumerated() {
                receive(#"{"type":"job.frame","job_id":"job-9","step":\#(step + 1),"media_type":"image/jpeg","data":"\#(Sample.frame(typing: step == 1))","area":{"x":300.0,"y":80.0,"w":900.0,"h":640.0}}"#)
                receive(#"{"type":"cursor","job_id":"job-9","phase":"begin","mode":"background","x":\#(x),"y":\#(y),"label":"\#(label)",\#(window)}"#)
                if step == 0 {
                    receive(#"{"type":"cursor","job_id":"job-9","phase":"end","mode":"background","x":\#(x),"y":\#(y),"label":"\#(label)","outcome":"done",\#(window)}"#)
                }
            }
            receive(#"{"type":"state","live":"listening","worker":"running","halted":false}"#)
        }
    }

    /// A stand-in for a job frame: a drawn Notes window of 900 x 640 points, as base64 JPEG. No real screen.
    static func frame(typing: Bool) -> String {
        let window = HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 14) {
                HStack(spacing: 8) { ForEach([Color.red, .yellow, .green], id: \.self) { Circle().fill($0).frame(width: 12, height: 12) } }
                ForEach(["Quick Notes", "Shopping", "Work", "Recipes"], id: \.self) { name in
                    Text(name).font(.system(size: 15)).foregroundStyle(.white.opacity(0.85)).padding(.vertical, 6).padding(.horizontal, 10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(name == "Shopping" ? Color(hex: 0x8A6D1E) : .clear, in: RoundedRectangle(cornerRadius: 6))
                }
                Spacer()
            }
            .padding(16).frame(width: 240).background(Color(hex: 0x2A2A2C))
            VStack(alignment: .leading, spacing: 12) {
                Text("Shopping").font(.system(size: 28, weight: .bold)).foregroundStyle(.white)
                ForEach(["Eggs", "Bread", "Coffee beans", typing ? "Milk" : ""], id: \.self) { item in
                    HStack(spacing: 10) {
                        Circle().stroke(.white.opacity(0.4), lineWidth: 1.5).frame(width: 16, height: 16)
                        Text(item).font(.system(size: 17)).foregroundStyle(.white)
                    }
                }
                Spacer()
            }
            .padding(.top, 60).padding(.leading, 40).frame(maxWidth: .infinity, alignment: .leading).background(Color(hex: 0x1E1E1F))
        }
        .frame(width: 900, height: 640)
        let renderer = ImageRenderer(content: window)
        renderer.scale = 1
        let data = NSMutableData()
        let destination = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil)!
        CGImageDestinationAddImage(destination, renderer.cgImage!, [kCGImageDestinationLossyCompressionQuality: 0.8] as CFDictionary)
        CGImageDestinationFinalize(destination)
        return (data as Data).base64EncodedString()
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
    @discardableResult
    private func render(_ name: String, width: CGFloat, height: CGFloat? = nil, @ViewBuilder _ view: () -> some View) throws -> CGImage {
        let renderer = ImageRenderer(content: framed(view(), width: width, height: height))
        renderer.scale = 2
        let image = try #require(renderer.cgImage, "\(name) did not render")
        #expect(image.width >= Int(width) * 2)
        try Self.write(image, name)
        return image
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
        try render("console", width: 420) { ConsoleView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui) }
    }

    @Test func shareChipStates() async throws {
        let sample = await Sample(controlRunning: false)
        let model = sample.model
        #expect(model.shareTitle == "Notes window")
        try renderInWindow("share-chip-window", width: 220, height: 56) { ShareChip(model: model) }
        model.stopSharing()
        #expect(model.share == .off)
        #expect(model.shareChoices.map(\.title) == ["Whole screen", "One window…"])
        try renderInWindow("share-chip-off", width: 220, height: 56) { ShareChip(model: model) }
        await model.startSharing(.display(id: 1))
        #expect(model.shareTitle == "Whole screen")
        try renderInWindow("share-chip-screen", width: 220, height: 56) { ShareChip(model: model) }
        model.sharePaused("1Password")
        #expect(model.shareTitle == "Whole screen · paused")
        try renderInWindow("share-chip-screen-paused", width: 220, height: 56) { ShareChip(model: model) }
    }

    @Test func calmConsoleAndBoard() async throws {
        let sample = await Sample(controlRunning: false)
        try render("console-calm", width: 420) { ConsoleView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui) }
        try board("board-calm", sample)
        try render("diagnostics", width: 560) { DiagnosticsView(model: sample.model).padding(-24) }
        // Jarvis speaking: the Interrupt pill is live.
        sample.model.receive(try MessageCoding.decode(#"{"type":"transcript","role":"model","text":"It is on your list now, next to eggs and","final":false,"turn":6}"#))
        sample.model.receive(try MessageCoding.decode(#"{"type":"state","live":"speaking","worker":"idle","halted":false}"#))
        #expect(sample.model.canInterrupt)
        try board("board-speaking", sample)
    }

    @Test func meterAndScope() async throws {
        let sample = await Sample()
        let meter = MeterReading(try #require(sample.model.usage))
        try render("meter", width: 388) { MeterView(reading: meter) }
        try render("scope-idle", width: 388) { ScopeCard(reading: .idle) }
        let working = try #require(ScopeReading.reading(sample.model))
        #expect(working.phase == .working && working.steps.count == 2 && working.frames.count == 2)
        #expect(working.title == "Working in Notes" && working.line == "Type 4 characters")
        try render("scope", width: 388) { ScopeCard(reading: working) }
        try render("scope-compact", width: 388) { ScopeCard(reading: working, compact: true) }
        // The camera on: the right column's scope is the compact one, above the camera's 340 x 191.
        try render("scope-camera-column", width: 388) {
            VStack(spacing: Metrics.boardGap) {
                MeterView(reading: meter)
                ScopeCard(reading: working, compact: true)
                RoundedRectangle(cornerRadius: Radius.insetCard).fill(Palette.raised)
                    .frame(width: Metrics.boardCardColumn, height: Metrics.boardCardColumn * 9 / 16)
            }
        }
        sample.model.receive(try MessageCoding.decode(#"{"type":"cursor","job_id":"job-9","phase":"end","mode":"background","x":640.0,"y":272.0,"label":"type 4 characters","outcome":"done"}"#))
        sample.model.receive(try MessageCoding.decode(#"{"type":"task","job_id":"job-9","phase":"done","text":"Milk is on the list.","cost_usd":0.03}"#))
        let done = try #require(ScopeReading.reading(sample.model))
        #expect(done.phase == .done && done.steps.allSatisfy { $0.outcome == "done" })
        try render("scope-done", width: 388) { ScopeCard(reading: done) }
        try render("scope-step", width: StepPicture.size.width) { StepPicture(reading: done, number: 2) }
        // A crop near the frame's corner keeps the action at the lens's centre.
        let corner = try #require(ScopeLens.crop(done.frames[0], step: ScopeStep(x: 300, y: 80, label: "click")))
        #expect(abs(corner.rect.minX - 0.5) < 0.01 && abs(corner.rect.minY - 0.5) < 0.01)
    }

    /// The conversation settles once it is laid out. It once laid itself out without end, a full CPU core.
    @Test func theBoardWithAConversationComesToRest() async throws {
        let sample = await Sample()
        let view = BoardView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui, now: sample.now, start: {})
        let window = NSWindow(contentRect: CGRect(origin: .zero, size: BoardView.defaultSize), styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        let host = NSHostingView(rootView: view)
        window.contentView = host
        window.layoutIfNeeded()
        func texts(_ view: NSView) -> [TranscriptTextView] { (view as? TranscriptTextView).map { [$0] } ?? view.subviews.flatMap(texts) }
        let text = try #require(texts(host).first)
        try await Task.sleep(for: .seconds(1))
        let before = text.layoutCount
        try await Task.sleep(for: .seconds(1))
        #expect(before > 0 && text.layoutCount - before < 5, "\(before), then \(text.layoutCount)")
        window.close()
    }

    @Test func searchScrollsToDistantMatches() async throws {
        let sample = await Sample(controlRunning: false)
        for n in 10...50 {
            sample.model.receive(try MessageCoding.decode(#"{"type":"transcript","role":"user","text":"Message number \#(n)","final":true,"turn":\#(n)}"#))
        }
        let finder = sample.ui.finder
        finder.open = true
        let window = NSWindow(contentRect: CGRect(origin: .zero, size: BoardView.defaultSize), styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        defer { window.close() }
        window.contentView = NSHostingView(rootView: BoardView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui, now: sample.now, start: {}).environment(\.jarvisAnimates, false))
        window.layoutIfNeeded()
        try await Task.sleep(for: .milliseconds(150))
        let view = try #require(finder.view)
        let layout = try #require(view.layoutManager)
        let container = try #require(view.textContainer)
        #expect(view.visibleRect.height < view.bounds.height)
        for term in ["number 50", "calendar"] {
            finder.query = term
            let match = try #require(finder.matches.first)
            try await Task.sleep(for: .milliseconds(250))
            let glyphs = layout.glyphRange(forCharacterRange: match, actualCharacterRange: nil)
            let bounds = layout.boundingRect(forGlyphRange: glyphs, in: container)
            #expect(view.visibleRect.intersects(bounds), "result \(bounds) outside \(view.visibleRect)")
        }
    }

    @Test func chatHistory() async throws {
        let sample = await Sample(session: false)
        sample.ui.historyOpen = true
        sample.model.listChats()
        let token = try #require(sample.model.history.pending?.request)
        sample.model.receive(try MessageCoding.decode(#"{"type":"history.result","action":"list","request":"\#(token)","items":[{"id":"c1","title":"Review the launch checklist","updated":1780000000,"pictures":true,"count":7},{"id":"c2","title":"Plan my Friday in Paris","updated":1779900000,"pictures":false,"count":12}],"more":false}"#))
        try board("board-history", sample)
        try board("board-history-narrow", sample, size: CGSize(width: BoardView.minimumWidth, height: BoardView.minimumHeight))
    }

    /// The main window: just after launch, and while a job works in an app, at its default, smallest and
    /// a wide size. Nothing clips; the conversation takes the room.
    @Test func board() async throws {
        let off = await Sample(session: false)
        #expect(off.model.usage == nil && off.model.job == nil && !off.model.liveRequested)
        #expect(off.ui.permissionMode == .auto && off.model.canChangePermissionMode)
        try board("board-off", off)
        off.ui.typed = "Help me plan my day."
        try board("board-draft", off, size: CGSize(width: BoardView.minimumWidth, height: BoardView.minimumHeight))
        off.model.showNotice(String(repeating: "The provider is unavailable. Check your settings and try again. ", count: 10))
        try board("board-notice", off, size: CGSize(width: BoardView.minimumWidth, height: BoardView.minimumHeight))
        let search = await Sample(controlRunning: false)
        search.ui.finder.open = true
        search.ui.finder.query = "Friday"
        try board("board-search", search)
        let working = await Sample()
        #expect(working.model.controlRunning && working.model.usage?.usdTodayByRole?.count == 4)
        #expect(!working.model.canChangePermissionMode)
        try board("board-working", working)
        try board("board-narrow", working, size: CGSize(width: BoardView.minimumWidth, height: BoardView.minimumHeight))
        try board("board-wide", working, size: CGSize(width: 1600, height: 960))
    }

    /// Both sides of the conversation can have pictures. Clearing the chat also clears the draft.
    @Test func picturesInChat() async throws {
        let sample = await Sample(session: false)
        await sample.model.start()
        sample.model.receive(try MessageCoding.decode(#"{"type":"state","live":"listening","worker":"idle","halted":false}"#))
        let encoded = Sample.frame(typing: true)
        let data = try #require(Data(base64Encoded: encoded))
        let jpeg = try #require(ChatPictures.prepare(data))
        #expect(jpeg.count <= SessionModel.chatImageLimit)
        #expect(ChatPictures.prepare(Data("bad data".utf8)) == nil)
        sample.ui.picture = jpeg
        try board("board-picture-draft", sample, size: CGSize(width: BoardView.minimumWidth, height: BoardView.minimumHeight))
        sample.ui.picture = nil
        sample.model.receive(try MessageCoding.decode(#"{"type":"transcript","role":"user","text":"Can you send the screenshot here?","turn":1,"final":true}"#))
        sample.model.receive(try MessageCoding.decode(#"{"type":"transcript","role":"model","text":"Screenshot 2026-12-22 at 13.24.59.png","turn":2,"image":"\#(encoded)","final":true}"#))
        try board("board-pictures", sample)
        let view = TranscriptTextView.make()
        view.show(sample.model.transcript)
        let range = (view.string as NSString).range(of: "View image")
        try #require(range.location != NSNotFound)
        view.preview = { sample.ui.preview = $0 }
        #expect(view.textView(view, clickedOnLink: "jarvis:picture", at: range.location))
        #expect(sample.ui.preview?.data == data)
        #expect(sample.ui.preview?.original?.lastPathComponent == sample.model.transcript.last?.text)
        #expect(ChatPreview(data: jpeg, screenshot: "../file.png").original == nil)
        #expect(!view.copied(NSRange(location: 0, length: view.string.utf16.count)).contains("\u{fffc}"))
        sample.ui.typed = "unsent"
        sample.ui.picture = jpeg
        sample.ui.loadingPicture = UUID()
        sample.ui.finder.open = true
        sample.ui.finder.query = "screenshot"
        sample.ui.clearChat()
        #expect(sample.ui.typed.isEmpty && sample.ui.picture == nil && sample.ui.preview == nil && !sample.ui.finder.open)
        #expect(sample.ui.loadingPicture == nil && sample.ui.finder.query.isEmpty)
        await sample.model.stop()
        sample.model.clearChat()
        try #require(sample.model.freshChat)
    }

    /// The smallest window, stopped: STOP is grey, Resume leads, nothing clips.
    @Test func boardNarrowStopped() async throws {
        let sample = await Sample(controlRunning: false)
        sample.model.halt(reason: "test")
        #expect(sample.model.showsResume && sample.model.canChangePermissionMode)
        let size = CGSize(width: BoardView.minimumWidth, height: BoardView.minimumHeight)
        try board("board-narrow-stopped", sample, size: size)
        sample.ui.permissionMode = .safe
        try board("board-narrow-stopped-safe", sample, size: size)
    }

    private func board(_ name: String, _ sample: Sample, size: CGSize = BoardView.defaultSize) throws {
        try renderInWindow(name, width: size.width, height: size.height) {
            BoardView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui, now: sample.now, start: {}).padding(-24)
        }
    }

    /// The design board's render beside the console, both at 2x, so they can be compared in one picture.
    @Test func compareWithTheBoard() async throws {
        let sample = await Sample()
        let board = try await Self.boardRender()
        let console = try render("console-for-compare", width: Metrics.consoleWidth + 48) {
            ConsoleView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui)
        }
        try Self.write(try Self.sideBySide(board, console), "compare-console")
        try FileManager.default.removeItem(at: Self.folder.appending(path: "console-for-compare.png"))
    }

    /// Two pictures side by side, tops aligned, on the board's page colour.
    private static func sideBySide(_ left: CGImage, _ right: CGImage) throws -> CGImage {
        let gap = 48
        let width = left.width + gap + right.width
        let height = max(left.height, right.height)
        let context = try #require(CGContext(
            data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
            space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ))
        context.setFillColor(CGColor(srgbRed: 0.039, green: 0.039, blue: 0.043, alpha: 1))
        context.fill(CGRect(x: 0, y: 0, width: width, height: height))
        context.draw(left, in: CGRect(x: 0, y: height - left.height, width: left.width, height: left.height))
        context.draw(right, in: CGRect(x: left.width + gap, y: height - right.height, width: right.width, height: right.height))
        return try #require(context.makeImage())
    }

    /// The board (1280 x 820 CSS pixels) as WebKit draws it, at 2x.
    private static func boardRender() async throws -> CGImage {
        let page = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appending(path: "Fixtures/design-board-orb.html")
        let frame = NSRect(x: 0, y: 0, width: 1280, height: 820)
        let web = WKWebView(frame: frame)
        let window = NSWindow(contentRect: frame, styleMask: [.borderless], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = web
        let loaded = PageLoad()
        web.navigationDelegate = loaded
        web.loadFileURL(page, allowingReadAccessTo: page.deletingLastPathComponent())
        try await loaded.wait()
        let configuration = WKSnapshotConfiguration()
        configuration.rect = frame
        configuration.snapshotWidth = 2560
        let image = try await web.takeSnapshot(configuration: configuration)
        window.close()
        var rect = NSRect(origin: .zero, size: image.size)
        return try #require(image.cgImage(forProposedRect: &rect, context: nil, hints: nil), "the board did not render")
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
        let keys = [KeyRow(provider: "openai", label: "OpenAI", status: "In your Keychain", ready: true), KeyRow(provider: "anthropic", label: "Anthropic", status: "Not added yet", ready: false)]
        // Native pickers and switches are AppKit views: only a window draws them.
        let status = BrainStatus(try Self.onlineSettings())
        let models = ModelsSection(status: status, downloads: [:], confirm: nil, note: nil, enabled: true) { _ in }
        for (index, pane) in (SettingsPane.allCases + [.apps]).enumerated() {
            draft.permissionMode = index == SettingsPane.allCases.count ? .auto : .safe
            let name = draft.permissionMode == .auto ? "settings-apps-auto" : "settings-\(pane.rawValue)"
            try renderInWindow(name, width: 860, height: 680) {
                AgreementView(
                    draft: draft, senses: senses, keys: keys, reportedDayCap: 10, locked: false,
                    status: status, changed: false, speech: nil, speechAction: { _ in },
                    openSense: { _ in }, manageKeys: {}, addKey: { _ in }, agree: {}, dryRunFirst: {}, showLeaves: true, pane: pane, localModels: models
                )
                .padding(-24)
            }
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
        try render("console-local", width: 420) { ConsoleView(model: sample.model, levels: sample.levels, commands: sample.commands, ui: sample.ui) }

        let draft = AgreementDraft()
        draft.reload(BrainSettings(repository: nil, backend: "local", extraArguments: [], control: .dryRun, echo: .speakers, offline: true))
        let page = URL(string: "x-apple.systempreferences:com.apple.preference.security")!
        let senses = [
            Sense(title: "Hear", permission: "Microphone", state: .allowed, settingsURL: page),
            Sense(title: "See", permission: "Screen Recording", state: .allowed, settingsURL: page),
            Sense(title: "Act", permission: "Accessibility", state: .off, settingsURL: page),
        ]
        let keys = [KeyRow(provider: "openai", label: "OpenAI", status: "Not added yet", ready: false), KeyRow(provider: "anthropic", label: "Anthropic", status: "Not added yet", ready: false)]
        for (name, model, status) in [
            ("agreement-this-mac", SpeechSetup.Model.notInstalled, sample.model.brainStatus),
            ("agreement-this-mac-ready", SpeechSetup.Model.installed, sample.model.brainStatus),
        ] {
            try renderInWindow(name, width: 860, height: 680) {
                AgreementView(
                    draft: draft, senses: senses, keys: keys, reportedDayCap: nil, locked: false,
                    status: status, changed: false,
                    speech: SpeechSetup(language: "English (United States)", model: model, permission: .notNeeded), speechAction: { _ in },
                    openSense: { _ in }, manageKeys: {}, addKey: { _ in }, agree: {}, dryRunFirst: {}, pane: name.hasSuffix("ready") ? .privacy : .voice
                )
                .padding(-24)
            }
        }
    }
}

extension SnapshotTests {
    /// The four lists of models of this Mac, with one download under way, one failed and a confirmation.
    @Test func localModels() throws {
        let raw = try JSONDecoder().decode(JSONValue.self, from: Data(Self.localModelsJSON.utf8))
        let status = BrainStatus(raw)
        #expect(status.models.count == 15)
        let downloads = [
            "qwen3-tts:Ryan": ModelProgress(id: "qwen3-tts:Ryan", state: "downloading", bytes: 640_000_000, totalBytes: 1_973_000_000),
            "kokoro:af_heart": ModelProgress(id: "kokoro:af_heart", state: "failed", message: "The download failed: no network"),
        ]
        let confirm = SettingsConfirm(values: .object([:]), confirmId: "c-1", lines: ["Offline mode turns on: Jarvis refuses connections to other computers."])
        try render("local-models", width: 720) {
            VStack(spacing: 16) {
                let section = ModelsSection(status: status, downloads: downloads, confirm: confirm, note: nil, enabled: true, open: [.speech, .agent]) { _ in }
                ModelsNotice(section: section)
                section
            }
            .padding(24)
        }
    }

    /// The online side: the decision row on Jev without an OpenRouter key, and the lists of two rows.
    @Test func cloudModels() throws {
        let raw = try Self.onlineSettings().setting(["values", "roles", "decision"], .object(["provider": .string("openrouter"), "model": .string("typesafe/jev-1.14")]))
        let status = BrainStatus(raw)
        #expect(status.keyNotice == "No OpenRouter key. Needed for: decisions.")
        #expect(status.cloudModels(.decision).map(\.provider) == ["openai", "gemini", "openrouter"])
        try renderInWindow("cloud-models", width: 720, height: 1100) {
            VStack(spacing: 16) {
                ModelsSection(status: status, downloads: [:], confirm: nil, note: nil, enabled: true, open: [.voice, .decision]) { _ in }
                KeyLine(text: status.keyNotice ?? "") {}
            }
        }
    }

    /// The agent on one OpenRouter model that no list of ours has, and the search field.
    @Test func openRouterModels() throws {
        let sonnet = JSONValue.object(["provider": .string("openrouter"), "model": .string("moonshotai/kimi-k3")])
        var raw = try Self.onlineSettings()
        for role in ["worker", "control", "vision"] { raw = raw.setting(["values", "roles", role], sonnet) }
        let list = OpenRouterList(models: try OpenRouterModel.read(Data(Self.openRouterJSON.utf8)))
        try renderInWindow("openrouter-models", width: 720, height: 1300) {
            ModelsSection(status: BrainStatus(raw), downloads: [:], confirm: nil, note: nil, enabled: true, openRouter: list, open: [.agent]) { _ in }
        }
    }

    /// Ten models of https://openrouter.ai/api/v1/models on 2026-12-22, only what the app reads.
    static let openRouterJSON = #"""
{"data":[{"id": "openai/gpt-6.2-cyber", "name": "OpenAI: GPT-6.2 Cyber", "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]}, "supported_parameters": [], "pricing": {"prompt": "0.00004", "completion": "0.0002"}},
{"id": "anthropic/claude-opus-5.6", "name": "Anthropic: Claude Opus 5.6", "architecture": {"input_modalities": ["text", "image", "file"], "output_modalities": ["text"]}, "supported_parameters": ["tools"], "pricing": {"prompt": "0.000004", "completion": "0.00002"}},
{"id": "anthropic/claude-sonnet-5.6", "name": "Anthropic: Claude Sonnet 5.6", "architecture": {"input_modalities": ["text", "image", "file"], "output_modalities": ["text"]}, "supported_parameters": ["tools"], "pricing": {"prompt": "0.000002", "completion": "0.00001"}},
{"id": "~google/gemini-carbon-latest", "name": "Google: Gemini Carbon Latest", "architecture": {"input_modalities": ["audio", "file", "image", "text", "video"], "output_modalities": ["text"]}, "supported_parameters": ["tools"], "pricing": {"prompt": "0.000004", "completion": "0.00002"}},
{"id": "openai/gpt-6.2-sol", "name": "OpenAI: GPT-6.2 Sol", "architecture": {"input_modalities": ["file", "image", "text"], "output_modalities": ["text"]}, "supported_parameters": ["tools"], "pricing": {"prompt": "0.000002", "completion": "0.00001"}},
{"id": "openai/gpt-6.2-sol:batch", "name": "OpenAI: GPT-6.2 Sol (batch)", "architecture": {"input_modalities": ["file", "image", "text"], "output_modalities": ["text"]}, "supported_parameters": ["tools"], "pricing": {"prompt": "0.000001", "completion": "0.000005"}},
{"id": "anthropic/claude-sonnet-5.5", "name": "Anthropic: Claude Sonnet 5.5", "architecture": {"input_modalities": ["text", "image", "file"], "output_modalities": ["text"]}, "supported_parameters": ["tools"], "pricing": {"prompt": "0.000002", "completion": "0.00001"}},
{"id": "moonshotai/kimi-k3", "name": "MoonshotAI: Kimi K3", "architecture": {"input_modalities": ["text", "image", "video"], "output_modalities": ["text"]}, "supported_parameters": ["tools"], "pricing": {"prompt": "0.000000192", "completion": "0.0000159"}},
{"id": "typesafe/jev-1.16", "name": "TypeSafe: Jev 1.16", "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["decisions"]}, "supported_parameters": [], "pricing": {"prompt": "0.000000021", "completion": "0"}},
{"id": "google/gemini-decision-2", "name": "Google: Gemini Decision 2", "architecture": {"input_modalities": ["text", "image", "audio", "video", "file"], "output_modalities": ["decisions"]}, "supported_parameters": [], "pricing": {"prompt": "0.0000001", "completion": "0"}}]}
"""#

    /// The same models with every role on OpenAI, as after "All OpenAI".
    static func onlineSettings() throws -> JSONValue {
        let roles = #"{"voice":{"provider":"openai","model":"gpt-realtime-2.1","voice":"marin"},"vision":{"provider":"openai","model":"gpt-6.1-terra"},"worker":{"provider":"openai","model":"gpt-6.2-sol"},"control":{"provider":"openai","model":"gpt-6.1-terra"},"summary":{"provider":"openai","model":"gpt-6-luna"},"decision":{"provider":"openai","model":"gpt-6-luna"}}"#
        func json(_ text: String) throws -> JSONValue { try JSONDecoder().decode(JSONValue.self, from: Data(text.utf8)) }
        return try json(localModelsJSON).setting(["values", "roles"], json(roles)).setting(["running"], json("[]"))
            .setting(["catalog", "providers"], json(cloudCatalogJSON)["providers"]!)
            .setting(["catalog", "choices"], json(cloudCatalogJSON)["choices"]!)
            .setting(["catalog", "models"], json(cloudCatalogJSON)["models"]!)
            .setting(["catalog", "voices"], json(cloudCatalogJSON)["voices"]!)
            .setting(["catalog", "presets"], json(#"[{"id":"all_openai","label":"All OpenAI","note":"Everything on OpenAI: one key.","limits":{"offline":false},"roles":"# + roles + "}]"))
    }

    /// The online half of the brain's catalogue (catalog_message on 2026-12-21, only what the app reads), with keys for
    /// OpenAI and Anthropic only.
    static let cloudCatalogJSON = #"""
{"choices": [{"role": "voice", "provider": "openai", "available": true, "credential_found": true}, {"role": "voice", "provider": "gemini", "available": true, "credential_found": false}, {"role": "voice", "provider": "xai", "available": true, "credential_found": false}, {"role": "vision", "provider": "anthropic", "available": true, "credential_found": true}, {"role": "vision", "provider": "openai", "available": true, "credential_found": true}, {"role": "vision", "provider": "gemini", "available": true, "credential_found": false}, {"role": "vision", "provider": "xai", "available": true, "credential_found": false}, {"role": "vision", "provider": "openrouter", "available": true, "credential_found": false}, {"role": "worker", "provider": "anthropic", "available": true, "credential_found": true}, {"role": "worker", "provider": "openai", "available": true, "credential_found": true}, {"role": "worker", "provider": "gemini", "available": true, "credential_found": false}, {"role": "worker", "provider": "xai", "available": true, "credential_found": false}, {"role": "worker", "provider": "openrouter", "available": true, "credential_found": false}, {"role": "control", "provider": "anthropic", "available": true, "credential_found": true}, {"role": "control", "provider": "openai", "available": true, "credential_found": true}, {"role": "control", "provider": "gemini", "available": true, "credential_found": false}, {"role": "control", "provider": "xai", "available": false, "credential_found": false}, {"role": "control", "provider": "openrouter", "available": true, "credential_found": false}, {"role": "summary", "provider": "anthropic", "available": true, "credential_found": true}, {"role": "summary", "provider": "openai", "available": true, "credential_found": true}, {"role": "summary", "provider": "gemini", "available": true, "credential_found": false}, {"role": "summary", "provider": "xai", "available": true, "credential_found": false}, {"role": "summary", "provider": "openrouter", "available": true, "credential_found": false}, {"role": "talk", "provider": "anthropic", "available": false, "credential_found": true}, {"role": "talk", "provider": "openai", "available": true, "credential_found": true}, {"role": "talk", "provider": "gemini", "available": false, "credential_found": false}, {"role": "talk", "provider": "xai", "available": false, "credential_found": false}, {"role": "talk", "provider": "openrouter", "available": false, "credential_found": false}, {"role": "decision", "provider": "openai", "available": true, "credential_found": true}, {"role": "decision", "provider": "gemini", "available": true, "credential_found": false}, {"role": "decision", "provider": "openrouter", "available": true, "credential_found": false}], "models": [{"role": "voice", "provider": "openai", "id": "gpt-realtime-2.1", "label": "gpt-realtime-2.1"}, {"role": "voice", "provider": "openai", "id": "gpt-realtime-2.1-mini", "label": "gpt-realtime-2.1-mini"}, {"role": "voice", "provider": "gemini", "id": "gemini-live-1", "label": "gemini-live-1"}, {"role": "voice", "provider": "gemini", "id": "gemini-4-live", "label": "gemini-4-live"}, {"role": "voice", "provider": "gemini", "id": "gemini-3.8-live", "label": "gemini-3.8-live"}, {"role": "voice", "provider": "xai", "id": "grok-voice-3.0", "label": "grok-voice-3.0"}, {"role": "vision", "provider": "anthropic", "id": "claude-haiku-5-5", "label": "Haiku 5.5"}, {"role": "vision", "provider": "anthropic", "id": "claude-sonnet-5-5", "label": "Sonnet 5.5"}, {"role": "vision", "provider": "anthropic", "id": "claude-opus-5-5", "label": "Opus 5.5"}, {"role": "vision", "provider": "openai", "id": "gpt-6.1-terra", "label": "gpt-6.1-terra", "hint": "visual reasoning, computer use"}, {"role": "vision", "provider": "openai", "id": "gpt-6-luna", "label": "gpt-6-luna", "hint": "most efficient"}, {"role": "vision", "provider": "openai", "id": "gpt-6.2-sol", "label": "gpt-6.2-sol", "hint": "agents at scale"}, {"role": "vision", "provider": "gemini", "id": "gemini-4-hydrogen", "label": "gemini-4-hydrogen", "hint": "everyday agentic work"}, {"role": "vision", "provider": "gemini", "id": "gemini-helium", "label": "gemini-helium", "hint": "high volume"}, {"role": "vision", "provider": "gemini", "id": "gemini-4-neon", "label": "gemini-4-neon", "hint": "frontier, fast"}, {"role": "vision", "provider": "xai", "id": "grok-4.7", "label": "grok-4.7"}, {"role": "vision", "provider": "openrouter", "id": "anthropic/claude-haiku-5.5", "label": "anthropic/claude-haiku-5.5"}, {"role": "vision", "provider": "openrouter", "id": "openai/gpt-6.1-terra", "label": "openai/gpt-6.1-terra"}, {"role": "vision", "provider": "openrouter", "id": "google/gemini-4-hydrogen", "label": "google/gemini-4-hydrogen"}, {"role": "worker", "provider": "anthropic", "id": "claude-sonnet-5-5", "label": "Sonnet 5.5"}, {"role": "worker", "provider": "anthropic", "id": "claude-opus-5-5", "label": "Opus 5.5"}, {"role": "worker", "provider": "anthropic", "id": "claude-fable-5-2", "label": "Fable 5.2"}, {"role": "worker", "provider": "anthropic", "id": "claude-haiku-5-5", "label": "Haiku 5.5"}, {"role": "worker", "provider": "openai", "id": "gpt-6.2-sol", "label": "gpt-6.2-sol", "hint": "agents at scale"}, {"role": "worker", "provider": "openai", "id": "gpt-6.3-astra", "label": "gpt-6.3-astra", "hint": "flagship"}, {"role": "worker", "provider": "openai", "id": "gpt-6.1-terra", "label": "gpt-6.1-terra", "hint": "visual reasoning, computer use"}, {"role": "worker", "provider": "gemini", "id": "gemini-4-neon", "label": "gemini-4-neon", "hint": "frontier, fast"}, {"role": "worker", "provider": "gemini", "id": "gemini-4-carbon", "label": "gemini-4-carbon", "hint": "strongest reasoning"}, {"role": "worker", "provider": "gemini", "id": "gemini-4-hydrogen", "label": "gemini-4-hydrogen", "hint": "everyday agentic work"}, {"role": "worker", "provider": "xai", "id": "grok-4.7", "label": "grok-4.7"}, {"role": "worker", "provider": "openrouter", "id": "anthropic/claude-sonnet-5.5", "label": "anthropic/claude-sonnet-5.5"}, {"role": "worker", "provider": "openrouter", "id": "anthropic/claude-opus-5.5", "label": "anthropic/claude-opus-5.5"}, {"role": "worker", "provider": "openrouter", "id": "openai/gpt-6.2-sol", "label": "openai/gpt-6.2-sol"}, {"role": "worker", "provider": "openrouter", "id": "google/gemini-4-neon", "label": "google/gemini-4-neon"}, {"role": "control", "provider": "anthropic", "id": "claude-sonnet-5-5", "label": "Sonnet 5.5"}, {"role": "control", "provider": "anthropic", "id": "claude-opus-5-5", "label": "Opus 5.5"}, {"role": "control", "provider": "openai", "id": "gpt-6.1-terra", "label": "gpt-6.1-terra", "hint": "visual reasoning, computer use"}, {"role": "control", "provider": "openai", "id": "gpt-6.2-sol", "label": "gpt-6.2-sol", "hint": "agents at scale"}, {"role": "control", "provider": "gemini", "id": "gemini-4-hydrogen", "label": "gemini-4-hydrogen", "hint": "everyday agentic work"}, {"role": "control", "provider": "gemini", "id": "gemini-4-neon", "label": "gemini-4-neon", "hint": "frontier, fast"}, {"role": "control", "provider": "openrouter", "id": "anthropic/claude-sonnet-5.5", "label": "anthropic/claude-sonnet-5.5"}, {"role": "control", "provider": "openrouter", "id": "openai/gpt-6.1-terra", "label": "openai/gpt-6.1-terra"}, {"role": "control", "provider": "openrouter", "id": "google/gemini-4-hydrogen", "label": "google/gemini-4-hydrogen"}, {"role": "summary", "provider": "anthropic", "id": "claude-haiku-5-5", "label": "Haiku 5.5"}, {"role": "summary", "provider": "anthropic", "id": "claude-sonnet-5-5", "label": "Sonnet 5.5"}, {"role": "summary", "provider": "openai", "id": "gpt-6-luna", "label": "gpt-6-luna", "hint": "most efficient"}, {"role": "summary", "provider": "openai", "id": "gpt-6.1-terra", "label": "gpt-6.1-terra", "hint": "visual reasoning, computer use"}, {"role": "summary", "provider": "gemini", "id": "gemini-helium", "label": "gemini-helium", "hint": "high volume"}, {"role": "summary", "provider": "gemini", "id": "gemini-4-hydrogen", "label": "gemini-4-hydrogen", "hint": "everyday agentic work"}, {"role": "summary", "provider": "xai", "id": "grok-4.7", "label": "grok-4.7"}, {"role": "summary", "provider": "openrouter", "id": "anthropic/claude-haiku-5.5", "label": "anthropic/claude-haiku-5.5"}, {"role": "summary", "provider": "openrouter", "id": "openai/gpt-6-luna", "label": "openai/gpt-6-luna"}, {"role": "summary", "provider": "openrouter", "id": "google/gemini-helium", "label": "google/gemini-helium"}, {"role": "talk", "provider": "openai", "id": "gpt-6-luna", "label": "gpt-6-luna", "hint": "most efficient"}, {"role": "talk", "provider": "openai", "id": "gpt-6.1-terra", "label": "gpt-6.1-terra", "hint": "visual reasoning, computer use"}, {"role": "decision", "provider": "openai", "id": "gpt-6-luna", "label": "gpt-6-luna", "hint": "most efficient"}, {"role": "decision", "provider": "gemini", "id": "gemini-decision-2", "label": "gemini-decision-2"}, {"role": "decision", "provider": "openrouter", "id": "typesafe/jev-1.14", "label": "typesafe/jev-1.14"}], "voices": [{"provider": "openai", "id": "marin"}, {"provider": "openai", "id": "cedar"}, {"provider": "openai", "id": "alloy"}, {"provider": "openai", "id": "ash"}, {"provider": "openai", "id": "ballad"}, {"provider": "openai", "id": "coral"}, {"provider": "openai", "id": "echo"}, {"provider": "openai", "id": "sage"}, {"provider": "openai", "id": "shimmer"}, {"provider": "openai", "id": "verse"}, {"provider": "gemini", "id": "Zephyr"}, {"provider": "gemini", "id": "Kore"}, {"provider": "xai", "id": "eve"}, {"provider": "xai", "id": "ara"}, {"provider": "xai", "id": "rex"}], "providers": [{"id": "anthropic", "label": "Anthropic (Claude)", "short": "Claude"}, {"id": "openai", "label": "OpenAI", "short": "OpenAI"}, {"id": "gemini", "label": "Google (Gemini)", "short": "Google"}, {"id": "xai", "label": "xAI (Grok)", "short": "xAI"}, {"id": "openrouter", "label": "OpenRouter", "short": "OpenRouter"}, {"id": "local", "label": "On this Mac (Ollama, LM Studio)", "short": "This Mac"}]}
"""#

    static let localModelsJSON = #"""
{"catalog": {"local": {"models": [{"kind": "speech", "id": "qwen3-asr-0.6b", "label": "Qwen3-ASR 0.6B", "size_mb": 1010, "note": "Accurate, 30 languages and 22 Chinese dialects.", "default": true, "state": "installed", "selectable": true}, {"kind": "speech", "id": "parakeet-tdt-0.6b-v3", "label": "Parakeet TDT 0.6B v3", "size_mb": 2510, "note": "Accurate and quick, 25 European languages.", "default": false, "state": "missing", "selectable": true, "command": "hf download mlx-community/parakeet-tdt-0.6b-v3"}, {"kind": "speech", "id": "whisper-small", "label": "Whisper small", "size_mb": 481, "note": "Smallest, 99 languages; weak on single words.", "default": false, "state": "missing", "selectable": true, "command": "hf download mlx-community/whisper-small-mlx"}, {"kind": "speech", "id": "whisper-large-v3-turbo", "label": "Whisper large-v3-turbo", "size_mb": 1610, "note": "Accurate, 99 languages; slow without a recent Mac.", "default": false, "state": "missing", "selectable": true, "command": "hf download mlx-community/whisper-large-v3-turbo"}, {"kind": "speech", "id": "apple-speech", "label": "Apple speech", "size_mb": 0, "note": "No download here: macOS keeps its own model, in the languages it offers.", "default": false, "state": "builtin", "selectable": true}, {"kind": "speech", "id": "whisper-server", "label": "Your whisper server", "size_mb": 0, "note": "A whisper.cpp server you run on this Mac.", "default": false, "state": "builtin", "selectable": true}, {"kind": "voice", "id": "qwen3-tts:Ryan", "label": "Qwen3-TTS 0.6B", "size_mb": 1973, "note": "Natural, about 10 languages; can clone a voice.", "default": true, "state": "missing", "selectable": true, "command": "hf download mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-8bit"}, {"kind": "voice", "id": "kokoro:af_heart", "label": "Kokoro-82M", "size_mb": 389, "note": "Small and quick, 8 languages and 54 voices.", "default": false, "state": "missing", "selectable": true, "command": "hf download mlx-community/Kokoro-82M-bf16"}, {"kind": "voice", "id": "default", "label": "macOS voices", "size_mb": 0, "note": "No download: the voices of say. Flatter than the others.", "default": false, "state": "builtin", "selectable": true}, {"kind": "llm", "id": "qwen3.5-4b-selfjev", "label": "Qwen3.5-4B with SelfJev", "size_mb": 3291, "note": "Answers, images and decisions from one model in the brain; 3 to 4 GB of memory.", "default": true, "state": "missing", "selectable": true, "command": "hf download mlx-community/Qwen3.5-4B-MLX-4bit --revision 32f3e8ecf65426fc3306969496342d504bfa13f3 && hf download Jwuthrich/selfjev-4b-vision --revision 96870c2253e64b7e5f2a4472ad49603643453cb2"}, {"kind": "decision", "id": "selfjev-4b-vision", "label": "SelfJev-4B Vision", "size_mb": 230, "note": "Quick checks while Jarvis acts in apps: a 230 MB adapter on the Qwen3.5-4B above (downloaded too if missing).", "default": true, "state": "missing", "selectable": true, "command": "hf download mlx-community/Qwen3.5-4B-MLX-4bit --revision 32f3e8ecf65426fc3306969496342d504bfa13f3 && hf download Jwuthrich/selfjev-4b-vision --revision 96870c2253e64b7e5f2a4472ad49603643453cb2"}, {"kind": "llm", "id": "qwen3:4b-instruct-2507", "label": "Qwen3 4B (Ollama)", "size_mb": 2500, "note": "Quick text answers; no images.", "default": false, "state": "installed", "selectable": true, "command": "ollama pull qwen3:4b-instruct-2507"}, {"kind": "llm", "id": "qwen3:8b", "label": "Qwen3 8B (Ollama)", "size_mb": 5200, "note": "Better text answers, slower; no images.", "default": false, "state": "missing", "selectable": true, "command": "ollama pull qwen3:8b"}, {"kind": "llm", "id": "qwen3-vl:4b-instruct", "label": "Qwen3-VL 4B (Ollama)", "size_mb": 3300, "note": "Reads images.", "default": false, "state": "missing", "selectable": true, "command": "ollama pull qwen3-vl:4b-instruct"}, {"kind": "llm", "id": "qwen3-vl:8b", "label": "Qwen3-VL 8B (Ollama)", "size_mb": 6100, "note": "Reads images better; needs more memory.", "default": false, "state": "missing", "selectable": true, "command": "ollama pull qwen3-vl:8b"}], "decision": {"adapter": false}}}, "running": [{"role": "decision", "state": "unavailable", "provider": "local", "model": "selfjev-4b-vision", "reason": "heuristic fallback: SelfJev not installed: the mlx-vlm package is not installed"}], "values": {"roles": {"voice": {"provider": "local", "model": "apple-speech", "voice": "default"}, "talk": {"provider": "local", "model": "qwen3:4b-instruct-2507"}, "decision": {"provider": "local", "model": "selfjev-4b-vision"}}}}
"""#
}

@Suite struct OrbShaderTests {
    /// The shader is compiled from source at run time, so a mistake in it shows only here.
    @Test(.enabled(if: MTLCreateSystemDefaultDevice() != nil, "this machine has no Metal device"))
    func shaderCompiles() throws {
        let device = try #require(MTLCreateSystemDefaultDevice())
        let pipeline = try ShaderProgram.compile(device: device, source: OrbShader.source, vertex: OrbShader.vertexFunction, fragment: OrbShader.fragmentFunction)
        #expect(pipeline.device === device)
    }

    /// The live orb as the shader draws it, one picture per mood at a fixed time, so its look can be
    /// checked without the app.
    @MainActor
    @Test(.enabled(if: MTLCreateSystemDefaultDevice() != nil, "this machine has no Metal device"))
    func liveOrbPictures() throws {
        let program = try #require(ShaderProgram.orb)
        for mood in OrbMood.allCases {
            let level = mood == .listening || mood == .speaking ? 0.7 : 0
            let image = try #require(OrbStill.image(program, mood: mood, level: level, side: 440, time: 7.5))
            #expect(image.width == 440)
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
        #expect(draft.permissionMode == .auto)
        draft.permissionMode = .safe
        #expect(draft.save(to: store, current: current))
        let safe = BrainSettings.load(defaults: store.dictionaryRepresentation(), infoPlist: [:])
        draft.reload(safe, defaults: store)
        #expect(draft.permissionMode == .safe && !draft.differs(from: safe))
        draft.permissionMode = .auto
        #expect(draft.save(to: store, current: safe))
        #expect(BrainSettings.load(defaults: store.dictionaryRepresentation(), infoPlist: [:]).permissionMode == .auto)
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
        // The share mode is the app's own: saved, read back, and never a reason to restart the brain.
        draft.shareMode = .window
        #expect(!draft.save(to: store, current: BrainSettings.load(defaults: store.dictionaryRepresentation(), infoPlist: [:])))
        #expect(ShareKind.saved(in: store) == .window)
        let again = AgreementDraft()
        again.reload(saved, defaults: store)
        #expect(again.shareMode == .window)
    }

    @Test func theLetterSaysWhereThingsGo() {
        #expect(AgreementView.leaves(.openai).hasPrefix("your voice and what you share go to OpenAI."))
        #expect(AgreementView.leaves(.fake).hasPrefix("the test voice runs on this Mac"))
        #expect(AgreementView.leaves(.local).hasPrefix("your voice stays on this Mac."))
        #expect(Set(VoiceBackend.allCases.map(AgreementView.backendTitle)).count == VoiceBackend.allCases.count)
        #expect(Set(AskChoice.allCases.map { AgreementView.askTitle($0) }).count == AskChoice.allCases.count)
        #expect(AgreementView.askTitle(.session, control: .drive) == "Once per session")
    }
}

/// Waits for a web view's page to finish loading.
@MainActor
private final class PageLoad: NSObject, WKNavigationDelegate {
    private var continuation: CheckedContinuation<Void, Error>?
    private var result: Result<Void, Error>?

    func wait() async throws {
        if let result { return try result.get() }
        try await withCheckedThrowingContinuation { continuation = $0 }
    }

    private func finish(_ outcome: Result<Void, Error>) {
        guard result == nil else { return }
        result = outcome
        continuation?.resume(with: outcome)
        continuation = nil
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { finish(.success(())) }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { finish(.failure(error)) }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { finish(.failure(error)) }
}
