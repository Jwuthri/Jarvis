import AVFoundation
import JarvisCore
import SwiftUI

// A plain placeholder interface. Every view only reads the session model and calls its actions, so a
// new design can replace these files without touching the engine or the model.

struct MainView: View {
    let controller: AppController
    let model: SessionModel
    let ui: UIState

    var body: some View {
        VStack(spacing: 0) {
            HeaderBar(controller: controller, model: model, ui: ui)
            Divider()
            if let notice = model.notice { NoticeBanner(text: notice, model: model, controller: controller) }
            if let banner = model.controlBanner { Banner(text: banner, tint: .red) }
            if !model.approvals.isEmpty { ApprovalsBar(model: model) }
            if !model.confirms.isEmpty || !model.questions.isEmpty { CardsView(model: model, ui: ui) }
            TranscriptView(model: model)
            ToolStatusLine(model: model)
            if let job = model.job { JobPanel(job: job, model: model, ui: ui) }
            if model.camera.isOn { CameraPreview(session: controller.cameraSession.session).frame(height: 120) }
            if model.memory.open { MemoryPanel(model: model, ui: ui) }
            Divider()
            TextInputBar(model: model, ui: ui)
            StatsLine(model: model)
        }
    }
}

struct HeaderBar: View {
    let controller: AppController
    let model: SessionModel
    let ui: UIState

    var body: some View {
        HStack(spacing: 8) {
            Circle().fill(model.micActive ? Color.green : Color.secondary.opacity(0.3)).frame(width: 10, height: 10)
                .help("Microphone audio is being sent")
            Text(Display.badge(model.stateLabel)).font(.headline).monospaced()
            Spacer()
            if let usage = model.usage {
                let view = Display.usage(usage)
                Text(view.text).font(.caption).foregroundStyle(view.level == .over ? .red : view.level == .warn ? .orange : .secondary)
            }
        }
        .padding(.horizontal).padding(.top, 10)
        HStack(spacing: 8) {
            Button(model.liveRequested ? "End session" : model.starting ? "Starting..." : "Start") {
                Task { model.liveRequested ? await model.stop() : await model.start() }
            }
            .disabled(model.starting || (!model.liveRequested && !model.connected))
            Button(shareTitle) {
                Task { model.share.isOn ? model.stopSharing() : await model.startSharing() }
            }
            .disabled(model.share == .starting || (!model.share.isOn && !model.canStartSource))
            Button(cameraTitle) {
                Task { model.camera.isOn ? model.stopCamera() : await model.startCamera() }
            }
            .disabled(model.camera == .starting || (!model.camera.isOn && !model.canStartSource))
            if model.showsWake { Button("Wake") { model.wake(reason: "click") } }
            Button(model.memory.open ? "Hide memory" : "Memory") { model.toggleMemory() }
            Spacer()
            if case .stopped = model.brainProcess {
                Button("Restart brain") { controller.restartBrain() }
            } else if case .failed = model.link {
                Button("Reconnect") { controller.reconnect() }
            }
            if model.showsResume {
                Button("Resume") {
                    if model.brainLive == "capped" { ui.askCap = true } else { model.resume() }
                }
            }
            if model.canInterrupt {
                Button("Interrupt") { model.interrupt() }
                    .help("Cuts what Jarvis is saying, as talking over it does. Also Space.")
            }
            Button("STOP") { model.halt(reason: "stop button") }
                .tint(.red).buttonStyle(.borderedProminent)
                .help("Stops speech, tools and jobs. Also Esc twice, or \(StopHotKey.description) from any app.")
        }
        .padding(.horizontal).padding(.vertical, 8)
        .confirmationDialog(Display.capQuestion(model.usage), isPresented: ui.binding(\.askCap)) {
            Button("Resume and allow more") { model.resume() }
            Button("Cancel", role: .cancel) {}
        }
        if case .on(let label) = model.share { Chip(text: "SHARING: \(label)") }
    }

    private var shareTitle: String {
        switch model.share {
        case .on: "Stop sharing"
        case .starting: "Choosing..."
        case .off: "Share window"
        }
    }

    private var cameraTitle: String {
        switch model.camera {
        case .on: "Stop camera"
        case .starting: "Opening camera..."
        case .off: "Camera"
        }
    }
}

struct Chip: View {
    let text: String
    var body: some View {
        Text(text).font(.caption.bold()).padding(.horizontal, 8).padding(.vertical, 3)
            .background(Color.red.opacity(0.15), in: Capsule()).padding(.bottom, 6)
    }
}

struct Banner: View {
    let text: String
    let tint: Color
    var body: some View {
        Text(text).frame(maxWidth: .infinity, alignment: .leading).padding(10).background(tint.opacity(0.15))
    }
}

/// The approvals in force. The brain takes them back per access level, so each level has one button.
struct ApprovalsBar: View {
    let model: SessionModel

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(ApprovalGroup.groups(model.approvals)) { group in
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 2) {
                        ForEach(group.lines, id: \.self) { Text("Allowed without asking: \($0)").font(.callout) }
                    }
                    Spacer()
                    Button(group.takeBackLabel) { model.revokeApprovals(access: group.access) }
                        .disabled(!model.connected)
                }
            }
        }
        .padding(10).background(Color.purple.opacity(0.12))
    }
}

struct NoticeBanner: View {
    let text: String
    let model: SessionModel
    let controller: AppController

    var body: some View {
        HStack(alignment: .top) {
            Text(text).textSelection(.enabled)
            Spacer()
            Button("Dismiss") { model.clearNotice() }
        }
        .padding(10).background(Color.orange.opacity(0.15))
    }
}

struct CardsView: View {
    let model: SessionModel
    let ui: UIState

    var body: some View {
        TimelineView(.periodic(from: .now, by: 0.5)) { context in
            let now = context.date.timeIntervalSince1970
            VStack(spacing: 6) {
                ForEach(model.confirms) { card in ConfirmCardView(card: card, now: now, model: model) }
                ForEach(model.questions) { card in QuestionCardView(card: card, model: model, ui: ui) }
            }
            .padding(8)
        }
    }
}

struct ConfirmCardView: View {
    let card: ConfirmCard
    let now: Double
    let model: SessionModel

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let title = card.title { Text(title).font(.headline) }
            Text(card.question).textSelection(.enabled)
            HStack {
                Text(card.status(now: now)).font(.caption).foregroundStyle(.secondary)
                Spacer()
                // Buttons never take the focus by themselves, so a key press meant for something else
                // cannot answer the card.
                Button("Deny") { model.answerConfirm(card.id, yes: false, via: "click") }
                    .disabled(card.answer != nil || !model.connected)
                    .focusable(false)
                Button(card.allowLabel) { model.answerConfirm(card.id, yes: true, via: "click") }
                    .disabled(card.answer != nil || !model.connected || now < card.armedAt)
                    .focusable(false)
                if card.offersSession {
                    Button("Allow for this session") { model.answerConfirm(card.id, yes: true, via: "click", forSession: true) }
                        .disabled(card.answer != nil || !model.connected || now < card.armedAt)
                        .focusable(false)
                }
            }
        }
        .padding(10)
        .background((card.isControl ? Color.red : Color.blue).opacity(0.1), in: RoundedRectangle(cornerRadius: 8))
    }
}

struct QuestionCardView: View {
    let card: QuestionCard
    let model: SessionModel
    let ui: UIState

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("The job asks: \(card.text)")
            HStack {
                TextField("Your answer", text: ui.answer(card.id)).onSubmit(send)
                Button("Send", action: send).disabled(card.answered || ui.answers[card.id, default: ""].isEmpty || !model.connected)
            }
        }
        .padding(10).background(Color.purple.opacity(0.1), in: RoundedRectangle(cornerRadius: 8))
    }

    private func send() { model.answerQuestion(card.id, text: ui.answers[card.id, default: ""]) }
}

struct TranscriptView: View {
    let model: SessionModel

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 6) {
                    ForEach(model.transcript) { line in TranscriptRow(line: line).id(line.id) }
                }
                .padding()
            }
            .onChange(of: model.transcript.last) { _, last in
                if let last { proxy.scrollTo(last.id, anchor: .bottom) }
            }
        }
    }
}

struct TranscriptRow: View {
    let line: TranscriptLine

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(line.who).font(.caption.bold()).foregroundStyle(.secondary).frame(width: 80, alignment: .trailing)
            Group {
                if line.cut {
                    Text(line.text) + Text(line.text.isEmpty ? "(interrupted)" : " (interrupted)").foregroundColor(.secondary)
                } else if line.speaking {
                    Text(line.text).foregroundColor(.secondary) + Text(" (speaking)").foregroundColor(.secondary)
                } else if line.noWords {
                    Text("(no words heard)").foregroundColor(.secondary)
                } else {
                    Text(line.text)
                }
            }
            .textSelection(.enabled)
            .opacity(line.final || line.speaking ? 1 : 0.7)
        }
    }
}

struct ToolStatusLine: View {
    let model: SessionModel

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { context in
            if let status = model.toolStatus(now: context.date.timeIntervalSince1970) {
                Text(status.text).font(.callout).foregroundStyle(status.isNotice ? .orange : .secondary)
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal).padding(.bottom, 4)
            }
        }
    }
}

struct JobPanel: View {
    let job: JobView
    let model: SessionModel
    let ui: UIState

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { context in
            VStack(alignment: .leading, spacing: 4) {
                HStack {
                    Text(job.stateText).font(.headline)
                    Text(job.accessText).font(.caption).padding(.horizontal, 6)
                        .background(Color.secondary.opacity(0.15), in: Capsule())
                    if let approval = job.approvalText {
                        Text(approval).font(.caption).padding(.horizontal, 6)
                            .background(Color.purple.opacity(0.15), in: Capsule())
                    }
                    Spacer()
                    Text(meta(now: context.date.timeIntervalSince1970)).font(.caption).foregroundStyle(.secondary)
                }
                Text(job.goal).textSelection(.enabled)
                if !job.notes.isEmpty {
                    // Every step as it arrives, newest kept in view.
                    ScrollViewReader { reader in
                        ScrollView {
                            VStack(alignment: .leading, spacing: 2) {
                                ForEach(Array(job.notes.enumerated()), id: \.offset) { index, note in
                                    Text("• \(note)").font(.caption.monospaced()).foregroundStyle(.secondary)
                                        .textSelection(.enabled).id(index)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(maxHeight: 160)
                        .onAppear { reader.scrollTo(job.notes.count - 1, anchor: .bottom) }
                        .onChange(of: job.notes.count) { reader.scrollTo(job.notes.count - 1, anchor: .bottom) }
                    }
                }
                if let result = job.result, !result.isEmpty { Text(result).textSelection(.enabled) }
                if let undone = job.undoneText { Text(undone).font(.caption) }
                HStack {
                    if job.state == .running {
                        Button(job.stopping ? "Stopping..." : "Stop job") { model.stopJob() }
                            .disabled(job.stopping || !model.connected)
                    }
                    if job.showsUndo {
                        Button(job.undoing ? "Undoing..." : "Undo changes") { ui.askUndo = true }
                            .disabled(job.undoing || !model.connected)
                    }
                    if job.isEnded {
                        Spacer()
                        Button("Dismiss") { model.dismissJob() }
                    }
                }
            }
            .padding(10)
            .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
            .padding(.horizontal)
        }
        .confirmationDialog(
            "Undo the changes of \(job.id)? Its folders go back to how they were before the job started. What is there now is kept next to each folder as a copy.",
            isPresented: ui.binding(\.askUndo)
        ) {
            Button("Undo changes") { model.undoJob() }
            Button("Cancel", role: .cancel) {}
        }
    }

    private func meta(now: Double) -> String {
        let seconds = Int(job.elapsed(now: now))
        var parts = [job.id, String(format: "%d:%02d", seconds / 60, seconds % 60)]
        if let cost = job.costUsd { parts.append(String(format: "est. $%.2f", cost)) }
        return parts.joined(separator: " · ")
    }
}

struct MemoryPanel: View {
    let model: SessionModel
    let ui: UIState

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(model.memory.status(connected: model.connected)).font(.caption).foregroundStyle(.secondary)
            ForEach(model.memory.items ?? []) { item in
                HStack {
                    Text(item.text).textSelection(.enabled)
                    Spacer()
                    Text(Display.created(item.created)).font(.caption).foregroundStyle(.secondary)
                    let deleting = model.memory.deleting.contains(item.id)
                    Button(deleting ? "Deleting..." : "Delete") { ui.memoryToDelete = item }
                        .disabled(deleting || !model.connected)
                }
            }
        }
        .padding(10)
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

struct TextInputBar: View {
    let model: SessionModel
    let ui: UIState

    var body: some View {
        HStack {
            TextField("Type to Jarvis", text: ui.binding(\.typed)).onSubmit(send).disabled(!model.canType)
            Button("Send", action: send).disabled(!model.canType || ui.typed.trimmingCharacters(in: .whitespaces).isEmpty)
        }
        .padding(.horizontal).padding(.top, 8)
    }

    private func send() {
        if model.sendText(ui.typed) { ui.typed = "" }
    }
}

struct StatsLine: View {
    let model: SessionModel

    var body: some View {
        Text(text).font(.caption2).monospaced().foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal).padding(.vertical, 6)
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
