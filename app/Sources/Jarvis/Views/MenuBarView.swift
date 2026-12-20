import JarvisCore
import SwiftUI

/// The menu-bar item: the state at a glance, and the actions that matter from any app.
struct MenuBarView: View {
    let controller: AppController
    let model: SessionModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        Text(Display.badge(model.stateLabel))
        Divider()
        Button(model.liveRequested ? "End session" : "Start") {
            Task { model.liveRequested ? await model.stop() : await model.start() }
        }
        .disabled(model.starting || (!model.liveRequested && !model.connected))
        Button("STOP (\(StopHotKey.description))") { model.halt(reason: "menu bar") }
        if model.showsResume, model.brainLive != "capped" { Button("Resume") { model.resume() } }
        Divider()
        Button("Show Jarvis") {
            openWindow(id: "main")
            NSApp.activate()
        }
        Button("Quit Jarvis") { NSApp.terminate(nil) }
    }
}

struct MenuBarLabel: View {
    let model: SessionModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        Image(systemName: symbol)
            // A new job opens the window so its steps can be watched. Not for a job that uses the mouse
            // and keyboard: the window would cover the app it works in.
            .onChange(of: model.job?.id) {
                if let job = model.job, !job.isControl { openWindow(id: "main") }
            }
    }

    private var symbol: String {
        switch model.stateLabel {
        case "halted": "stop.circle"
        case "listening", "hearing": "waveform.circle.fill"
        case "speaking", "thinking": "waveform.circle"
        case "offline": "exclamationmark.circle"
        default: "circle.dashed"
        }
    }
}

/// The settings window: the provider keys now, and the place for the settings screen (provider and model
/// per role, access, limits). Until that exists the brain's other options come from defaults values, as
/// the README explains.
struct SettingsView: View {
    let keys: KeysModel
    let controller: AppController
    @AppStorage(BrainSettings.driveControlKey) private var driveControl = false

    var body: some View {
        let settings = BrainSettings.load(defaults: UserDefaults.standard.dictionaryRepresentation(), infoPlist: Bundle.main.infoDictionary ?? [:])
        VStack(alignment: .leading, spacing: 16) {
            KeysView(keys: keys, controller: controller)
            Divider()
            VStack(alignment: .leading, spacing: 4) {
                Toggle("Let Jarvis use the mouse and keyboard", isOn: $driveControl)
                    .onChange(of: driveControl) { controller.restartBrain() }
                Text("Jarvis can then open apps and click and type in them while you watch; you still click Allow for each job. "
                    + "Give Jarvis Screen Recording and Accessibility access in System Settings > Privacy & Security. "
                    + "Changing this restarts the brain.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Divider()
            Form {
                LabeledContent("Voice provider (backend)", value: settings.backend)
                LabeledContent("Repository", value: settings.repository ?? "found next to the app")
                LabeledContent("Extra brain options", value: settings.extraArguments.isEmpty ? "none" : settings.extraArguments.joined(separator: " "))
            }
            Text("Providers and models will be chosen here. For now: defaults write \(BrainSettings.defaultsDomain) \(BrainSettings.backendKey) fake, then restart Jarvis.")
                .font(.caption).foregroundStyle(.secondary)
        }
        .padding()
        .frame(width: 720)
        .onAppear { keys.refresh() }
    }
}
