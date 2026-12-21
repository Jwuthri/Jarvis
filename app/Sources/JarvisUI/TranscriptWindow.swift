import AVFoundation
import JarvisCore
import SwiftUI

/// The transcript window: your words small, Jarvis's words large, what it did as notes in the margin
/// beside the sentence that started it, and Jarvis's face at the bottom with the controls.
public struct TranscriptWindow: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState

    public init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState) {
        self.model = model
        self.levels = levels
        self.commands = commands
        self.ui = ui
    }

    public var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { context in
            TranscriptLayoutView(model: model, levels: levels, commands: commands, ui: ui, now: context.date.timeIntervalSince1970)
        }
        .background(Palette.background)
    }
}

/// The window at one moment; `now` drives the elapsed times and countdowns.
public struct TranscriptLayoutView: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState
    let now: Double

    public init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState, now: Double) {
        self.model = model
        self.levels = levels
        self.commands = commands
        self.ui = ui
        self.now = now
    }

    public var body: some View {
        VStack(spacing: 0) {
            TopBar(model: model)
            if let notice = model.notice { NoticeLine(text: notice) { model.clearNotice() } }
            if let banner = model.controlBanner { BannerLine(text: banner, tint: Palette.stop) }
            if !model.approvals.isEmpty { ApprovalsLine(model: model) }
            Conversation(model: model, ui: ui, now: now)
            if let status = model.toolStatus(now: now) {
                Text(status.text).font(Typeface.small).foregroundStyle(status.isNotice ? Palette.stop : Palette.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 80).padding(.bottom, 6)
            }
            if !model.confirms.isEmpty || !model.questions.isEmpty { Cards(model: model, ui: ui, now: now) }
            if model.camera.isOn {
                CameraPreview(session: commands.cameraSession).frame(height: 120)
                    .clipShape(RoundedRectangle(cornerRadius: Radius.insetCard, style: .continuous)).padding(.horizontal, 24).padding(.bottom, 8)
            }
            if model.memory.open { MemoryPanel(model: model, ui: ui) }
            TypeLine(model: model, ui: ui)
            BottomBar(model: model, levels: levels, commands: commands, ui: ui)
            StatsLine(model: model)
        }
        .background(Palette.background)
        .foregroundStyle(Palette.text)
        .confirmationDialog(Display.capQuestion(model.usage), isPresented: ui.binding(\.askCap)) {
            Button("Resume and allow more") { model.resume() }
            Button("Cancel", role: .cancel) {}
        }
    }
}

// MARK: - Top

private struct TopBar: View {
    let model: SessionModel

    var body: some View {
        HStack(spacing: 8) {
            Spacer()
            if case .on(let label) = model.share {
                Chip { WindowGlyph().stroke(Palette.secondary, lineWidth: 1.4).frame(width: 13, height: 11); Text("Sharing: ").foregroundStyle(Palette.secondary) + Text(label).bold() }
            }
            if case .on(let label) = model.camera {
                Chip { Text("Camera: ").foregroundStyle(Palette.secondary) + Text(label).bold() }
            }
            if let usage = model.usage {
                let today = MeterReading(usage).today
                Chip { Text("Today ").foregroundStyle(Palette.secondary) + Text(today.text).bold() }.monospacedDigit()
            }
        }
        .frame(height: 52)
        .padding(.horizontal, 20)
    }
}

private struct Chip<Content: View>: View {
    @ViewBuilder let content: () -> Content

    var body: some View {
        HStack(spacing: 6) { content() }
            .font(Typeface.small).lineLimit(1)
            .padding(.horizontal, 11).frame(height: 26)
            .background(Palette.surface, in: Capsule())
    }
}

private struct NoticeLine: View {
    let text: String
    let dismiss: () -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Text(text).font(Typeface.body).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
            Button("Dismiss", action: dismiss).buttonStyle(JarvisButtonStyle(.secondary, height: 28))
        }
        .padding(14).card(radius: Radius.insetCard).padding(.horizontal, 24).padding(.bottom, 8)
    }
}

private struct BannerLine: View {
    let text: String
    let tint: Color

    var body: some View {
        HStack(spacing: 10) {
            Circle().fill(tint).frame(width: 8, height: 8)
            Text(text).font(Typeface.body).frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(14).card(radius: Radius.insetCard).padding(.horizontal, 24).padding(.bottom, 8)
    }
}

/// The approvals in force. The brain takes them back per access level, so each level has one button.
private struct ApprovalsLine: View {
    let model: SessionModel

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(ApprovalGroup.groups(model.approvals)) { group in
                HStack(alignment: .top, spacing: 12) {
                    VStack(alignment: .leading, spacing: 2) {
                        ForEach(group.lines, id: \.self) { line in
                            (Text("Allowed without asking: ").foregroundStyle(Palette.secondary) + Text(line)).font(Typeface.body)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    Button(group.takeBackLabel) { model.revokeApprovals(access: group.access) }
                        .buttonStyle(JarvisButtonStyle(.secondary, height: 28)).disabled(!model.connected)
                }
            }
        }
        .padding(14).card(radius: Radius.insetCard).padding(.horizontal, 24).padding(.bottom, 8)
    }
}

// MARK: - Conversation

private struct Conversation: View {
    let model: SessionModel
    let ui: UIState
    let now: Double

    var body: some View {
        let blocks = TranscriptBlock.blocks(model.transcript, jobs: model.feedJobs, anchors: model.jobAnchors)
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 22) {
                    if blocks.isEmpty {
                        Text("What you say and what I answer shows here.").font(Typeface.body).foregroundStyle(Palette.secondary)
                    }
                    ForEach(blocks) { block in
                        HStack(alignment: .top, spacing: 40) {
                            Group {
                                if let line = block.line { LineView(line: line) } else { Color.clear.frame(height: 1) }
                            }
                            .frame(maxWidth: 560, alignment: .leading)
                            VStack(alignment: .leading, spacing: 14) {
                                ForEach(block.jobs, id: \.id) { job in JobNote(job: job, model: model, ui: ui, now: now) }
                            }
                            .frame(width: 220, alignment: .leading)
                        }
                        .id(block.id)
                    }
                }
                .padding(EdgeInsets(top: 24, leading: 80, bottom: 24, trailing: 40))
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .onChange(of: model.transcript.last) { _, last in
                if let last { proxy.scrollTo(last.id, anchor: .bottom) }
            }
        }
    }
}

private struct LineView: View {
    let line: TranscriptLine

    var body: some View {
        switch line.role {
        case .user, .typed:
            HStack(spacing: 10) {
                Rectangle().fill(Palette.secondary).frame(width: 12, height: 1.5)
                Group {
                    if line.noWords {
                        Text("(no words heard)")
                    } else if line.role == .typed {
                        Text(line.text) + Text("  typed").font(Typeface.label)
                    } else {
                        Text(line.text)
                    }
                }
                .font(.system(size: 14)).foregroundStyle(Palette.secondary).opacity(line.final ? 1 : 0.7)
            }
            .textSelection(.enabled)
            .accessibilityLabel("You said: \(line.text)")
        case .model:
            Group {
                if line.cut {
                    Text(line.text) + Text(line.text.isEmpty ? "(interrupted)" : " (interrupted)").foregroundStyle(Palette.secondary)
                } else {
                    Text(line.text)
                }
            }
            .font(Typeface.spoken).tracking(-0.33).lineSpacing(3)
            .foregroundStyle(line.speaking ? Palette.text.opacity(0.75) : Palette.text)
            .textSelection(.enabled)
            .accessibilityLabel("Jarvis said: \(line.text)")
        case .system:
            Text(line.text).font(Typeface.small).foregroundStyle(Palette.secondary).textSelection(.enabled)
        }
    }
}

/// A job as a margin note: the live one with its steps and its stop button, an ended one with its
/// result and time.
private struct JobNote: View {
    let job: JobView
    let model: SessionModel
    let ui: UIState
    let now: Double

    var body: some View {
        let current = model.job?.id == job.id
        VStack(alignment: .leading, spacing: 10) {
            Rectangle().fill(Palette.hairline).frame(height: 1)
            HStack(spacing: 8) {
                marker
                Text(job.state == .running || job.state == .waiting ? job.stateText : job.goal)
                    .font(Typeface.smallStrong).lineLimit(2).frame(maxWidth: .infinity, alignment: .leading)
                Text(TimeText.elapsed(job.elapsed(now: now))).font(Typeface.small).monospacedDigit().foregroundStyle(Palette.secondary)
            }
            if job.isLive {
                if !job.notes.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(Array(job.notes.suffix(6).enumerated()), id: \.offset) { index, note in
                            let last = index == min(6, job.notes.count) - 1
                            HStack(alignment: .firstTextBaseline, spacing: 8) {
                                if last && job.state == .running {
                                    Circle().trim(from: 0, to: 0.75).stroke(Palette.accent, lineWidth: 1.8).frame(width: 11, height: 11)
                                } else {
                                    CheckMark().stroke(Palette.done, style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round)).frame(width: 11, height: 11)
                                }
                                Text(note).font(Typeface.small).foregroundStyle(last ? Palette.text : Palette.secondary).fontWeight(last ? .semibold : .regular)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                }
                Text(job.accessText).font(Typeface.small).foregroundStyle(Palette.secondary)
                if let approval = job.approvalText { Text(approval).font(Typeface.small).foregroundStyle(Palette.accent) }
                if let scope = ScopeReading.reading(job: job, cursor: model.cursor) { ScopeView(reading: scope, compact: true) }
                if job.state == .running {
                    Button(job.stopping ? "Stopping…" : "Stop this job") { model.stopJob() }
                        .buttonStyle(JarvisButtonStyle(.secondary, height: 28)).disabled(job.stopping || !model.connected)
                }
            } else {
                if let result = job.result, !result.isEmpty {
                    Text(result).font(Typeface.small).foregroundStyle(Palette.secondary).lineLimit(4).textSelection(.enabled)
                }
                if let undone = job.undoneText { Text(undone).font(Typeface.small).foregroundStyle(Palette.secondary) }
                if current && job.showsUndo { UndoButton(job: job, model: model, ui: ui) }
            }
            if let cost = job.costUsd, cost > 0 {
                Text("est. \(Meter.usd(cost))").font(Typeface.small).monospacedDigit().foregroundStyle(Palette.secondary)
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Job: \(job.stateText)")
    }

    @ViewBuilder private var marker: some View {
        switch job.state {
        case .running, .waiting:
            Circle().fill(Palette.accent).frame(width: 7, height: 7).padding(.horizontal, 2)
        case .done:
            CheckMark().stroke(Palette.done, style: StrokeStyle(lineWidth: 2.2, lineCap: .round, lineJoin: .round)).frame(width: 12, height: 12)
        case .failed, .stopped:
            Text("×").font(Typeface.bodyStrong).foregroundStyle(Palette.stop).frame(width: 12)
        }
    }
}

private struct UndoButton: View {
    let job: JobView
    let model: SessionModel
    let ui: UIState

    var body: some View {
        Button(job.undoing ? "Undoing…" : "Undo changes") { ui.askUndo = true }
            .buttonStyle(JarvisButtonStyle(.secondary, height: 28)).disabled(job.undoing || !model.connected)
            .confirmationDialog(
                "Undo the changes of \(job.id)? Its folders go back to how they were before the job started. What is there now is kept next to each folder as a copy.",
                isPresented: ui.binding(\.askUndo)
            ) {
                Button("Undo changes") { model.undoJob() }
                Button("Cancel", role: .cancel) {}
            }
    }
}

// MARK: - Cards, memory, typing

private struct Cards: View {
    let model: SessionModel
    let ui: UIState
    let now: Double

    var body: some View {
        VStack(spacing: 8) {
            ForEach(model.confirms) { card in
                PermissionCard(card: card, now: now, connected: model.connected) { id, yes, session in
                    model.answerConfirm(id, yes: yes, via: "click", forSession: session)
                }
            }
            ForEach(model.questions) { card in QuestionCardView(card: card, model: model, ui: ui) }
        }
        .padding(.horizontal, 24).padding(.bottom, 8)
    }
}

struct QuestionCardView: View {
    let card: QuestionCard
    let model: SessionModel
    let ui: UIState
    var width: CGFloat = Metrics.permissionWidth

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("The job asks: \(card.text)").font(Typeface.cardTitle).fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                TextField("Your answer", text: ui.answer(card.id)).textFieldStyle(.plain).font(Typeface.body)
                    .padding(.horizontal, 12).frame(height: Metrics.buttonHeight)
                    .background(Palette.inset, in: RoundedRectangle(cornerRadius: Radius.button, style: .continuous))
                    .onSubmit(send)
                Button("Send", action: send).buttonStyle(JarvisButtonStyle(.primary))
                    .disabled(card.answered || ui.answers[card.id, default: ""].isEmpty || !model.connected)
            }
        }
        .padding(Metrics.cardPadding)
        .frame(width: width, alignment: .leading)
        .floatingSurface(radius: Radius.permission, shadow: false)
    }

    private func send() { model.answerQuestion(card.id, text: ui.answers[card.id, default: ""]) }
}

private struct MemoryPanel: View {
    let model: SessionModel
    let ui: UIState

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Memory").sectionLabel()
                Spacer()
                Text(model.memory.status(connected: model.connected)).font(Typeface.small).foregroundStyle(Palette.secondary)
            }
            ForEach(model.memory.items ?? []) { item in
                HStack(spacing: 10) {
                    Text(item.text).font(Typeface.body).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                    Text(Display.created(item.created)).font(Typeface.small).monospacedDigit().foregroundStyle(Palette.secondary)
                    let deleting = model.memory.deleting.contains(item.id)
                    Button(deleting ? "Deleting…" : "Delete") { ui.memoryToDelete = item }
                        .buttonStyle(JarvisButtonStyle(.quiet, height: 28)).disabled(deleting || !model.connected)
                }
            }
        }
        .padding(14).card(radius: Radius.insetCard).padding(.horizontal, 24).padding(.bottom, 8)
        .confirmationDialog(
            "Delete this memory? Jarvis will no longer be told: \"\(ui.memoryToDelete?.text ?? "")\"",
            isPresented: Binding(get: { ui.memoryToDelete != nil }, set: { if !$0 { ui.memoryToDelete = nil } })
        ) {
            Button("Delete", role: .destructive) {
                if let item = ui.memoryToDelete { model.deleteMemory(item.id) }
            }
            Button("Cancel", role: .cancel) {}
        }
    }
}

private struct TypeLine: View {
    let model: SessionModel
    let ui: UIState

    var body: some View {
        HStack(spacing: 8) {
            TextField("Type to Jarvis", text: ui.binding(\.typed)).textFieldStyle(.plain).font(Typeface.body)
                .padding(.horizontal, 14).frame(height: Metrics.buttonHeight)
                .background(Palette.surface, in: RoundedRectangle(cornerRadius: Radius.button, style: .continuous))
                .onSubmit(send).disabled(!model.canType)
            Button("Send", action: send).buttonStyle(JarvisButtonStyle(.secondary))
                .disabled(!model.canType || ui.typed.trimmingCharacters(in: .whitespaces).isEmpty)
        }
        .padding(.horizontal, 24).padding(.vertical, 10)
    }

    private func send() {
        if model.sendText(ui.typed) { ui.typed = "" }
    }
}

// MARK: - Bottom

private struct BottomBar: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState

    var body: some View {
        let mood = model.capsule.mood
        HStack(alignment: .center, spacing: 24) {
            HStack(spacing: 8) {
                Button(model.liveRequested ? "End session" : model.starting ? "Starting…" : "Start") {
                    Task { model.liveRequested ? await model.stop() : await model.start() }
                }
                .buttonStyle(JarvisButtonStyle(model.liveRequested ? .secondary : .primary))
                .disabled(model.starting || (!model.liveRequested && !model.connected))
                Button(shareTitle) { Task { model.share.isOn ? model.stopSharing() : await model.startSharing() } }
                    .buttonStyle(JarvisButtonStyle(.secondary))
                    .disabled(model.share == .starting || (!model.share.isOn && !model.canStartSource))
                Button(cameraTitle) { Task { model.camera.isOn ? model.stopCamera() : await model.startCamera() } }
                    .buttonStyle(JarvisButtonStyle(.secondary))
                    .disabled(model.camera == .starting || (!model.camera.isOn && !model.canStartSource))
                Button(model.memory.open ? "Hide memory" : "Memory") { model.toggleMemory() }.buttonStyle(JarvisButtonStyle(.quiet))
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            VStack(spacing: 8) {
                OrbView(mood: mood, level: levels.level(for: mood), size: 96, live: true)
                Text(stateText).sectionLabel()
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Jarvis: \(stateText)")

            HStack(spacing: 10) {
                if model.showsWake { Button("Wake") { model.wake(reason: "click") }.buttonStyle(JarvisButtonStyle(.secondary)) }
                if case .stopped = model.brainProcess {
                    Button("Restart brain") { commands.restartBrain() }.buttonStyle(JarvisButtonStyle(.secondary))
                } else if case .failed = model.link {
                    Button("Reconnect") { commands.reconnect() }.buttonStyle(JarvisButtonStyle(.secondary))
                }
                if model.showsResume {
                    Button("Resume") { if model.brainLive == "capped" { ui.askCap = true } else { model.resume() } }
                        .buttonStyle(JarvisButtonStyle(.primary))
                }
                if model.canInterrupt {
                    Button { model.interrupt() } label: { HStack(spacing: 8) { Text("Interrupt"); Keycap("space") } }
                        .buttonStyle(JarvisButtonStyle(.secondary))
                        .help("Cuts what Jarvis is saying, as talking over it does. Also Space.")
                }
                VStack(spacing: 4) {
                    Button("STOP") { model.halt(reason: "stop button") }
                        .buttonStyle(JarvisButtonStyle(.stop))
                        .accessibilityLabel("Stop everything")
                        .help("Stops speech, tools and jobs. Also Esc twice.")
                    HStack(spacing: 3) { Keycap("esc"); Keycap("esc") }.scaleEffect(0.85).accessibilityHidden(true)
                }
            }
            .frame(maxWidth: .infinity, alignment: .trailing)
        }
        .padding(.horizontal, 24).padding(.vertical, 14)
        .overlay(alignment: .top) { Rectangle().fill(Palette.hairline).frame(height: 1) }
    }

    private var stateText: String { Display.badge(model.stateLabel) }

    private var shareTitle: String {
        switch model.share {
        case .on: "Stop sharing"
        case .starting: "Choosing…"
        case .off: "Share window"
        }
    }

    private var cameraTitle: String {
        switch model.camera {
        case .on: "Stop camera"
        case .starting: "Opening…"
        case .off: "Camera"
        }
    }
}

private struct StatsLine: View {
    let model: SessionModel

    var body: some View {
        Text(text).font(.system(size: 10, design: .monospaced)).foregroundStyle(Palette.secondary)
            .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 24).padding(.bottom, 8)
    }

    private var text: String {
        guard let welcome = model.welcome, model.connected else { return "not connected" }
        let stats = model.stats
        var parts = [
            "RTT \(stats.rttMs.map { String(Int($0)) } ?? "-") ms",
            "underruns \(stats.underruns)",
            "buffer \(stats.bufferedMs) ms",
            "mic → \(welcome.audio.inRate) Hz, voice \(welcome.audio.outRate) Hz",
        ]
        if model.share.isOn { parts.append("screen ≤\(model.pace.screenFps) fps, \(stats.screenFrames) frames") }
        if model.camera.isOn { parts.append("camera ≤\(model.pace.cameraFps) fps, \(stats.cameraFrames) frames") }
        parts.append("\(welcome.provider) \(welcome.model)")
        return parts.joined(separator: " · ")
    }
}

/// The camera preview while the camera is on.
struct CameraPreview: NSViewRepresentable {
    let session: AVCaptureSession?

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        view.wantsLayer = true
        let layer = AVCaptureVideoPreviewLayer()
        layer.videoGravity = .resizeAspect
        view.layer = layer
        return view
    }

    func updateNSView(_ view: NSView, context: Context) {
        (view.layer as? AVCaptureVideoPreviewLayer)?.session = session
    }
}

extension UIState {
    func binding<Value>(_ keyPath: ReferenceWritableKeyPath<UIState, Value>) -> Binding<Value> {
        Binding(get: { self[keyPath: keyPath] }, set: { self[keyPath: keyPath] = $0 })
    }

    func answer(_ id: String) -> Binding<String> {
        Binding(get: { self.answers[id, default: ""] }, set: { self.answers[id] = $0 })
    }
}
