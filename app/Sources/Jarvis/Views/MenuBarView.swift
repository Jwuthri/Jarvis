import AVFoundation
import JarvisCore
import JarvisUI
import SwiftUI

/// The menu-bar menu. Everything about a session (start, interrupt, stop, diagnostics) is in the main window; STOP also has its shortcut.
struct MenuBarView: View {
    let controller: AppController

    var body: some View {
        Button("Jarvis") { controller.showMainWindow() }
        Button(controller.ui.capsuleClosed ? "Show Top Bar" : "Hide Top Bar") { controller.ui.capsuleClosed.toggle() }
        Button("Settings…") { controller.showSettings() }
        Button(controller.updater.title) { Task { await controller.updater.look(offline: controller.model.brainStatus?.offline == true) } }
            .disabled(controller.updater.state != .idle)
        Button("Quit") { NSApp.terminate(nil) }
    }
}

struct MenuBarLabel: View {
    let controller: AppController
    let model: SessionModel
    @Environment(\.openWindow) private var openWindow
    @Environment(\.openSettings) private var openSettings

    var body: some View {
        Image(nsImage: Self.orb(strength: strength))
            .accessibilityLabel("Jarvis: \(model.stateLabel)")
            .onAppear {
                // SwiftUI keeps the menu-bar label alive for the app's life, so the panels open the
                // main and settings windows through it.
                let open = openWindow
                let settings = openSettings
                controller.openMainWindow = { open(id: "main") }
                controller.openSettingsWindow = { settings() }
                controller.openAgreementWindow = { open(id: "agreement") }
                controller.openDiagnosticsWindow = { open(id: "diagnostics") }
                controller.showAgreementIfNew()
            }
            // A new job opens the main window so its steps can be watched. Not for a job that uses
            // the mouse and keyboard: the window would cover the app it works in.
            .onChange(of: model.job?.id) {
                if let job = model.job, !job.isControl { openWindow(id: "main") }
            }
    }

    /// How bright the orb is: full while Jarvis is live, softer at rest, faint when stopped or offline.
    private var strength: CGFloat {
        switch model.stateLabel {
        case "listening", "hearing", "speaking", "thinking": 1
        case "halted", "offline": 0.4
        default: 0.75
        }
    }

    /// The app icon's orb, drawn small for the menu bar: the same body gradient as `Support/AppIcon.svg`
    /// and its highlight. In colour, so not a template image.
    static func orb(strength: CGFloat) -> NSImage {
        let image = NSImage(size: NSSize(width: 18, height: 18), flipped: false) { rect in
            let ball = rect.insetBy(dx: 1.5, dy: 1.5)
            let colors: [NSColor] = [0x6C98FF, 0x2852F5, 0x0E176A, 0x04072A].map { (hex: Int) -> NSColor in
                let red = CGFloat((hex >> 16) & 0xFF) / 255
                let green = CGFloat((hex >> 8) & 0xFF) / 255
                let blue = CGFloat(hex & 0xFF) / 255
                return NSColor(srgbRed: red, green: green, blue: blue, alpha: strength)
            }
            NSGradient(colors: colors, atLocations: [0, 0.38, 0.78, 1], colorSpace: .sRGB)?
                .draw(in: NSBezierPath(ovalIn: ball), relativeCenterPosition: NSPoint(x: -0.28, y: 0.4))
            let shine = NSRect(x: ball.minX + ball.width * 0.22, y: ball.minY + ball.height * 0.58, width: ball.width * 0.32, height: ball.height * 0.2)
            NSColor.white.withAlphaComponent(0.75 * strength).setFill()
            NSBezierPath(ovalIn: shine).fill()
            return true
        }
        image.isTemplate = false
        return image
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
        TimelineView(.periodic(from: .now, by: 2)) { _ in
            AgreementView(
                draft: controller.agreement, senses: Senses.current(), keys: keys.rows,
                reportedDayCap: model.usage?.capDayUsd, locked: model.job?.isLive == true,
                status: model.brainStatus, changed: controller.agreement.differs(from: current),
                speech: controller.speechSetup.setup,
                speechAction: { controller.speechSetup.perform($0, language: language) },
                openSense: { Senses.request($0) },
                manageKeys: { controller.ui.showKeys = true },
                addKey: { controller.ui.keyEntry = KeyEntry(provider: $0) },
                agree: {
                    controller.agree()
                    done()
                },
                dryRunFirst: {
                    controller.agreement.control = .dryRun
                    controller.agree()
                    done()
                },
                localModels: model.brainStatus.flatMap { status in
                    ModelsSection(
                        status: status, downloads: model.downloads, confirm: model.settingsConfirm, note: model.settingsNote,
                        enabled: model.job?.isLive != true, openRouter: controller.openRouter
                    ) { action in
                        switch action {
                        case .download(let id): model.downloadModel(id)
                        case .cancelDownload(let id): model.cancelDownload(id)
                        case .use(let local, let part): model.useModel(local, for: part)
                        case .choose(let choice): controller.choose(choice)
                        case .voiceName(let name): model.useVoice(name)
                        case .addKey(let provider): controller.ui.keyEntry = KeyEntry(provider: provider)
                        case .confirm: model.confirmSettings()
                        case .cancel: model.cancelSettings()
                        }
                    }
                }
            )
        }
        .background(Palette.background)
        .background(ResizableWindow())
        .frame(minWidth: 760, idealWidth: 860, minHeight: 520, idealHeight: 680)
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
        .sheet(item: Binding(get: { controller.ui.keyEntry }, set: { controller.ui.keyEntry = $0 })) {
            KeyEntryView(entry: $0, keys: keys, controller: controller)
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
    private static let screenRecording = page("Privacy_ScreenCapture")

    /// Only an explicit click on Allow can prompt. Ask from this running app so macOS
    /// registers the correct signature, even when a previous build had the same name.
    @MainActor static func request(_ sense: Sense) {
        if sense.settingsURL == screenRecording, CGRequestScreenCaptureAccess() { return }
        NSWorkspace.shared.open(sense.settingsURL)
    }

    static func current() -> [Sense] {
        let hear: Sense.State = switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: .allowed
        case .notDetermined: .notAsked
        default: .off
        }
        return [
            Sense(title: "Hear", permission: "Microphone", state: hear, settingsURL: page("Privacy_Microphone")),
            Sense(title: "See", permission: "Screen Recording", state: CGPreflightScreenCaptureAccess() ? .allowed : .off, settingsURL: screenRecording),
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
