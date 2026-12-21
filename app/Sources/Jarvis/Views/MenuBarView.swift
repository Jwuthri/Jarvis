import JarvisCore
import JarvisUI
import SwiftUI

/// The menu-bar item: the state at a glance, and the actions that matter from any app.
struct MenuBarView: View {
    let controller: AppController
    let model: SessionModel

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
        Button("Console") { controller.toggleConsole() }
        Button("Transcript") { controller.showTranscript() }
        Button("Quit Jarvis") { NSApp.terminate(nil) }
    }
}

struct MenuBarLabel: View {
    let controller: AppController
    let model: SessionModel
    @Environment(\.openWindow) private var openWindow
    @Environment(\.openSettings) private var openSettings

    var body: some View {
        Image(systemName: symbol)
            .onAppear {
                // SwiftUI keeps the menu-bar label alive for the app's life, so the panels open the
                // transcript and settings windows through it.
                let open = openWindow
                let settings = openSettings
                controller.openTranscriptWindow = { open(id: "main") }
                controller.openSettingsWindow = { settings() }
            }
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

/// The settings window: the provider keys, and what the brain is started with. How far Jarvis may reach
/// and where its voice plays are in the console under the capsule.
struct SettingsView: View {
    let keys: KeysModel
    let controller: AppController

    var body: some View {
        let settings = BrainSettings.load(defaults: UserDefaults.standard.dictionaryRepresentation(), infoPlist: Bundle.main.infoDictionary ?? [:])
        VStack(alignment: .leading, spacing: 20) {
            KeysView(keys: keys, controller: controller)
            VStack(alignment: .leading, spacing: 10) {
                Text("My brain").sectionLabel()
                VStack(alignment: .leading, spacing: 8) {
                    row("Voice provider", settings.backend)
                    row("Repository", settings.repository ?? "found next to the app")
                    row("Extra brain options", settings.extraArguments.isEmpty ? "none" : settings.extraArguments.joined(separator: " "))
                    row("Apps", settings.control.title)
                    row("My voice plays on", settings.echo.title)
                }
                .padding(14)
                .card(radius: Radius.insetCard)
                Text("Click the capsule under the menu bar to change how I use your apps and where my voice plays. "
                    + "Providers and models will be chosen here; for now: defaults write \(BrainSettings.defaultsDomain) \(BrainSettings.backendKey) fake, then restart Jarvis.")
                    .font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(24)
        .frame(width: 760)
        .background(Palette.background)
        .foregroundStyle(Palette.text)
        .onAppear { keys.refresh() }
    }

    private func row(_ title: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(title).font(Typeface.body).foregroundStyle(Palette.secondary).frame(width: 160, alignment: .leading)
            Text(value).font(Typeface.body).textSelection(.enabled)
        }
    }
}
