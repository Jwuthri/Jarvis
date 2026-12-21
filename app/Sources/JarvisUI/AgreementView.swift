import JarvisCore
import Observation
import SwiftUI

/// The settings while they are being chosen. They are written to the defaults, and the brain
/// restarted, only when the user agrees.
@MainActor
@Observable
public final class AgreementDraft {
    public var backend: VoiceBackend = .openai
    public var echo: EchoChoice = .speakers
    public var control: ControlChoice = .off
    public var ask: AskChoice = .session
    public var route: RouteChoice = .auto
    public var memory = true
    /// nil leaves the cap to the brain's settings file; 0 is no cap.
    public var dayCap: Double?
    /// Offline mode: every model on this Mac, and the brain refuses other connections.
    public var offline = false
    /// The default share mode; the app's own choice, so changing it never restarts the brain.
    public var shareMode: ShareKind = .screen

    public init() {}

    /// Start again from what the brain is started with now.
    public func reload(_ settings: BrainSettings, defaults: UserDefaults = .standard) {
        backend = VoiceBackend(rawValue: settings.backend) ?? .openai
        echo = settings.echo
        control = settings.control
        ask = settings.ask
        route = settings.route
        memory = settings.memory
        dayCap = settings.dayCap
        offline = settings.offline
        shareMode = ShareKind.saved(in: defaults)
    }

    /// Write the choices; true when the brain must restart to use them.
    public func save(to defaults: UserDefaults, current: BrainSettings) -> Bool {
        defaults.set(backend.rawValue, forKey: BrainSettings.backendKey)
        defaults.set(echo.rawValue, forKey: BrainSettings.echoKey)
        defaults.set(control.rawValue, forKey: BrainSettings.controlKey)
        defaults.set(ask.rawValue, forKey: BrainSettings.askKey)
        defaults.set(route.rawValue, forKey: BrainSettings.routeKey)
        defaults.set(memory, forKey: BrainSettings.memoryKey)
        if let dayCap { defaults.set(dayCap, forKey: BrainSettings.dayCapKey) } else { defaults.removeObject(forKey: BrainSettings.dayCapKey) }
        defaults.set(offline, forKey: BrainSettings.offlineKey)
        defaults.set(shareMode.rawValue, forKey: ShareKind.defaultsKey)
        defaults.set(true, forKey: BrainSettings.agreedKey)
        return differs(from: current)
    }

    public func differs(from settings: BrainSettings) -> Bool {
        backend.rawValue != settings.backend || echo != settings.echo || control != settings.control
            || ask != settings.ask || route != settings.route || memory != settings.memory || dayCap != settings.dayCap || offline != settings.offline
    }
}

/// One of Jarvis's three senses and its macOS permission.
public struct Sense: Identifiable, Sendable, Equatable {
    public enum State: Sendable, Equatable { case allowed, notAsked, off }

    public let title: String
    public let permission: String
    public let state: State
    /// The System Settings page for it.
    public let settingsURL: URL

    public var id: String { title }

    public init(title: String, permission: String, state: State, settingsURL: URL) {
        self.title = title
        self.permission = permission
        self.state = state
        self.settingsURL = settingsURL
    }
}

/// A provider key and whether the Keychain holds it.
public struct KeyRow: Identifiable, Sendable, Equatable {
    public let label: String
    public let status: String
    public let ready: Bool

    public var id: String { label }

    public init(label: String, status: String, ready: Bool) {
        self.label = label
        self.status = status
        self.ready = ready
    }
}

/// Settings, and the first-run welcome: a plain form in sections. Each row is a label, a standard
/// control and at most one line of help.
public struct AgreementView: View {
    let draft: AgreementDraft
    let senses: [Sense]
    let keys: [KeyRow]
    /// The brain's daily cap as it reported it, for the "From settings file" choice.
    let reportedDayCap: Double?
    let locked: Bool
    /// The brain's last report, and whether the form's choices differ from what it runs now.
    let status: BrainStatus?
    let changed: Bool
    /// Apple's speech model and permission, for the voice on this Mac; nil where they do not apply.
    let speech: SpeechSetup?
    let speechAction: (SpeechSetup.Action) -> Void
    let openSense: (Sense) -> Void
    let manageKeys: () -> Void
    let agree: () -> Void
    let dryRunFirst: () -> Void
    /// The models of this Mac to download and use; nil before the brain sends its list.
    let localModels: LocalModelsSection?
    /// "What leaves your Mac" starts collapsed.
    @State private var showLeaves: Bool

    public init(
        draft: AgreementDraft, senses: [Sense], keys: [KeyRow], reportedDayCap: Double?, locked: Bool,
        status: BrainStatus?, changed: Bool, speech: SpeechSetup?, speechAction: @escaping (SpeechSetup.Action) -> Void,
        openSense: @escaping (Sense) -> Void, manageKeys: @escaping () -> Void, agree: @escaping () -> Void, dryRunFirst: @escaping () -> Void,
        showLeaves: Bool = false, localModels: LocalModelsSection? = nil
    ) {
        self.draft = draft
        self.senses = senses
        self.keys = keys
        self.reportedDayCap = reportedDayCap
        self.locked = locked
        self.status = status
        self.changed = changed
        self.speech = speech
        self.speechAction = speechAction
        self.openSense = openSense
        self.manageKeys = manageKeys
        self.agree = agree
        self.dryRunFirst = dryRunFirst
        self.localModels = localModels
        _showLeaves = State(initialValue: showLeaves)
    }

    public var body: some View {
        @Bindable var draft = draft
        VStack(alignment: .leading, spacing: 28) {
            HStack(spacing: 14) {
                OrbView(mood: .standby, size: 44, live: true)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Settings").font(.system(size: 26, weight: .bold))
                    Text("Changes apply when you press Sounds good. Jarvis restarts if it needs to.").font(Typeface.body).foregroundStyle(Palette.secondary)
                }
            }

            SettingsSection("Voice") {
                SettingsRow("Voice provider", help: "Who Jarvis talks with you through. Jobs and apps use the providers in the settings file.") {
                    Picker("Voice provider", selection: $draft.backend) {
                        ForEach(VoiceBackend.allCases) { Text(Self.backendTitle($0)).tag($0) }
                    }
                    .pickerStyle(.menu).labelsHidden().fixedSize()
                }
                if draft.backend == .local, let speech {
                    SpeechSetupRow(setup: speech, action: speechAction, enabled: !locked).padding(.vertical, 12).frame(maxWidth: .infinity, alignment: .leading).rowDivider()
                }
                SettingsRow("Sound plays on", help: draft.echo.help) {
                    Picker("Sound plays on", selection: $draft.echo) {
                        ForEach(EchoChoice.allCases) { Text($0.title).tag($0) }
                    }
                    .pickerStyle(.segmented).labelsHidden().fixedSize()
                }
                SettingsRow("Shortcuts", help: "Space cuts Jarvis off. Esc twice stops everything.") {
                    HStack(spacing: 4) { Keycap("space"); Text("·").foregroundStyle(Palette.secondary); Keycap("esc"); Keycap("esc") }
                }
            }

            .disabled(locked)

            if let localModels {
                SettingsSection("Models on this Mac") {
                    localModels.padding(.vertical, 12).frame(maxWidth: .infinity, alignment: .leading)
                }
            }

            SettingsSection("Using your apps") {
                SettingsRow("Jarvis can use your apps", help: draft.control.help) {
                    Picker("Jarvis can use your apps", selection: $draft.control) {
                        ForEach(ControlChoice.allCases) { Text($0.title).tag($0) }
                    }
                    .pickerStyle(.segmented).labelsHidden().fixedSize()
                }
                switch draft.control {
                case .off:
                    EmptyView()
                case .background, .drive:
                    SettingsRow("Ask before using an app", help: draft.control == .drive
                        ? "Once per session: one Allow covers every job until Jarvis restarts or you press STOP."
                        : "Jarvis shows a card and waits for your OK.") {
                        Picker("Ask before using an app", selection: $draft.ask) {
                            ForEach(AskChoice.allCases) { Text(Self.askTitle($0, control: draft.control)).tag($0) }
                        }
                        .pickerStyle(.segmented).labelsHidden().fixedSize()
                    }
                    SettingsRow("How I do it", help: draft.route.help) {
                        Picker("How I do it", selection: $draft.route) {
                            ForEach(RouteChoice.allCases) { Text($0.title).tag($0) }
                        }
                        .pickerStyle(.segmented).labelsHidden().fixedSize()
                    }
                case .dryRun:
                    SettingsRow("Ask before using an app", help: "In this mode Jarvis always asks first.") {
                        Text("Before every job").font(Typeface.body).foregroundStyle(Palette.secondary)
                    }
                }
            }

            .disabled(locked)

            SettingsSection("Memory") {
                SettingsRow("Remember what you tell me", help: draft.memory ? "Kept on this Mac, between sessions." : "Jarvis forgets everything when a session ends.") {
                    Toggle("Remember what you tell me", isOn: $draft.memory).toggleStyle(.switch).labelsHidden()
                }
            }

            .disabled(locked)

            SettingsSection("Spending") {
                SettingsRow("Daily limit", help: "Jarvis stops spending on providers when it reaches this.") {
                    Picker("Daily limit", selection: $draft.dayCap) {
                        Text(settingsCapTitle).tag(Double?.none)
                        ForEach(DayCap.choices, id: \.self) { Text(DayCap.words($0) ?? "No limit").tag(Double?.some($0)) }
                    }
                    .pickerStyle(.menu).labelsHidden().fixedSize()
                }
            }

            .disabled(locked)

            SettingsSection("Privacy") {
                SettingsRow("Share", help: draft.shareMode.note) {
                    Picker("Share", selection: $draft.shareMode) {
                        ForEach(ShareKind.allCases) { Text($0.title).tag($0) }
                    }
                    .pickerStyle(.segmented).labelsHidden().fixedSize()
                }
                OfflineSwitch(on: draft.offline, enabled: !locked, offThisMac: changed ? [] : status?.rolesOffThisMac ?? []) { draft.offline = $0 }
                    .padding(.vertical, 12).frame(maxWidth: .infinity, alignment: .leading).rowDivider()
                if !changed, let status, LocalStatusSection.showsLines(status) {
                    LocalStatusSection(status: status)
                        .padding(.vertical, 12).frame(maxWidth: .infinity, alignment: .leading).rowDivider()
                }
                DisclosureGroup(isExpanded: $showLeaves) {
                    leavesBlock.padding(.top, 8).frame(maxWidth: .infinity, alignment: .leading)
                } label: {
                    Text("What leaves your Mac").font(Typeface.bodyStrong)
                }
                .padding(.vertical, 12)
                .rowDivider()
            }

            SettingsSection("Permissions") {
                ForEach(senses) { sense in
                    SettingsRow(sense.permission, help: Self.senseHelp(sense)) {
                        switch sense.state {
                        case .allowed:
                            StatusDot(text: "Allowed", on: true)
                        case .notAsked:
                            Text("Asked when you start").font(Typeface.small).foregroundStyle(Palette.secondary)
                        case .off:
                            Button("Allow…") { openSense(sense) }
                                .buttonStyle(JarvisButtonStyle(.secondary, height: 26, compact: true))
                                .accessibilityLabel("Open System Settings for \(sense.permission)")
                        }
                    }
                }
            }

            SettingsSection("API keys") {
                ForEach(keys) { key in
                    SettingsRow("\(key.label) key", help: key.status) {
                        if key.ready {
                            StatusDot(text: "Ready", on: true)
                        } else {
                            Button("Add key", action: manageKeys).buttonStyle(JarvisButtonStyle(.secondary, height: 26, compact: true))
                        }
                    }
                }
                HStack {
                    Spacer()
                    Button("Manage keys…", action: manageKeys).buttonStyle(JarvisButtonStyle(.quiet, height: 26, compact: true))
                }
                .padding(.vertical, 8)
                .rowDivider()
            }

            VStack(alignment: .leading, spacing: 10) {
                if locked {
                    Text("A job is running. Settings are locked until it ends.").font(Typeface.body).foregroundStyle(Palette.secondary)
                }
                HStack(spacing: 8) {
                    Button("Sounds good", action: agree).buttonStyle(JarvisButtonStyle(.primary, height: 40))
                        .help("Save these settings.")
                    Button("Try a dry run first", action: dryRunFirst).buttonStyle(JarvisButtonStyle(.quiet, height: 40))
                        .help("Jarvis looks at your screen and says what it would do; nothing is clicked or typed.")
                }
                .disabled(locked)
            }
        }
        .tint(Palette.accent)
        .frame(maxWidth: 640, alignment: .leading)
        .padding(EdgeInsets(top: 32, leading: 32, bottom: 32, trailing: 32))
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Palette.background)
        .foregroundStyle(Palette.text)
    }

    // MARK: - Words

    static func backendTitle(_ backend: VoiceBackend) -> String {
        switch backend {
        case .local: "This Mac"
        case .fake: "Test voice (no account)"
        case .openai, .gemini, .xai: backend.title
        }
    }

    static func askTitle(_ ask: AskChoice, control: ControlChoice = .background) -> String {
        switch ask {
        case .session: control == .drive ? "Once per session" : "Once per app"
        case .each: "Every job"
        }
    }

    static func senseHelp(_ sense: Sense) -> String {
        switch sense.title {
        case "Hear": "So Jarvis can hear you."
        case "See": "So Jarvis can see the screen or window you share."
        case "Act": "So Jarvis can click and type in your apps."
        default: sense.title
        }
    }

    private var settingsCapTitle: String {
        reportedDayCap.flatMap(DayCap.words).map { "From settings file (\($0))" } ?? "From settings file"
    }

    /// What leaves the Mac: the brain's own lines while they describe the choices in force, else what the
    /// chosen voice means.
    @ViewBuilder private var leavesBlock: some View {
        if !changed, let status, let heading = status.egressHeading, let egress = status.egress {
            EgressLines(heading: heading, lines: egress.lines, offline: egress.offline)
        } else {
            Text(Self.leaves(draft.backend).prefix(1).uppercased() + Self.leaves(draft.backend).dropFirst())
                .font(Typeface.body).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
        }
    }

    /// Where the voice and the shared window go for each voice provider, before the brain reports it.
    static func leaves(_ backend: VoiceBackend) -> String {
        let jobs = "The files and app window of a job go to the job provider in the settings file."
        switch backend {
        case .fake:
            return "the test voice runs on this Mac, so your voice and what you share stay here. \(jobs)"
        case .local:
            return "your voice stays on this Mac. What you say goes as text to the talk model in your settings, and job files to the job provider; "
                + "with offline on, Jarvis connects only to programs on this Mac."
        case .openai, .gemini, .xai:
            return "your voice and what you share go to \(backend.title). \(jobs)"
        }
    }
}

/// A titled group of rows on a card, like a System Settings section.
private struct SettingsSection<Content: View>: View {
    let title: String
    @ViewBuilder let content: () -> Content

    init(_ title: String, @ViewBuilder content: @escaping () -> Content) {
        self.title = title
        self.content = content
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title).sectionLabel().padding(.leading, 4)
            // Every row draws a hairline on its top; the first one is clipped away.
            VStack(alignment: .leading, spacing: 0) { content() }
                .padding(.top, -1)
                .clipped()
                .padding(.horizontal, 16)
                .card(radius: Radius.insetCard)
        }
    }
}

/// A label with one line of help on the left, its control on the right.
private struct SettingsRow<Control: View>: View {
    let label: String
    let help: String
    @ViewBuilder let control: () -> Control

    init(_ label: String, help: String, @ViewBuilder control: @escaping () -> Control) {
        self.label = label
        self.help = help
        self.control = control
    }

    var body: some View {
        HStack(alignment: .center, spacing: 16) {
            VStack(alignment: .leading, spacing: 2) {
                Text(label).font(Typeface.bodyStrong)
                Text(help).font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            control()
        }
        .padding(.vertical, 12)
        .rowDivider()
        .accessibilityElement(children: .contain)
    }
}

private struct StatusDot: View {
    let text: String
    let on: Bool

    var body: some View {
        HStack(spacing: 6) {
            Circle().fill(on ? Palette.done : Palette.slotMark).frame(width: 7, height: 7)
            Text(text).font(Typeface.smallStrong).foregroundStyle(on ? Palette.done : Palette.secondary)
        }
    }
}

private extension View {
    /// The hairline between rows of a section.
    func rowDivider() -> some View {
        overlay(alignment: .top) { Rectangle().fill(Palette.hairline).frame(height: 1) }
    }
}
