import JarvisCore
import Observation
import SwiftUI

/// The settings while they are being chosen. They are written to the defaults, and the brain
/// restarted, only when the user agrees.
@MainActor
@Observable
public final class AgreementDraft {
    public var backend: VoiceBackend = .local
    public var echo: EchoChoice = .speakers
    public var control: ControlChoice = .off
    public var permissionMode: PermissionMode = .defaultMode
    public var ask: AskChoice = .session
    public var route: RouteChoice = .auto
    public var memory = true
    public static let listenOnLaunchKey = "JarvisListenOnLaunch"
    public var listenOnLaunch = false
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
        permissionMode = settings.permissionMode
        ask = settings.ask
        route = settings.route
        memory = settings.memory
        dayCap = settings.dayCap
        offline = settings.offline
        shareMode = ShareKind.saved(in: defaults)
        listenOnLaunch = defaults.bool(forKey: Self.listenOnLaunchKey)
    }

    /// Write the choices; true when the brain must restart to use them.
    public func save(to defaults: UserDefaults, current: BrainSettings) -> Bool {
        defaults.set(backend.rawValue, forKey: BrainSettings.backendKey)
        defaults.set(echo.rawValue, forKey: BrainSettings.echoKey)
        defaults.set(control.rawValue, forKey: BrainSettings.controlKey)
        defaults.set(permissionMode.rawValue, forKey: BrainSettings.permissionModeKey)
        defaults.set(ask.rawValue, forKey: BrainSettings.askKey)
        defaults.set(route.rawValue, forKey: BrainSettings.routeKey)
        defaults.set(memory, forKey: BrainSettings.memoryKey)
        if let dayCap { defaults.set(dayCap, forKey: BrainSettings.dayCapKey) } else { defaults.removeObject(forKey: BrainSettings.dayCapKey) }
        defaults.set(offline, forKey: BrainSettings.offlineKey)
        defaults.set(shareMode.rawValue, forKey: ShareKind.defaultsKey)
        defaults.set(listenOnLaunch, forKey: Self.listenOnLaunchKey)
        defaults.set(true, forKey: BrainSettings.agreedKey)
        return differs(from: current)
    }

    public func differs(from settings: BrainSettings) -> Bool {
        backend.rawValue != settings.backend || echo != settings.echo || control != settings.control
            || permissionMode != settings.permissionMode || ask != settings.ask || route != settings.route
            || memory != settings.memory || dayCap != settings.dayCap || offline != settings.offline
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
    /// The provider's id, such as "openrouter".
    public let provider: String
    public let label: String
    public let status: String
    public let ready: Bool

    public var id: String { provider }

    public init(provider: String, label: String, status: String, ready: Bool) {
        self.provider = provider
        self.label = label
        self.status = status
        self.ready = ready
    }
}

/// The pages of Settings, in the sidebar's order.
public enum SettingsPane: String, CaseIterable, Identifiable, Sendable {
    case general, voice, models, apps, privacy

    public var id: String { rawValue }

    var title: String {
        switch self {
        case .general: "General"
        case .voice: "Voice"
        case .models: "Models"
        case .apps: "Using your apps"
        case .privacy: "Privacy"
        }
    }

    var symbol: String {
        switch self {
        case .general: "gearshape.fill"
        case .voice: "mic.fill"
        case .models: "cpu"
        case .apps: "cursorarrow"
        case .privacy: "lock.fill"
        }
    }
}

/// Settings, and the first-run welcome: a sidebar of pages, each a plain form in sections. Each row is a
/// label, a standard control and at most one line of help.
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
    /// Ask for one provider's key.
    let addKey: (String) -> Void
    let agree: () -> Void
    let dryRunFirst: () -> Void
    /// The models of this Mac to download and use; nil before the brain sends its list.
    let localModels: ModelsSection?
    /// "What leaves your Mac" starts collapsed.
    @State private var showLeaves: Bool
    @State private var pane: SettingsPane

    public init(
        draft: AgreementDraft, senses: [Sense], keys: [KeyRow], reportedDayCap: Double?, locked: Bool,
        status: BrainStatus?, changed: Bool, speech: SpeechSetup?, speechAction: @escaping (SpeechSetup.Action) -> Void,
        openSense: @escaping (Sense) -> Void, manageKeys: @escaping () -> Void, addKey: @escaping (String) -> Void, agree: @escaping () -> Void, dryRunFirst: @escaping () -> Void,
        showLeaves: Bool = false, pane: SettingsPane = .general, localModels: ModelsSection? = nil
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
        self.addKey = addKey
        self.agree = agree
        self.dryRunFirst = dryRunFirst
        self.localModels = localModels
        _showLeaves = State(initialValue: showLeaves)
        _pane = State(initialValue: pane)
    }

    public var body: some View {
        HStack(alignment: .top, spacing: 0) {
            sidebar
            VStack(alignment: .leading, spacing: 0) {
                // Outside the scroll view, so rows never slide under the title.
                Text(pane.title).font(.system(size: 22, weight: .bold)).padding(EdgeInsets(top: 24, leading: 28, bottom: 14, trailing: 28))
                    .accessibilityAddTraits(.isHeader)
                if pane == .models, let localModels, localModels.confirm != nil || localModels.note != nil {
                    ModelsNotice(section: localModels).frame(maxWidth: 640).padding(EdgeInsets(top: 0, leading: 28, bottom: 14, trailing: 28))
                }
                ScrollView {
                    VStack(alignment: .leading, spacing: 19) { page }
                        .frame(maxWidth: 640, alignment: .leading)
                        .padding(EdgeInsets(top: 2, leading: 28, bottom: 28, trailing: 28))
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .id(pane)
                footer
            }
        }
        .tint(Palette.accent)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Palette.background)
        .foregroundStyle(Palette.text)
    }

    private var sidebar: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 10) {
                Image(systemName: "waveform").foregroundStyle(Palette.accent)
                Text("Jarvis")
            }
            .font(.system(size: 19, weight: .semibold))
            .padding(EdgeInsets(top: 12, leading: 10, bottom: 18, trailing: 0))
            ForEach(SettingsPane.allCases) { item in
                Button { pane = item } label: {
                    HStack(spacing: 10) {
                        Image(systemName: item.symbol).font(.system(size: 14, weight: .medium))
                            .frame(width: 22)
                        Text(item.title).font(.system(size: 13, weight: item == pane ? .semibold : .medium))
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 8).frame(height: 36)
                    .foregroundStyle(item == pane ? Palette.accent : Palette.secondary)
                    .background(item == pane ? Palette.accent.opacity(0.13) : .clear, in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                    .contentShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(item == pane ? .isSelected : [])
            }
            Spacer(minLength: 0)
        }
        .padding(14)
        .frame(width: 200)
        .frame(maxHeight: .infinity)
        .background(Palette.sidebar)
        .overlay(alignment: .trailing) { Palette.hairline.frame(width: 1) }
    }

    /// Saves the choices of every page; the models change on their own, at once.
    private var footer: some View {
        HStack(spacing: 8) {
            Button(changed ? "Save and restart" : "Done", action: agree).buttonStyle(JarvisButtonStyle(.primary)).help("Save these settings.")
            Button("Try a dry run", action: dryRunFirst).buttonStyle(JarvisButtonStyle(.quiet))
                .help("Jarvis looks at your screen and says what it would do; nothing is clicked or typed.")
            Spacer(minLength: 8)
            Text(locked ? "A job is running. Settings are locked until it ends." : changed ? "Saving ends the current session." : "")
                .font(Typeface.small).foregroundStyle(Palette.secondary).lineLimit(2)
        }
        .disabled(locked)
        .padding(.horizontal, 28).padding(.vertical, 14)
        .rowDivider()
    }

    @ViewBuilder private var page: some View {
        switch pane {
        case .general: generalPage
        case .voice: voicePage
        case .models: modelsPage
        case .apps: appsPage
        case .privacy: privacyPage
        }
    }

    @ViewBuilder private var generalPage: some View {
        @Bindable var draft = draft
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
        SettingsSection("Voice sessions") {
            SettingsRow("Start listening on launch", help: "Opens the microphone and connects to your voice provider when Jarvis opens. Usage charges may apply.") {
                Toggle("Start listening on launch", isOn: $draft.listenOnLaunch).toggleStyle(.switch).labelsHidden()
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
        SettingsSection("Memory") {
            SettingsRow("Remember what you tell me", help: draft.memory ? "Kept on this Mac, between sessions." : "No new memories or summaries. Chat history is separate.") {
                Toggle("Remember what you tell me", isOn: $draft.memory).toggleStyle(.switch).labelsHidden()
            }
        }
        .disabled(locked)
        SettingsSection("Shortcuts") {
            SettingsRow("Find in conversation", help: "Jump between matches with Return or ⌘G.") {
                HStack(spacing: 4) { Keycap("⌘"); Keycap("F") }
            }
            SettingsRow("Interrupt and stop", help: "Space cuts Jarvis off. Esc twice stops everything.") {
                HStack(spacing: 4) { Keycap("space"); Text("·").foregroundStyle(Palette.secondary); Keycap("esc"); Keycap("esc") }
            }
        }
    }

    @ViewBuilder private var voicePage: some View {
        @Bindable var draft = draft
        SettingsSection("Talking") {
            if let voice = status?.now(.voice), draft.backend != .fake {
                // One place to choose it: Models.
                SettingsRow("Voice", help: "\(voice.model), \(voice.onThisMac ? "on this Mac" : "on \(voice.place)").") {
                    Button("Change in Models") { pane = .models }.buttonStyle(JarvisButtonStyle(.secondary, height: 26, compact: true))
                }
            } else {
                SettingsRow("Voice provider", help: "Who Jarvis talks with you through.") {
                    Picker("Voice provider", selection: $draft.backend) {
                        ForEach(VoiceBackend.allCases) { Text(Self.backendTitle($0)).tag($0) }
                    }
                    .pickerStyle(.menu).labelsHidden().fixedSize()
                }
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
        }
        .disabled(locked)
    }

    @ViewBuilder private var modelsPage: some View {
        if let status, let localModels, status.now(.speech) != nil {
            if !status.presets.isEmpty {
                SettingsSection("Voice profiles and presets") {
                    SettingsRow("Run Jarvis on", help: status.currentPreset?.note ?? "Hybrid is recommended. It uses Qwen3 speech on this Mac and GPT-6 Luna for answers.") {
                        Picker("Run Jarvis on", selection: Binding(get: { status.currentPreset?.id ?? "" }, set: { if !$0.isEmpty { localModels.action(.choose(.preset($0))) } })) {
                            if status.currentPreset == nil { Text("My own mix").tag("") }
                            ForEach(status.presets) { Text($0.label).tag($0.id) }
                        }
                        .pickerStyle(.menu).labelsHidden().fixedSize().disabled(!localModels.enabled)
                    }
                }
            }
            SettingsSection("What Jarvis runs on") { localModels }
        } else {
            Text("The models show here once Jarvis is running.").font(Typeface.body).foregroundStyle(Palette.secondary)
        }
        SettingsSection("API keys") {
            ForEach(keys) { key in
                let needed = status?.keysNeeded.first { $0.provider == key.provider }
                SettingsRow("\(key.label) key", help: needed.map { "Missing. Needed for: \($0.titles.joined(separator: ", ").lowercased())." } ?? key.status) {
                    if key.ready {
                        StatusDot(text: "Ready", on: true)
                    } else {
                        Button("Add key…") { addKey(key.provider) }
                            .buttonStyle(JarvisButtonStyle(needed == nil ? .secondary : .primary, height: 26, compact: true))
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
    }

    @ViewBuilder private var appsPage: some View {
        @Bindable var draft = draft
        SettingsSection("Permissions") {
            SettingsRow("Permission mode", help: draft.permissionMode.help) {
                Picker("Permission mode", selection: $draft.permissionMode) {
                    ForEach(PermissionMode.allCases) { Text($0.title).tag($0) }
                }
                .pickerStyle(.segmented).labelsHidden().fixedSize()
            }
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
                if draft.permissionMode == .safe {
                    SettingsRow("Ask before using an app", help: draft.ask == .each
                        ? "Each new job needs your OK."
                        : "Choose “For this session” on the first request. A new chat or STOP clears it.") {
                        Picker("Ask before using an app", selection: $draft.ask) {
                            ForEach(AskChoice.allCases) { Text(Self.askTitle($0, control: draft.control)).tag($0) }
                        }
                        .pickerStyle(.segmented).labelsHidden().fixedSize()
                    }
                }
                SettingsRow("Task routing", help: draft.route.help) {
                    Picker("Task routing", selection: $draft.route) {
                        ForEach(RouteChoice.allCases) { Text($0.title).tag($0) }
                    }
                    .pickerStyle(.segmented).labelsHidden().fixedSize()
                }
            case .dryRun:
                if draft.permissionMode == .safe {
                    SettingsRow("Ask before using an app", help: "Dry runs only preview actions.") {
                        Text("Before every job").font(Typeface.body).foregroundStyle(Palette.secondary)
                    }
                }
            }
        }
        .disabled(locked)
    }

    @ViewBuilder private var privacyPage: some View {
        @Bindable var draft = draft
        SettingsSection("What Jarvis shares") {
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
        case "See": "For on-demand looks, app control and live sharing."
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

extension View {
    /// The hairline between rows of a section.
    func rowDivider() -> some View {
        overlay(alignment: .top) { Rectangle().fill(Palette.hairline).frame(height: 1) }
    }
}
