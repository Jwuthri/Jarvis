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
            TopBar(model: model, commands: commands)
            if let notice = model.notice { NoticeLine(text: notice) { model.clearNotice() } }
            if let banner = model.controlBanner { QuietLine(text: banner) }
            Conversation(model: model, ui: ui, now: now)
            if let status = model.toolStatus(now: now) {
                Text(status.text).font(Typeface.small).foregroundStyle(status.isNotice ? Palette.stop : Palette.secondary)
                    .frame(maxWidth: 900, alignment: .leading).padding(.horizontal, 32).frame(maxWidth: .infinity).padding(.bottom, 6)
            }
            if !model.confirms.isEmpty || !model.questions.isEmpty { Cards(model: model, ui: ui, now: now) }
            if model.camera.isOn {
                CameraPreview(session: commands.cameraSession).frame(height: 120)
                    .clipShape(RoundedRectangle(cornerRadius: Radius.insetCard, style: .continuous)).padding(.horizontal, 24).padding(.bottom, 8)
            }
            if model.memory.open { MemoryPanel(model: model, ui: ui) }
            TypeLine(model: model, ui: ui)
            BottomBar(model: model, levels: levels, commands: commands, ui: ui)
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
    let commands: AppCommands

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
            Button("Settings") { commands.showSettings() }
                .buttonStyle(JarvisButtonStyle(.secondary, height: 26, compact: true))
                .help("Jarvis Settings: senses, keys, what Jarvis may do")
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

/// One slim line for what a running control job means (the capsule and the sonar show it too).
private struct QuietLine: View {
    let text: String

    var body: some View {
        HStack(spacing: 8) {
            Circle().fill(Palette.accent).frame(width: 6, height: 6)
            Text(text).font(Typeface.small).foregroundStyle(Palette.secondary).lineLimit(2)
        }
        .frame(maxWidth: 900, alignment: .leading)
        .padding(.horizontal, 32).frame(maxWidth: .infinity).padding(.bottom, 4)
    }
}

/// The approvals in force, as a note in the margin. The brain takes them back per access level, so each
/// level has one button.
private struct ApprovalsNote: View {
    let model: SessionModel

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Rectangle().fill(Palette.hairline).frame(height: 1)
            Text("Allowed without asking").font(Typeface.smallStrong)
            ForEach(ApprovalGroup.groups(model.approvals)) { group in
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(group.lines, id: \.self) { line in
                        Text(line).font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
                    }
                    Button(group.takeBackLabel) { model.revokeApprovals(access: group.access) }
                        .buttonStyle(JarvisButtonStyle(.secondary, height: 26, compact: true)).disabled(!model.connected)
                }
            }
        }
        .accessibilityElement(children: .contain)
    }
}

// MARK: - Conversation

private struct Conversation: View {
    let model: SessionModel
    let ui: UIState
    let now: Double

    var body: some View {
        let blocks = TranscriptBlock.blocks(model.transcript, jobs: model.feedJobs, anchors: model.jobAnchors)
        // The margin for job notes only takes room when there is a note to put in it.
        let margin = !model.approvals.isEmpty || blocks.contains { !$0.jobs.isEmpty }
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 22) {
                    if !model.approvals.isEmpty {
                        HStack(alignment: .top, spacing: 40) {
                            Color.clear.frame(maxWidth: .infinity, maxHeight: 1)
                            ApprovalsNote(model: model).frame(width: 220, alignment: .leading)
                        }
                    }
                    if blocks.isEmpty {
                        Text("What you say and what I answer shows here.").font(Typeface.body).foregroundStyle(Palette.secondary)
                    }
                    ForEach(blocks) { block in
                        HStack(alignment: .top, spacing: 40) {
                            Group {
                                if let line = block.line { LineView(line: line) } else { Color.clear.frame(height: 1) }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            if margin {
                                VStack(alignment: .leading, spacing: 14) {
                                    ForEach(block.jobs, id: \.id) { job in JobNote(job: job, model: model, ui: ui, now: now) }
                                }
                                .frame(width: 220, alignment: .leading)
                            }
                        }
                        .id(block.id)
                    }
                }
                // One centred column that grows with the window up to a reading width.
                .frame(maxWidth: margin ? 900 : 680, alignment: .leading)
                .padding(.horizontal, 32).padding(.vertical, 24)
                .frame(maxWidth: .infinity)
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
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Rectangle().fill(Palette.secondary).frame(width: 12, height: 1.5)
                    .alignmentGuide(.firstTextBaseline) { d in d.height / 2 + 4 }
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
                .fixedSize(horizontal: false, vertical: true)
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
                if current, job.isControl, job.state == .running {
                    SonarView(reading: SonarReading.reading(model, screen: NSScreen.screens.first?.frame.size), size: Metrics.marginSonar)
                        .frame(maxWidth: .infinity)
                }
                Text(job.accessText).font(Typeface.small).foregroundStyle(Palette.secondary)
                if let approval = job.approvalText { Text(approval).font(Typeface.small).foregroundStyle(Palette.accent) }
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
    @AppStorage(BrainSettings.controlKey) private var control: ControlChoice = .off

    var body: some View {
        let mood = model.capsule.mood
        HStack(alignment: .center, spacing: 16) {
            HStack(spacing: 10) {
                RoundIconButton(
                    label: model.liveRequested ? "End the session" : "Start listening", size: Metrics.buttonHeight,
                    fill: model.liveRequested ? Palette.text : Palette.chip,
                    action: { Task { model.liveRequested ? await model.stop() : await model.start() } }
                ) {
                    MicGlyph().stroke(model.liveRequested ? Palette.background : Palette.text, style: StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round))
                        .frame(width: 12, height: 16)
                }
                .disabled(model.starting || (!model.liveRequested && !model.connected))
                RoundIconButton(
                    label: model.share.isOn ? "Stop sharing the window" : "Share a window", size: Metrics.buttonHeight,
                    fill: model.share.isOn ? Palette.text : Palette.chip,
                    action: { Task { model.share.isOn ? model.stopSharing() : await model.startSharing() } }
                ) {
                    ShareGlyph().stroke(model.share.isOn ? Palette.background : Palette.text, style: StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round))
                        .frame(width: 16, height: 14)
                }
                .disabled(model.share == .starting || (!model.share.isOn && !model.canStartSource))
                Menu {
                    Button(cameraTitle) { Task { model.camera.isOn ? model.stopCamera() : await model.startCamera() } }
                        .disabled(model.camera == .starting || (!model.camera.isOn && !model.canStartSource))
                    Button(model.memory.open ? "Hide memory" : "Memory") { model.toggleMemory() }
                    // The same choice as the console's "Jarvis can use apps"; a change restarts the brain,
                    // which would end a live job, so it is locked while one runs or waits.
                    Picker("Jarvis can use apps", selection: Binding(get: { control }, set: { choice in
                        guard choice != control else { return }
                        control = choice
                        commands.restartBrain()
                    })) {
                        ForEach(ControlChoice.allCases) { Text($0.title).tag($0) }
                    }
                    .pickerStyle(.menu)
                    .disabled(model.job?.isLive == true)
                    Divider()
                    Button("Diagnostics") { commands.showDiagnostics() }
                } label: {
                    Text("More").font(Typeface.smallStrong).foregroundStyle(Palette.secondary)
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()
                .accessibilityLabel("More: camera, memory, Jarvis can use apps, diagnostics")
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            VStack(spacing: 6) {
                OrbView(mood: mood, level: levels.level(for: mood), size: 96, live: true)
                Text(stateText).sectionLabel().multilineTextAlignment(.center).lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(width: 128)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Jarvis: \(stateText)")

            // The keycap hints go first when the bar runs out of room.
            ViewThatFits(in: .horizontal) {
                controls(hints: true)
                controls(hints: false)
            }
            .frame(maxWidth: .infinity, alignment: .trailing)
        }
        .padding(.horizontal, 20).padding(.vertical, 14)
        .overlay(alignment: .top) { Rectangle().fill(Palette.hairline).frame(height: 1) }
    }

    private func controls(hints: Bool) -> some View {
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
                Button { model.interrupt() } label: { HStack(spacing: 8) { Text("Interrupt"); if hints { Keycap("space") } } }
                    .buttonStyle(PillButtonStyle(trailing: hints ? 7 : 14))
                    .disabled(!model.canInterrupt)
                    .help("Cuts what Jarvis is saying, as talking over it does. Also Space.")
                // Red only while there is something to stop; once stopped, Resume is the way on.
                Button("STOP") { model.halt(reason: "stop button") }
                    .buttonStyle(JarvisButtonStyle(model.halted ? .secondary : .stop))
                    .disabled(model.halted)
                    .accessibilityLabel(model.halted ? "Stopped" : "Stop everything")
                    .help(model.halted ? "Stopped. Resume to go on." : "Stops speech, tools and jobs. Also Esc twice.")
                    .overlay(alignment: .bottom) {
                        if hints && !model.halted {
                            Keycap("esc ×2").scaleEffect(0.85).offset(y: 22).accessibilityHidden(true)
                        }
                    }
        }
    }

    private var stateText: String { Display.badge(model.stateLabel) }

    private var cameraTitle: String {
        switch model.camera {
        case .on: "Stop camera"
        case .starting: "Opening camera…"
        case .off: "Camera"
        }
    }
}

/// A capsule-shaped button with a hairline ring, for Interrupt.
private struct PillButtonStyle: ButtonStyle {
    var trailing: CGFloat = 7

    func makeBody(configuration: Configuration) -> some View {
        PillButton(configuration: configuration, trailing: trailing)
    }

    private struct PillButton: View {
        let configuration: Configuration
        let trailing: CGFloat
        @Environment(\.isEnabled) private var isEnabled

        var body: some View {
            configuration.label
                .font(Typeface.bodyStrong).foregroundStyle(Palette.text).lineLimit(1).fixedSize()
                .padding(.leading, 14).padding(.trailing, trailing)
                .frame(height: 34)
                .background(Palette.surface, in: Capsule())
                .overlay(Capsule().strokeBorder(Palette.hairline, lineWidth: 1))
                .contentShape(Capsule())
                .opacity(isEnabled ? (configuration.isPressed ? 0.75 : 1) : 0.4)
        }
    }
}

/// A microphone, drawn in strokes.
private struct MicGlyph: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path()
        let w = rect.width, h = rect.height
        path.addRoundedRect(in: CGRect(x: rect.minX + w * 0.28, y: rect.minY, width: w * 0.44, height: h * 0.6), cornerSize: CGSize(width: w * 0.22, height: w * 0.22))
        path.move(to: CGPoint(x: rect.minX, y: rect.minY + h * 0.42))
        path.addQuadCurve(to: CGPoint(x: rect.maxX, y: rect.minY + h * 0.42), control: CGPoint(x: rect.midX, y: rect.minY + h * 1.08))
        path.move(to: CGPoint(x: rect.midX, y: rect.minY + h * 0.78))
        path.addLine(to: CGPoint(x: rect.midX, y: rect.maxY))
        return path
    }
}

/// A window with an arrow out of it, for sharing.
private struct ShareGlyph: Shape {
    func path(in rect: CGRect) -> Path {
        var path = WindowGlyph().path(in: rect)
        path.move(to: CGPoint(x: rect.midX, y: rect.maxY - rect.height * 0.14))
        path.addLine(to: CGPoint(x: rect.midX, y: rect.minY + rect.height * 0.5))
        path.move(to: CGPoint(x: rect.midX - rect.width * 0.16, y: rect.minY + rect.height * 0.64))
        path.addLine(to: CGPoint(x: rect.midX, y: rect.minY + rect.height * 0.5))
        path.addLine(to: CGPoint(x: rect.midX + rect.width * 0.16, y: rect.minY + rect.height * 0.64))
        return path
    }
}

/// The link and media numbers, for checking a session, away from the everyday views.
public struct DiagnosticsView: View {
    let model: SessionModel

    public init(model: SessionModel) { self.model = model }

    public var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Diagnostics").sectionLabel()
            VStack(alignment: .leading, spacing: 8) {
                ForEach(rows, id: \.0) { row in
                    HStack(alignment: .firstTextBaseline) {
                        Text(row.0).font(Typeface.body).foregroundStyle(Palette.secondary).frame(width: 130, alignment: .leading)
                        Text(row.1).font(.system(size: 13, design: .monospaced)).foregroundStyle(Palette.text).textSelection(.enabled)
                    }
                }
            }
            .padding(14)
            .frame(maxWidth: .infinity, alignment: .leading)
            .card(radius: Radius.insetCard)
            Text("The brain's own log: ~/Library/Logs/Jarvis/brain.log").font(Typeface.small).foregroundStyle(Palette.secondary).textSelection(.enabled)
        }
        .padding(24)
        .frame(minWidth: 480, alignment: .topLeading)
        .background(Palette.background)
        .foregroundStyle(Palette.text)
    }

    private var rows: [(String, String)] {
        guard let welcome = model.welcome, model.connected else { return [("Link", "not connected")] }
        let stats = model.stats
        return [
            ("Voice provider", "\(welcome.provider) \(welcome.model)"),
            ("Round trip", stats.rttMs.map { "\(Int($0)) ms" } ?? "-"),
            ("Playback", "\(stats.bufferedMs) ms buffered, \(stats.underruns) underruns"),
            ("Audio rates", "mic \(welcome.audio.inRate) Hz, voice \(welcome.audio.outRate) Hz"),
            ("Window", model.share.isOn ? "up to \(model.pace.screenFps) fps, \(stats.screenFrames) frames sent" : "not shared"),
            ("Camera", model.camera.isOn ? "up to \(model.pace.cameraFps) fps, \(stats.cameraFrames) frames sent" : "off"),
        ]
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
