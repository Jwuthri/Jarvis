import AppKit
import JarvisCore
import JarvisUI
import os
import SwiftUI

/// Wires the platform parts (brain process, socket, audio, panels, windows, camera, shortcut) to the
/// session model. The model holds the logic; this class only carries out what it asks.
@MainActor
final class AppController: SessionEffects, AppCommands {
    let model = SessionModel(effects: nil)
    let levels = LiveLevels()
    let ui = UIState()
    /// The choices of the agreement letter while it is open.
    let agreement = AgreementDraft()
    /// Apple's speech model and permission, for the voice on this Mac.
    let speechSetup = SpeechSetupModel()
    /// The camera session, for the preview.
    var cameraSession: AVCaptureSession? { camera.session }
    /// Open the main and settings windows; set by the menu-bar item, which SwiftUI keeps alive
    /// for the app's life.
    var openMainWindow: (() -> Void)?
    var openSettingsWindow: (() -> Void)?
    var openAgreementWindow: (() -> Void)?
    var openDiagnosticsWindow: (() -> Void)?

    private let links = Locked<BrainLink?>(nil)
    private var hub: MediaHub!
    private var brain: BrainProcess!
    private var audio: VoiceAudio!
    /// Stands in for the audio devices when the practice option is on.
    private var practice: PracticeDevices?
    private var share: WindowShare!
    private var camera: CameraCapture!
    private var hotKey: StopHotKey!
    private var launchVoicePending = false
    private let overlay = CursorOverlay()
    private var panels: SurfacePanels!
    private var levelTimer: Timer?
    private var address: BrainAddress?
    private var ticker: Timer?
    private var keyMonitor: Any?
    private var lastEscape = 0.0
    private var micLightOff: DispatchWorkItem?
    let updater = Updater()
    let openRouter = OpenRouterList()
    private var restarting = false
    /// A model choice that waited for its key: applied when the restarted brain sends its settings.
    private var pendingChoice: ModelChoice?
    /// The panels' options, read once when the app starts.
    private let surfaceOptions = SurfaceOptions.load(.standard)
    /// A session without audio devices (PracticeAudio), read once when the app starts.
    private let practiceAudio = PracticeAudio.enabled(.standard)
    private let log = Logger(subsystem: BrainSettings.defaultsDomain, category: "app")

    init() {
        let links = self.links
        let owner = Owner()
        hub = MediaHub(callbacks: MediaHub.Callbacks(
            playback: { playback in links.with { $0 }?.send(.playback(playback)) },
            stats: { underruns, bufferedMs in
                DispatchQueue.main.async { MainActor.assumeIsolated {
                    owner.controller?.model.stats.underruns = underruns
                    owner.controller?.model.stats.bufferedMs = bufferedMs
                } }
            },
            frameQueued: { kind in
                DispatchQueue.main.async { MainActor.assumeIsolated {
                    if kind == .screen { owner.controller?.model.stats.screenFrames += 1 } else { owner.controller?.model.stats.cameraFrames += 1 }
                } }
            },
            micActive: {
                DispatchQueue.main.async { MainActor.assumeIsolated { owner.controller?.pulseMicLight() } }
            },
            frameFailed: { kind, message in
                DispatchQueue.main.async { MainActor.assumeIsolated {
                    if kind == .screen { owner.controller?.model.shareFailed(message) } else { owner.controller?.model.cameraFailed(message) }
                } }
            }
        ))
        owner.controller = self
        brain = BrainProcess { [weak self] event in self?.brainEvent(event) }
        audio = VoiceAudio(hub: hub)
        audio.onFailure = { [weak self] message in
            guard let self else { return }
            self.model.showNotice(message)
            Task { await self.model.stop() }
        }
        if practiceAudio { practice = PracticeDevices(hub: hub) }
        share = WindowShare(hub: hub)
        share.onEnded = { [weak self] error in
            guard let self else { return }
            if let error { self.model.shareFailed(error) } else { self.model.stopSharing() }
        }
        share.onPaused = { [weak self] app in self?.model.sharePaused(app) }
        camera = CameraCapture(hub: hub)
        camera.onEnded = { [weak self] message in self?.model.cameraFailed(message) }
        hotKey = StopHotKey(
            stop: { [weak self] in self?.model.halt(reason: "stop shortcut") },
            talk: { [weak self] in
                guard let self, !self.restarting else { return }
                Task { await self.model.talkShortcut() }
            }
        )
        model.attach(self)
        model.shareMode = ShareKind.saved(in: .standard)
        panels = SurfacePanels(model: model, levels: levels, commands: self, ui: ui, inCaptures: surfaceOptions.panelsInCaptures)
    }

    // MARK: - App life

    func launch() {
        Self.migrateSettings(UserDefaults.standard)
        ui.permissionMode = BrainSettings.load(defaults: UserDefaults.standard.dictionaryRepresentation(),
                                              infoPlist: Bundle.main.infoDictionary ?? [:]).permissionMode
        NSApp.appearance = NSAppearance(named: .darkAqua)
        // Compile the orb's shader now rather than when the main window first opens.
        OrbView.prepare()
        panels.show()
        if surfaceOptions.consoleAtLaunch { panels.openConsole(from: "launch (\(SurfaceOptions.consoleAtLaunchKey))") }
        hotKey.register()
        model.talkShortcutAvailable = hotKey.talkAvailable
        model.stopShortcutAvailable = hotKey.stopAvailable
        launchVoicePending = UserDefaults.standard.bool(forKey: AgreementDraft.listenOnLaunchKey) && !practiceAudio
        installKeyMonitor()
        ticker = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.model.tick() }
        }
        brain.start(manual: true)
    }

    /// Quit: end the live run, close the socket and the devices, stop the brain.
    func shutdown() async {
        ticker?.invalidate()
        levelTimer?.invalidate()
        overlay.hide()
        panels.hide()
        launchVoicePending = false
        hotKey.unregister()
        await model.stop()
        closeLink()
        await brain.stop(quitting: true)
    }

    /// The last resort when the app is terminated without the orderly path.
    func shutdownNow() {
        closeLink()
        brain.stopNow()
    }

    /// The old on/off switch for the mouse and keyboard becomes the control choice, once.
    private static func migrateSettings(_ defaults: UserDefaults) {
        guard let control = BrainSettings.migratedControl(defaults: defaults.dictionaryRepresentation()) else { return }
        defaults.set(control.rawValue, forKey: BrainSettings.controlKey)
        defaults.removeObject(forKey: BrainSettings.legacyDriveControlKey)
    }

    /// Start the brain again after it stopped (the user's click).
    func restartBrain() { restartBrain(then: nil) }

    /// Start the brain again, then apply ``choice``.
    func restartBrain(then choice: ModelChoice?) {
        pendingChoice = choice
        guard !restarting else { return }
        restarting = true
        Task {
            closeLink()
            await brain.stop()
            brain.start(manual: true)
            restarting = false
        }
    }

    /// Open a new socket to the running brain after the link gave up (the user's click).
    func reconnect() {
        guard let address else {
            restartBrain()
            return
        }
        // The same brain: resume its session rather than end it.
        connect(to: address, sessionId: links.with { $0?.sessionId })
    }

    // MARK: - Brain and link

    private func brainEvent(_ event: BrainProcess.Event) {
        switch event {
        case .starting:
            model.brainProcessChanged(.starting)
        case .ready(let address):
            self.address = address
            model.brainProcessChanged(.running)
            connect(to: address, sessionId: nil)
        case .restarting(let delay, let reason):
            dropLink()
            model.brainProcessChanged(.restarting(inSeconds: delay, reason: reason))
            model.linkChanged(.connecting)
        case .stopped(let reason):
            dropLink()
            model.brainProcessChanged(.stopped(reason))
            model.linkChanged(.failed("The brain is not running: \(reason)"))
        }
    }

    private func connect(to address: BrainAddress, sessionId: String?) {
        closeLink()
        let link = BrainLink(address: address, sessionId: sessionId, voice: hub, handlers: BrainLink.Handlers(
            status: { [weak self] status, welcome in
                guard let self else { return }
                self.model.linkChanged(status, welcome: welcome)
                // Consume only the first welcome of a launch, never a reconnect or a settings restart.
                if status == .open, let welcome, self.launchVoicePending {
                    self.launchVoicePending = false
                    guard !self.restarting, !welcome.resumed, !self.model.halted else { return }
                    Task { await self.model.startOnLaunch() }
                }
            },
            message: { [weak self] message in self?.receive(message) },
            lost: { [weak self] in self?.model.socketLost() },
            rtt: { [weak self] ms in self?.model.stats.rttMs = ms }
        ))
        links.with { $0 = link }
        hub.link.with { $0 = link }
        link.start()
    }

    private func receive(_ message: BrainMessage) {
        // Settings changed in the brain ("Use", a preset) hold for the next start too, and the open form shows them.
        if case .settings(let settings) = message, !restarting, BrainSettings.remember(settings.status, in: .standard) {
            agreement.backend = settings.status.roles["voice"]?.provider.flatMap(VoiceBackend.init(rawValue:)) ?? agreement.backend
            agreement.offline = settings.status.offline ?? agreement.offline
        }
        model.receive(message)
        if case .historyResult = message, let saved = model.history.selection {
            model.history.cancel()
            if model.canSwitchChat && !restarting {
                switchChat(restoring: saved)
            } else {
                model.showNotice("Finish the current action before switching chats.")
            }
        }
        if case .error(let error) = message, error.code == "voice_unavailable", model.liveRequested {
            // The brain rejected live.start. Release the mic and make Start available for a retry.
            model.showNotice(error.message)
            Task { await model.stop() }
        }
        if case .settings = message, !restarting, let choice = pendingChoice {
            pendingChoice = nil
            choose(choice)
        }
    }

    /// A choice in Settings > Models. One that needs a key Jarvis does not have asks for it first, and changes nothing until then.
    func choose(_ choice: ModelChoice) {
        if let provider = model.missingKey(for: choice) {
            ui.keyEntry = KeyEntry(provider: provider, choice: choice)
            return
        }
        // Every job asks first from the next start too ("Before every job").
        if case .preset(let id) = choice, LocalModel.presetApproval(id, in: model.settingsMessage?.raw) == "each" {
            savePermissionMode(.safe)
            agreement.ask = .each
            UserDefaults.standard.set(AskChoice.each.rawValue, forKey: BrainSettings.askKey)
        }
        model.choose(choice)
    }

    /// The brain went away: forget the socket and tell the model.
    private func dropLink() {
        address = nil
        guard links.with({ $0 }) != nil else { return }
        closeLink()
        model.socketLost()
    }

    private func closeLink() {
        let old = links.with { link -> BrainLink? in
            defer { link = nil }
            return link
        }
        hub.link.with { $0 = nil }
        old?.close()
    }

    // MARK: - SessionEffects

    func send(_ message: ClientMessage) -> Bool { links.with { $0 }?.send(message) ?? false }
    func silenceVoice() { hub.silence() }
    func gateChanged(_ gate: LiveGate) { hub.gateChanged(gate) }
    func paceChanged(_ pace: CapturePace) { hub.paceChanged(pace) }
    func dropFrames(_ kind: FrameKind) { hub.dropFrames(kind) }
    func dropSnapshot(id: UInt16) -> Bool { hub.dropSnapshot(id: id) }
    func dropSnapshots() -> [UInt16] { hub.dropSnapshots() }
    func enqueueSnapshot(id: UInt16, image: Data) { hub.enqueueSnapshot(id: id, image: image) }
    func forceScreenFrame() { hub.forceScreenFrame() }

    func takeSnapshot(id: UInt16, ticket: SnapshotTicket) {
        Task {
            let result: Result<Data, Error>
            do {
                result = .success(try await share.snapshot())
            } catch {
                log.error("snapshot \(id) failed: \(error.localizedDescription, privacy: .public)")
                result = .failure(error)
            }
            model.snapshotTaken(id: id, ticket: ticket, result: result)
        }
    }

    func startAudio() async throws {
        if let practice { practice.start() } else { try await audio.start() }
        startLevels()
    }

    func stopAudio() async {
        if let practice { practice.stop() } else { audio.stop() }
        levelTimer?.invalidate()
        levelTimer = nil
        levels.reset()
    }

    /// Sample the audio levels for the capsule's waveform and the orb while audio runs.
    private func startLevels() {
        levelTimer?.invalidate()
        levelTimer = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                let (mic, voice) = self.hub.levels()
                self.levels.update(micRMS: mic, voiceRMS: voice)
            }
        }
    }
    func openShare(_ target: ShareTarget) async throws -> ShareInfo? { try await share.open(target) }
    func shareDisplays() -> [ShareDisplay] { WindowShare.displays() }
    func closeShare() { share.close() }
    func openCamera() async throws -> String { try await camera.open() }
    func closeCamera() { camera.close() }
    func cursorChanged(_ cursor: JarvisCursor?) { overlay.show(cursor) }

    /// Start a session, as the board's orb does.
    func startSession() {
        Task { await model.start() }
    }

    /// Open the main window, the one that opens at launch, after it was closed. It
    /// opens without bringing Jarvis to the front while a control job runs.
    func showMainWindow() {
        panels.closeConsole(because: "the main window opens")
        openMainWindow?()
        if !model.controlRunning { NSApp.activate() }
    }

    // MARK: - AppCommands

    func newChat(temporary: Bool) { switchChat(temporary: temporary) }

    private func switchChat(restoring chat: SavedChat? = nil, temporary: Bool = false) {
        guard !restarting, model.canSwitchChat else { return }
        restarting = true
        panels.closeConsole(because: "new chat")
        model.linkChanged(.connecting)
        closeLink()
        ui.clearChat()
        Task {
            await model.stop()
            model.clearChat(restoring: chat, temporary: temporary)
            await brain.stop()
            brain.start(manual: true)
            restarting = false
        }
    }

    private func savePermissionMode(_ mode: PermissionMode) {
        UserDefaults.standard.set(mode.rawValue, forKey: BrainSettings.permissionModeKey)
        agreement.permissionMode = mode
        ui.permissionMode = mode
    }

    func changePermissionMode(_ mode: PermissionMode) {
        guard !restarting, model.canChangePermissionMode, mode != ui.permissionMode else { return }
        savePermissionMode(mode)
        // Keep this chat, its draft and any STOP, including one spoken to the old brain.
        if model.brainHalted && !model.haltRequested { model.halt(reason: "stay stopped") }
        model.linkChanged(.connecting)
        dropLink()
        restartBrain()
    }

    func showSettings() {
        panels.closeConsole(because: "Settings opens")
        openSettingsWindow?()
        if !model.controlRunning { NSApp.activate() }
    }

    func showKey(_ provider: String) {
        ui.keyEntry = KeyEntry(provider: provider)
        showSettings()
    }

    /// The user agreed to the letter: keep its choices, and restart the brain when they changed.
    func agree() {
        let current = BrainSettings.load(defaults: UserDefaults.standard.dictionaryRepresentation(), infoPlist: Bundle.main.infoDictionary ?? [:])
        let restart = agreement.save(to: .standard, current: current)
        model.shareMode = agreement.shareMode
        ui.permissionMode = agreement.permissionMode
        if restart { restartBrain() }
    }

    /// Show the letter at the first launch, before anything else is asked.
    func showAgreementIfNew() {
        guard !UserDefaults.standard.bool(forKey: BrainSettings.agreedKey) else { return }
        openAgreementWindow?()
        NSApp.activate()
    }

    func showDiagnostics() {
        panels.closeConsole(because: "Diagnostics opens")
        openDiagnosticsWindow?()
        if !model.controlRunning { NSApp.activate() }
    }

    /// The capsule's button opens and closes the console.
    func toggleConsole() { toggleConsole(from: "capsule") }
    /// A job's question is answered in the console.
    func openConsole() { panels.openConsole(from: "a question") }
    func closeConsole() { panels.closeConsole(because: "asked by a view") }
    /// Opens or closes the console; `source` names what asked, for the log.
    func toggleConsole(from source: String) { panels.toggleConsole(from: source) }

    // MARK: - Keys and lights

    /// Esc closes the console; twice within a second it is STOP. Space, unless a text field has the focus, cuts the reply Jarvis is
    /// speaking and wakes Jarvis from standby, as in the web page. A local monitor sees only keys typed
    /// into Jarvis's own windows.
    private func installKeyMonitor() {
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            let keyCode = event.keyCode
            let isRepeat = event.isARepeat
            let consumed = MainActor.assumeIsolated { self?.handleKey(keyCode, isRepeat: isRepeat) ?? false }
            return consumed ? nil : event
        }
    }

    /// True when the key was used and must not reach the window.
    private func handleKey(_ keyCode: UInt16, isRepeat: Bool) -> Bool {
        guard !isRepeat else { return false }
        switch keyCode {
        case 53:  // Escape: once closes the console, twice within a second is STOP.
            let closed = panels.consoleIsOpen
            if closed { panels.closeConsoleByEscape() }
            let now = ProcessInfo.processInfo.systemUptime
            if now - lastEscape <= SurfacePanels.escapeWindow {
                lastEscape = 0
                model.halt(reason: "escape twice")
                return true
            }
            lastEscape = now
            return closed
        case 49 where !(NSApp.keyWindow?.firstResponder is NSText):  // Space
            if model.canInterrupt {
                model.interrupt()
                return true
            }
            guard model.showsWake else { return false }
            model.wake(reason: "space")
            return true
        default:
            return false
        }
    }

    private func pulseMicLight() {
        model.micActive = true
        micLightOff?.cancel()
        let off = DispatchWorkItem { [weak self] in MainActor.assumeIsolated { self?.model.micActive = false } }
        micLightOff = off
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2, execute: off)
    }
}

import AVFoundation

/// A weak reference to the controller that the media callbacks carry; read only on the main thread.
private final class Owner: @unchecked Sendable {
    weak var controller: AppController?
}
