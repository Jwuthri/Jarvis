import JarvisCore
import SwiftUI

/// Activity takes precedence over usage. Keep the active job and its stop button near the top
/// even in a short window, with the history and optional diagnostics out of the reading column.
struct SessionDetails: View {
    let model: SessionModel
    let commands: AppCommands
    let ui: UIState
    let now: Double

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text(model.controlRunning ? "Live activity" : "Session details").font(Typeface.cardTitle)
                Spacer()
                IconAction("Diagnostics", symbol: "waveform.path.ecg") { commands.showDiagnostics() }
            }
            .frame(height: 72).padding(.horizontal, Metrics.sidebarPadding)
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        if let job = model.job, let reading = ScopeReading.reading(model) {
                            ControlActivity(reading: reading, model: model, job: job, now: now).id(job.id)
                        } else if let job = model.job, job.isLive {
                            JobNote(job: job, model: model, ui: ui, now: now).id(job.id)
                        }
                        if !model.approvals.isEmpty { ApprovalsNote(model: model) }
                        if model.camera.isOn {
                            CameraPreview(session: commands.cameraSession)
                                .frame(height: (Metrics.boardCardColumn - 2 * Metrics.sidebarPadding) * 9 / 16)
                                .clipShape(RoundedRectangle(cornerRadius: Radius.insetCard))
                        }
                        details
                        Hairline()
                        MeterBlock(model: model)
                        let history = model.feedJobs.reversed().filter(\.isEnded)
                        if !history.isEmpty {
                            Text("Recent jobs").sectionLabel()
                            ForEach(history, id: \.id) { job in
                                JobNote(job: job, model: model, ui: ui, now: now)
                            }
                        }
                        Hairline()
                        shortcuts
                    }
                    .padding(.horizontal, Metrics.sidebarPadding).padding(.bottom, 24)
                }
                .onChange(of: model.runningJobId) {
                    if let id = model.runningJobId { proxy.scrollTo(id, anchor: .top) }
                }
            }
        }
        .frame(width: Metrics.boardCardColumn)
        .background(Palette.sidebar)
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: 16) {
            if model.connected, let welcome = model.welcome {
                detail("cpu", "Model", welcome.model)
                detail("waveform", "Voice", welcome.voice == "none" ? "Test voice" : welcome.voice)
            }
            detail("mic", "Microphone", model.liveRequested ? (model.halted ? "Paused" : "On") : "Off",
                   active: model.liveRequested && !model.halted)
            let available = model.welcome?.caps.onDemand == true
            detail("rectangle.on.rectangle", "Screen", model.shareTitle ?? (available ? "On request" : "Not shared"), active: model.share.isOn)
            detail("video", "Camera", model.camera.isOn ? "On" : "Off", active: model.camera.isOn)
        }
        .padding(.vertical, 4)
    }

    private func detail(_ symbol: String, _ label: String, _ value: String, active: Bool = false) -> some View {
        HStack(spacing: 10) {
            Image(systemName: symbol).frame(width: 18).foregroundStyle(active ? Palette.done : Palette.secondary)
            Text(label).fixedSize()
            Spacer(minLength: 4)
            Text(value).foregroundStyle(active ? Palette.done : Palette.secondary)
                .lineLimit(1).truncationMode(.middle).help(value)
        }
        .font(Typeface.body)
        .accessibilityElement(children: .combine)
    }

    private var shortcuts: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Shortcuts").sectionLabel()
            if model.talkShortcutAvailable { shortcut("Talk from any app", "⌃", "⌥", "⌘", "J") }
            if model.stopShortcutAvailable { shortcut("Stop from any app", "⌃", "⌥", "⌘", ".") }
            shortcut("Interrupt or wake", "space")
            shortcut("Stop everything", "esc", "esc")
            shortcut("New chat", "⌘", "N")
            shortcut("Find in conversation", "⌘", "F")
            shortcut("Settings", "⌘", ",")
        }
    }

    private func shortcut(_ label: String, _ keys: String...) -> some View {
        HStack(spacing: 4) {
            Text(label).font(Typeface.body).foregroundStyle(Palette.secondary)
            Spacer()
            ForEach(keys.indices, id: \.self) { Keycap(keys[$0]) }
        }
        .accessibilityElement(children: .combine)
    }
}
