import AVFoundation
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
        Button("Jarvis") { controller.showMainWindow() }
        Button("Console") { controller.toggleConsole(from: "menu bar") }
        Button("Transcript") { controller.showTranscript() }
        Button("Diagnostics") { controller.showDiagnostics() }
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
                // main, transcript and settings windows through it.
                let open = openWindow
                let settings = openSettings
                controller.openMainWindow = { open(id: "main") }
                controller.openTranscriptWindow = { open(id: "transcript") }
                controller.openSettingsWindow = { settings() }
                controller.openAgreementWindow = { open(id: "agreement") }
                controller.openDiagnosticsWindow = { open(id: "diagnostics") }
                controller.showAgreementIfNew()
            }
            // A new job opens the transcript window so its steps can be watched. Not for a job that uses
            // the mouse and keyboard: the window would cover the app it works in.
            .onChange(of: model.job?.id) {
                if let job = model.job, !job.isControl { openWindow(id: "transcript") }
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

/// The settings form with live permission and key states, as the first-launch window and as Settings.
struct AgreementScreen: View {
    let controller: AppController
    let keys: KeysModel
    let done: () -> Void

    var body: some View {
        let model = controller.model
        let current = BrainSettings.load(defaults: UserDefaults.standard.dictionaryRepresentation(), infoPlist: Bundle.main.infoDictionary ?? [:])
        let language = model.brainStatus?.language ?? Locale.current.identifier(.bcp47)
        // Scrolls, so every part stays reachable at any window height.
        ScrollView { TimelineView(.periodic(from: .now, by: 2)) { _ in
            AgreementView(
                draft: controller.agreement, senses: Senses.current(), keys: keys.rows,
                reportedDayCap: model.usage?.capDayUsd, locked: model.job?.isLive == true,
                status: model.brainStatus, changed: controller.agreement.differs(from: current),
                speech: controller.speechSetup.setup,
                speechAction: { controller.speechSetup.perform($0, language: language) },
                openSense: { NSWorkspace.shared.open($0.settingsURL) },
                manageKeys: { controller.ui.showKeys = true },
                agree: {
                    controller.agree()
                    done()
                },
                dryRunFirst: {
                    controller.agreement.control = .dryRun
                    controller.agree()
                    done()
                }
            )
        } }
        .background(Palette.background)
        .background(ResizableWindow())
        .frame(minWidth: 560, idealWidth: 720, minHeight: 520, idealHeight: 820)
        .sheet(isPresented: Binding(get: { controller.ui.showKeys }, set: { controller.ui.showKeys = $0 })) {
            VStack(alignment: .trailing, spacing: 16) {
                KeysView(keys: keys, controller: controller)
                Button("Done") { controller.ui.showKeys = false }.buttonStyle(JarvisButtonStyle(.primary))
            }
            .padding(24)
            .frame(width: 760)
            .background(Palette.background)
            .jarvisRoot()
        }
        .task(id: language) { await controller.speechSetup.refresh(language: language) }
        .onAppear {
            keys.refresh()
            controller.agreement.reload(BrainSettings.load(defaults: UserDefaults.standard.dictionaryRepresentation(), infoPlist: Bundle.main.infoDictionary ?? [:]))
        }
    }
}

/// The macOS permissions of Jarvis's three senses. Reading them never asks the user.
enum Senses {
    static func current() -> [Sense] {
        let hear: Sense.State = switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: .allowed
        case .notDetermined: .notAsked
        default: .off
        }
        return [
            Sense(title: "Hear", permission: "Microphone", state: hear, settingsURL: page("Privacy_Microphone")),
            Sense(title: "See", permission: "Screen Recording", state: CGPreflightScreenCaptureAccess() ? .allowed : .off, settingsURL: page("Privacy_ScreenCapture")),
            Sense(title: "Act", permission: "Accessibility", state: AXIsProcessTrusted() ? .allowed : .off, settingsURL: page("Privacy_Accessibility")),
        ]
    }

    private static func page(_ anchor: String) -> URL {
        URL(string: "x-apple.systempreferences:com.apple.preference.security?\(anchor)")!
    }
}

/// Makes the window that holds it resizable. SwiftUI's Settings window is fixed-size on its own.
private struct ResizableWindow: NSViewRepresentable {
    func makeNSView(context: Context) -> NSView { NSView() }

    func updateNSView(_ view: NSView, context: Context) {
        DispatchQueue.main.async { view.window?.styleMask.insert(.resizable) }
    }
}
