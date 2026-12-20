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
        if model.canInterrupt { Button("Interrupt Jarvis") { model.interrupt() } }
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

/// The settings window: the provider keys, how Jarvis may use this Mac, where its voice plays, and the
/// place for the settings screen (provider and model per role, access, limits). Until that exists the
/// brain's other options come from defaults values, as the README explains.
struct SettingsView: View {
    let keys: KeysModel
    let controller: AppController
    @AppStorage(BrainSettings.controlKey) private var control: ControlChoice = .off
    @AppStorage(BrainSettings.echoKey) private var echo: EchoChoice = .speakers

    var body: some View {
        let settings = BrainSettings.load(defaults: UserDefaults.standard.dictionaryRepresentation(), infoPlist: Bundle.main.infoDictionary ?? [:])
        // A change restarts the brain, which would end the job that uses the mouse and keyboard.
        let locked = controller.model.controlRunning
        VStack(alignment: .leading, spacing: 16) {
            KeysView(keys: keys, controller: controller)
            Divider()
            VStack(alignment: .leading, spacing: 4) {
                Picker("Let Jarvis use apps on this Mac", selection: $control) {
                    ForEach(ControlChoice.allCases) { Text($0.title).tag($0) }
                }
                .pickerStyle(.radioGroup)
                .disabled(locked)
                .onChange(of: control) { controller.restartBrain() }
                Text("In the background, Jarvis works in one app with its own purple cursor while you keep using yours; the first job in each app asks, "
                    + "and you can allow that app for the session. With your mouse and keyboard, Jarvis moves the real pointer and every job asks. "
                    + "Both need Screen Recording and Accessibility for Jarvis in System Settings > Privacy & Security. "
                    + (locked ? "Not while a job uses this Mac: stop it first." : "Changing this restarts the brain."))
                    .font(.caption).foregroundStyle(.secondary)
            }
            VStack(alignment: .leading, spacing: 4) {
                Picker("Jarvis's voice plays on", selection: $echo) {
                    ForEach(EchoChoice.allCases) { Text($0.title).tag($0) }
                }
                .pickerStyle(.radioGroup)
                .disabled(locked)
                .onChange(of: echo) { controller.restartBrain() }
                Text("On speakers the microphone also hears Jarvis. The first choice lets you talk over Jarvis while it ignores its own echo; "
                    + "if Jarvis still cuts itself off, take the second, where it does not listen while it talks (press Esc to interrupt it). "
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
