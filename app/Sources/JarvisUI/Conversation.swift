import AVFoundation
import JarvisCore
import SwiftUI
import UniformTypeIdentifiers

struct NoticeLine: View {
    let text: String
    let dismiss: () -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Text(text).font(Typeface.body).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
            Button("Dismiss", action: dismiss).buttonStyle(JarvisButtonStyle(.secondary, height: 28))
        }
        .padding(14).card(radius: Radius.insetCard)
    }
}

/// One slim line for what a running control job means (the capsule and the scope show it too).
struct QuietLine: View {
    let text: String

    var body: some View {
        HStack(spacing: 8) {
            Circle().fill(Palette.accent).frame(width: 6, height: 6)
            Text(text).font(Typeface.small).foregroundStyle(Palette.secondary).lineLimit(2)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// One button per access level to revoke the approvals in force.
struct ApprovalsNote: View {
    let model: SessionModel

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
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

struct Conversation: View {
    let model: SessionModel
    let ui: UIState
    @State private var selecting = false

    var body: some View {
        if let panel = model.insight {
            InsightView(panel: panel)
        }
        if ui.finder.open { FindBar(finder: ui.finder) }
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    TranscriptText(lines: model.transcript, finder: ui.finder, selecting: $selecting, preview: { ui.preview = $0 })
                        .frame(maxWidth: .infinity, alignment: .leading)
                    Color.clear.frame(height: 18).id("end")
                }
                .padding(.top, 24)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .onChange(of: model.transcript.last, initial: true) {
                if !selecting && !ui.finder.open { proxy.scrollTo("end", anchor: .bottom) }
            }
            .onChange(of: ui.finder.open) {
                if !ui.finder.open && !selecting { proxy.scrollTo("end", anchor: .bottom) }
            }
        }
    }
}

/// Live steps and results remain available while searching the conversation.
struct JobNote: View {
    let job: JobView
    let model: SessionModel
    let ui: UIState
    let now: Double

    var body: some View {
        let current = model.job?.id == job.id
        VStack(alignment: .leading, spacing: 10) {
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
        .padding(14).card(radius: Radius.insetCard)
        .help(model.transcript.first(where: { $0.id == model.jobAnchors[job.id] })?.text ?? job.goal)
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

struct Cards: View {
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
        .frame(maxWidth: .infinity, alignment: .leading).padding(.bottom, 8)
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

struct MemoryPanel: View {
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
        .padding(14).card(radius: Radius.insetCard).padding(.bottom, 8)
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

struct TypeLine: View {
    let model: SessionModel
    let ui: UIState
    let suggestions: Bool
    @FocusState private var focused: Bool

    private var placeholder: String {
        if ui.picture != nil { return "Ask about this image (optional)" }
        if model.controlRunning { return "Speak to Jarvis or stop the job to type" }
        if model.canType { return "Message Jarvis" }
        if model.showsResume { return "Resume to send a message" }
        if model.liveRequested || model.starting { return "Waiting for the session…" }
        return "Draft a message"
    }

    var body: some View {
        VStack(spacing: 16) {
            if let picture = ui.picture {
                PictureDraft(ui: ui, data: picture)
            } else if suggestions && ui.loadingPicture == nil {
                HStack(spacing: 10) {
                    suggestion("Plan my day", "calendar", "Help me plan my day. Ask me about my priorities first.")
                    suggestion("Brainstorm", "lightbulb", "Help me brainstorm ideas for ")
                    suggestion("Draft an email", "envelope", "Help me draft an email about ")
                }
                .disabled(!ui.typed.isEmpty)
            }
            HStack(spacing: 10) {
                if ui.loadingPicture != nil {
                    ProgressView().controlSize(.small).frame(width: 20)
                    IconAction("Cancel attachment", symbol: "xmark") { ui.loadingPicture = nil }
                } else {
                    IconAction("Attach an image", symbol: "paperclip") { choosePicture() }
                        .disabled(model.controlRunning)
                }
                TextField(placeholder, text: ui.binding(\.typed))
                    .textFieldStyle(.plain).font(.system(size: 15))
                    .focused($focused).onSubmit(send)
                    .accessibilityLabel("Message Jarvis")
                if (!ui.typed.isEmpty || ui.picture != nil) && !model.canType {
                    Text(model.controlRunning ? "Finish app control to send" : model.showsResume ? "Resume to send" : model.liveRequested || model.starting ? "Waiting…" : "Start to send")
                        .font(Typeface.small).foregroundStyle(Palette.secondary)
                }
                let enabled = model.canType && ui.loadingPicture == nil && (ui.picture != nil || !ui.typed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                RoundIconButton(label: "Send message", size: 34, fill: enabled ? Palette.accent : Palette.raised, action: send) {
                    Image(systemName: "arrow.up").font(.system(size: 16, weight: .bold))
                        .foregroundStyle(enabled ? Palette.background : Palette.secondary)
                }
                .disabled(!enabled)
            }
            .padding(.horizontal, 10).frame(height: 56)
            .background(Palette.surface, in: RoundedRectangle(cornerRadius: 17, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 17, style: .continuous)
                .strokeBorder(focused ? Palette.accent.opacity(0.8) : Palette.boundary, lineWidth: 1))
        }
        .onDrop(of: [.image], isTargeted: nil) { loadPicture($0) }
        .onPasteCommand(of: [.image]) { _ = loadPicture($0) }
    }

    private func choosePicture() {
        guard !model.controlRunning else { return }
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.image]
        panel.allowsMultipleSelection = false
        panel.prompt = "Attach"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        let ticket = UUID()
        ui.loadingPicture = ticket
        prepare(ticket) { ChatPictures.read(url) }
    }

    private func loadPicture(_ providers: [NSItemProvider]) -> Bool {
        guard !model.controlRunning, let provider = providers.first(where: { $0.hasItemConformingToTypeIdentifier(UTType.image.identifier) }) else { return false }
        let ticket = UUID()
        ui.loadingPicture = ticket
        provider.loadDataRepresentation(forTypeIdentifier: UTType.image.identifier) { data, _ in
            Task { @MainActor in prepare(ticket) { data } }
        }
        return true
    }

    private func prepare(_ ticket: UUID, read: @escaping @Sendable () -> Data?) {
        guard ui.loadingPicture == ticket else { return }
        Task {
            let data = await Task.detached(priority: .userInitiated) { read().flatMap(ChatPictures.prepare) }.value
            guard ticket == ui.loadingPicture else { return }
            ui.loadingPicture = nil
            guard let data else {
                model.showNotice("Could not open that picture. Choose an image under 32 MB.")
                return
            }
            ui.picture = data
            focused = true
        }
    }

    private func suggestion(_ title: String, _ symbol: String, _ text: String) -> some View {
        Button {
            guard ui.typed.isEmpty else { return }
            ui.typed = text
            focused = true
        } label: {
            HStack(spacing: 7) {
                Image(systemName: symbol).foregroundStyle(Palette.accent)
                Text(title)
            }
        }
        .buttonStyle(JarvisButtonStyle(.secondary, height: 32, compact: true))
        .help("Insert a draft without sending it")
    }

    private func send() {
        guard ui.loadingPicture == nil else { return }
        if model.sendText(ui.typed, image: ui.picture) {
            ui.typed = ""
            ui.picture = nil
        }
    }
}

struct BoardBar: View {
    let model: SessionModel
    let ui: UIState
    let commands: AppCommands

    var body: some View {
        HStack(spacing: 8) {
            ShareChip(model: model)
            Button { Task { model.camera.isOn ? model.stopCamera() : await model.startCamera() } } label: {
                Image(systemName: model.camera.isOn ? "video.fill" : "video")
                    .foregroundStyle(model.camera.isOn ? Palette.done : Palette.text)
            }
            .buttonStyle(JarvisButtonStyle(.secondary, compact: true))
            .disabled(model.camera == .starting || (!model.camera.isOn && !model.canStartSource))
            .help(cameraTitle).accessibilityLabel(cameraTitle)
            Button { model.toggleMemory() } label: { Image(systemName: "brain.head.profile") }
                .buttonStyle(JarvisButtonStyle(.secondary, compact: true)).help("Memory").accessibilityLabel("Memory")
                .popover(isPresented: Binding(get: { model.memory.open }, set: { if $0 != model.memory.open { model.toggleMemory() } }), arrowEdge: .top) {
                    ScrollView { MemoryPanel(model: model, ui: ui) }.frame(width: 440, height: 300).background(Palette.surface)
                }
            PermissionModeMenu(mode: ui.permissionMode) { commands.changePermissionMode($0) }
                .disabled(!model.canChangePermissionMode)
                .help(model.canChangePermissionMode ? ui.permissionMode.help :
                      model.connected ? "Finish the current action to change permission mode." : "Waiting for Jarvis to connect.")
            Spacer(minLength: 4)
            if model.liveRequested {
                Button("End session") { Task { await model.stop() } }
                    .buttonStyle(JarvisButtonStyle(.secondary, compact: true))
                    .help("Close the microphone, camera and screen share")
            }
            ViewThatFits(in: .horizontal) {
                stop(hint: true)
                stop(hint: false)
            }
        }
    }

    private func stop(hint: Bool) -> some View {
        Button { model.halt(reason: "stop button") } label: { StopLabel(hint: hint && !model.halted) }
            .buttonStyle(JarvisButtonStyle(model.halted || !hasWork ? .secondary : .stop, compact: true))
            .foregroundStyle(hasWork ? Palette.text : Palette.warning)
            .disabled(model.halted)
            .accessibilityLabel(model.halted ? "Stopped" : "Stop everything")
            .help(model.halted ? "Stopped. Resume to go on." : "Stop speech, tools and jobs (Esc twice)")
    }

    private var hasWork: Bool { model.starting || model.liveRequested || model.job?.isLive == true || !model.confirms.isEmpty }

    private var cameraTitle: String {
        switch model.camera {
        case .on: "Stop camera"
        case .starting: "Opening camera…"
        case .off: "Start camera"
        }
    }
}

private struct PermissionModeMenu: View {
    let mode: PermissionMode
    let change: @MainActor (PermissionMode) -> Void

    var body: some View {
        let color = mode == .auto ? Palette.accent : Palette.done
        let shape = RoundedRectangle(cornerRadius: Radius.button, style: .continuous)
        Menu {
            Picker("Permission mode", selection: Binding(get: { mode }, set: { change($0) })) {
                Text("Auto — Act without asking").tag(PermissionMode.auto)
                Text("Safe — Ask for approval").tag(PermissionMode.safe)
            }
            .pickerStyle(.inline)
        } label: {
            HStack(spacing: 6) {
                Image(systemName: mode == .auto ? "bolt.fill" : "checkmark.shield.fill")
                Text(mode.title).font(Typeface.bodyStrong)
                Image(systemName: "chevron.down").font(.system(size: 10, weight: .semibold))
            }
            .foregroundStyle(color)
            .padding(.horizontal, 12).frame(height: Metrics.buttonHeight)
            .background(color.opacity(0.13), in: shape)
            .overlay(shape.strokeBorder(color.opacity(0.32)))
            .contentShape(shape)
        }
        .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).fixedSize()
        .accessibilityLabel("Permission mode")
        .accessibilityValue(mode.title)
    }
}

/// What is shared as a chip beside the microphone. Off, a click opens a menu of two choices, the default
/// share mode first: the whole screen (one item per display when there are several) or one window (the
/// system's picker). On, it names what is shared ("Notes window", "Whole screen"), and a click stops sharing.
struct ShareChip: View {
    let model: SessionModel

    var body: some View {
        switch model.share {
        case .on:
            Button { model.stopSharing() } label: { chip(model.shareTitle ?? "Sharing", on: true) }
                .buttonStyle(.plain).focusable(false)
                .help(help)
                .accessibilityLabel("Sharing: \(model.shareTitle ?? ""). Stop sharing")
                .contextMenu {
                    ForEach(model.shareChoices, id: \.title) { choice in
                        Button(choice.title) { Task { model.stopSharing(); await model.startSharing(choice.target) } }.disabled(!model.canStartSource)
                    }
                }
        case .starting:
            chip("Choosing…", on: false).opacity(0.6)
        case .off:
            Menu {
                ForEach(model.shareChoices, id: \.title) { choice in
                    Button(choice.title) { Task { await model.startSharing(choice.target) } }
                }
            } label: {
                chip(model.welcome?.caps.onDemand == true ? "Share live" : "Share", on: false)
            }
            .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).fixedSize().focusable(false)
            .disabled(!model.canStartSource)
            .help(model.canStartSource ? "Keep sending a window or display while you work" : "Not while a job uses your apps or no session runs")
        }
    }

    private var help: String {
        if let app = model.sharePausedFor {
            return "Paused while \(app) is in front: Jarvis sees nothing until another app is in front. Click to stop sharing."
        }
        return model.shareKind == .screen
            ? "Jarvis sees your whole screen, without Jarvis itself and apps like password managers and terminals. Click to stop sharing."
            : "Jarvis sees this window. Click to stop sharing it."
    }

    private func chip(_ text: String, on: Bool) -> some View {
        HStack(spacing: 7) {
            ShareGlyph().stroke(style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round)).frame(width: 15, height: 13)
            Text(text).font(Typeface.smallStrong).lineLimit(1).truncationMode(.middle)
        }
        .foregroundStyle(on ? Palette.background : Palette.text)
        .frame(maxWidth: on ? 150 : nil)
        .padding(.horizontal, 13).frame(height: Metrics.buttonHeight)
        .background(on ? Palette.accent : Palette.chip, in: RoundedRectangle(cornerRadius: Radius.button))
        .contentShape(RoundedRectangle(cornerRadius: Radius.button))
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
        layer.videoGravity = .resizeAspectFill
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

private struct InsightView: View {
    let panel: InsightPanel
    @State private var expanded = true
    @State private var descending = false
    @State private var filter = ""

    private var indices: [Int] {
        let visible = panel.rows.indices.filter {
            filter.isEmpty || panel.rows[$0].joined(separator: " ").localizedCaseInsensitiveContains(filter)
        }
        guard descending else { return visible }
        return visible.sorted {
            if panel.kind == "chart" {
                return (Double(panel.rows[$0][1]) ?? 0) > (Double(panel.rows[$1][1]) ?? 0)
            }
            return panel.rows[$0][0].localizedStandardCompare(panel.rows[$1][0]) == .orderedAscending
        }
    }

    var body: some View {
        DisclosureGroup(isExpanded: $expanded) {
            HStack {
                TextField("Filter rows", text: $filter)
                Button(descending ? "Original order" : panel.kind == "chart" ? "Largest first" : "Sort A–Z") {
                    descending.toggle()
                }
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    if indices.isEmpty { Text("No matching rows").foregroundStyle(.secondary) }
                    ForEach(indices, id: \.self) { index in
                        let row = panel.rows[index]
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(alignment: .firstTextBaseline) {
                                Text("\(index + 1)").foregroundStyle(.secondary).monospacedDigit()
                                Text(verbatim: row[0]).font(Typeface.smallStrong)
                                Spacer()
                                Text(verbatim: row[1]).textSelection(.enabled).monospacedDigit()
                            }
                            if panel.kind == "chart" {
                                let peak = panel.rows.compactMap { Double($0[1]).map { abs($0) } }.max() ?? 0
                                let value = Double(row[1]) ?? 0
                                ProgressView(value: peak == 0 ? 0 : abs(value) / peak)
                                    .tint(value < 0 ? Color.orange : Palette.accent)
                            }
                        }
                    }
                }
            }.frame(maxHeight: 190)
        } label: {
            Text(verbatim: panel.title).font(Typeface.smallStrong)
        }
        .padding(12).card(radius: Radius.insetCard)
        .onChange(of: panel) {
            expanded = true
            descending = false
            filter = ""
        }
    }
}
