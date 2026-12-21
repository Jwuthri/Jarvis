import JarvisCore
import Observation
import SwiftUI

/// The choices of the letter while they are being made. They are written to the defaults, and the brain
/// restarted, only when the user agrees.
@MainActor
@Observable
public final class AgreementDraft {
    public var backend: VoiceBackend = .openai
    public var echo: EchoChoice = .speakers
    public var control: ControlChoice = .off
    public var ask: AskChoice = .session
    public var memory = true
    /// nil leaves the cap to the brain's settings file; 0 is no cap.
    public var dayCap: Double?
    /// Offline mode: every model on this Mac, and the brain refuses other connections.
    public var offline = false
    /// The word whose menu is open.
    var open: String?

    public init() {}

    /// Start again from what the brain is started with now.
    public func reload(_ settings: BrainSettings) {
        backend = VoiceBackend(rawValue: settings.backend) ?? .openai
        echo = settings.echo
        control = settings.control
        ask = settings.ask
        memory = settings.memory
        dayCap = settings.dayCap
        offline = settings.offline
        open = nil
    }

    /// Write the choices; true when the brain must restart to use them.
    public func save(to defaults: UserDefaults, current: BrainSettings) -> Bool {
        defaults.set(backend.rawValue, forKey: BrainSettings.backendKey)
        defaults.set(echo.rawValue, forKey: BrainSettings.echoKey)
        defaults.set(control.rawValue, forKey: BrainSettings.controlKey)
        defaults.set(ask.rawValue, forKey: BrainSettings.askKey)
        defaults.set(memory, forKey: BrainSettings.memoryKey)
        if let dayCap { defaults.set(dayCap, forKey: BrainSettings.dayCapKey) } else { defaults.removeObject(forKey: BrainSettings.dayCapKey) }
        defaults.set(offline, forKey: BrainSettings.offlineKey)
        defaults.set(true, forKey: BrainSettings.agreedKey)
        return differs(from: current)
    }

    public func differs(from settings: BrainSettings) -> Bool {
        backend.rawValue != settings.backend || echo != settings.echo || control != settings.control
            || ask != settings.ask || memory != settings.memory || dayCap != settings.dayCap || offline != settings.offline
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

/// The agreement: one letter in Jarvis's voice where every choice is a word you can click, beside its
/// senses and its keys. Words the app cannot change yet are plain text.
public struct AgreementView: View {
    let draft: AgreementDraft
    let senses: [Sense]
    let keys: [KeyRow]
    /// The brain's daily cap as it reported it, for the words of "my settings".
    let reportedDayCap: Double?
    let locked: Bool
    /// The brain's last report, and whether the letter's choices differ from what it runs now.
    let status: BrainStatus?
    let changed: Bool
    /// Apple's speech model and permission, for the voice on this Mac; nil where they do not apply.
    let speech: SpeechSetup?
    let speechAction: (SpeechSetup.Action) -> Void
    let openSense: (Sense) -> Void
    let manageKeys: () -> Void
    let agree: () -> Void
    let dryRunFirst: () -> Void

    public init(
        draft: AgreementDraft, senses: [Sense], keys: [KeyRow], reportedDayCap: Double?, locked: Bool,
        status: BrainStatus?, changed: Bool, speech: SpeechSetup?, speechAction: @escaping (SpeechSetup.Action) -> Void,
        openSense: @escaping (Sense) -> Void, manageKeys: @escaping () -> Void, agree: @escaping () -> Void, dryRunFirst: @escaping () -> Void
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
    }

    public var body: some View {
        HStack(alignment: .top, spacing: 56) {
            side.frame(width: 240, alignment: .leading)
            letter.frame(maxWidth: 600, alignment: .leading)
        }
        .padding(EdgeInsets(top: 40, leading: 44, bottom: 40, trailing: 44))
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Palette.background)
        .foregroundStyle(Palette.text)
    }

    // MARK: - Senses and keys

    private var side: some View {
        VStack(alignment: .leading, spacing: 0) {
            OrbView(mood: .standby, size: 112, live: true)
            VStack(alignment: .leading, spacing: 18) {
                ForEach(senses) { sense in
                    HStack(spacing: 10) {
                        Circle().fill(sense.state == .allowed ? Palette.done : .clear)
                            .overlay(Circle().strokeBorder(sense.state == .allowed ? .clear : Palette.secondary, lineWidth: 1.5))
                            .frame(width: 8, height: 8)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(sense.title).font(Typeface.bodyStrong)
                            Text(sense.permission).font(Typeface.small).foregroundStyle(Palette.secondary)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        switch sense.state {
                        case .allowed:
                            Text("Allowed").font(Typeface.smallStrong).foregroundStyle(Palette.done)
                        case .notAsked:
                            Text("Asked at Start").font(Typeface.small).foregroundStyle(Palette.secondary)
                        case .off:
                            Button("Allow") { openSense(sense) }
                                .buttonStyle(JarvisButtonStyle(.secondary, height: 26, compact: true))
                                .accessibilityLabel("Open System Settings for \(sense.permission)")
                        }
                    }
                    .accessibilityElement(children: .combine)
                }
            }
            .padding(.top, 44)
            Rectangle().fill(Palette.hairline).frame(height: 1).padding(.vertical, 24)
            VStack(alignment: .leading, spacing: 16) {
                ForEach(keys) { key in
                    HStack(spacing: 10) {
                        VStack(alignment: .leading, spacing: 1) {
                            Text("\(key.label) key").font(Typeface.bodyStrong)
                            Text(key.status).font(Typeface.small).foregroundStyle(Palette.secondary)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        if key.ready {
                            HStack(spacing: 6) {
                                Circle().fill(Palette.done).frame(width: 7, height: 7)
                                Text("Ready").font(Typeface.smallStrong).foregroundStyle(Palette.done)
                            }
                        } else {
                            Button("Add key", action: manageKeys).buttonStyle(JarvisButtonStyle(.quiet, height: 26, compact: true))
                        }
                    }
                }
                Button("Manage keys", action: manageKeys).buttonStyle(JarvisButtonStyle(.quiet, height: 26, compact: true)).padding(.leading, -8)
            }
        }
    }

    // MARK: - The letter

    private var letter: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Here is how I will work.").font(.system(size: 34, weight: .bold)).tracking(-0.68)
            VStack(alignment: .leading, spacing: 14) {
                Paragraph {
                    words("I talk with you through")
                    pill("backend", draft.backend.title + ".", options: VoiceBackend.allCases.map { choice in
                        Option(title: choice == .fake ? "A test voice, no account" : choice.title, chosen: draft.backend == choice) { draft.backend = choice }
                    })
                    words("For looking, jobs and apps I use the providers in my settings file.")
                }
                if draft.backend == .local, let speech {
                    SpeechSetupRow(setup: speech, action: speechAction, enabled: !locked).padding(.vertical, 2)
                }
                Paragraph {
                    words("I hear you on your Mac's default microphone and answer on")
                    pill("echo", echoWords + ".", options: EchoChoice.allCases.map { choice in
                        Option(title: Self.echoWords(choice), chosen: draft.echo == choice) { draft.echo = choice }
                    })
                    words("I see only the window you share, never your whole screen.")
                }
                Paragraph {
                    switch draft.control {
                    case .off:
                        words("I")
                        controlPill(punctuated: true)
                    case .background:
                        words("I may")
                        controlPill(punctuated: false)
                        words("and I ask")
                        pill("ask", draft.ask.title + ".", options: AskChoice.allCases.map { choice in
                            Option(title: choice.title, chosen: draft.ask == choice) { draft.ask = choice }
                        })
                    case .dryRun, .drive:
                        words("I may")
                        controlPill(punctuated: false)
                        words("and I ask before every job.")
                    }
                }
                Paragraph {
                    words("I remember")
                    pill("memory", draft.memory ? "what you tell me" : "nothing", options: [
                        Option(title: "What you tell me", chosen: draft.memory) { draft.memory = true },
                        Option(title: "Nothing", chosen: !draft.memory) { draft.memory = false },
                    ])
                    words(draft.memory ? "on this Mac, and I stop spending at" : "between sessions, and I stop spending at")
                    pill("cap", capWords + ".", options: [Option(title: settingsCapTitle, chosen: draft.dayCap == nil) { draft.dayCap = nil }]
                        + DayCap.choices.map { usd in
                            Option(title: DayCap.words(usd) ?? "No limit", chosen: draft.dayCap == usd) { draft.dayCap = usd }
                        })
                }
                Paragraph {
                    words("Press")
                    Keycap("space")
                    words("to cut me off. Press")
                    Keycap("esc")
                    Keycap("esc")
                    words("to stop everything.")
                }
            }
            .font(.system(size: 19))
            .padding(.top, 22)
            if locked {
                Text("A job is running: these choices wait until it ends.").font(Typeface.body).foregroundStyle(Palette.secondary).padding(.top, 12)
            }
            Rectangle().fill(Palette.hairline).frame(height: 1).padding(.top, 28)
            leavesBlock.padding(.top, 14)
            OfflineSwitch(on: draft.offline, enabled: !locked, offThisMac: changed ? [] : status?.rolesOffThisMac ?? []) { draft.offline = $0 }
                .padding(.top, 14)
            HStack(spacing: 8) {
                Button("Sounds good", action: agree).buttonStyle(JarvisButtonStyle(.primary, height: 44)).disabled(locked)
                Button("Try a dry run first", action: dryRunFirst).buttonStyle(JarvisButtonStyle(.quiet, height: 44)).disabled(locked)
                    .help("Jarvis looks at your screen and says what it would do; nothing is clicked or typed.")
            }
            .padding(.top, 22)
        }
    }

    private func controlPill(punctuated: Bool) -> some View {
        pill("control", Self.controlWords(draft.control) + (punctuated ? "." : ","), options: ControlChoice.allCases.map { choice in
            Option(title: Self.controlWords(choice).prefix(1).uppercased() + Self.controlWords(choice).dropFirst(), chosen: draft.control == choice) { draft.control = choice }
        })
    }

    private var echoWords: String { Self.echoWords(draft.echo) }

    private var capWords: String {
        guard let cap = draft.dayCap else { return reportedDayCap.flatMap(DayCap.words) ?? "the limit in my settings" }
        return DayCap.words(cap) ?? "no limit"
    }

    private var settingsCapTitle: String {
        reportedDayCap.flatMap(DayCap.words).map { "My settings (\($0))" } ?? "My settings"
    }

    static func echoWords(_ choice: EchoChoice) -> String {
        switch choice {
        case .speakers: "your speakers"
        case .speakersNoTalkingOver: "your speakers, without listening while I talk"
        case .headset: "your headset"
        }
    }

    static func controlWords(_ choice: ControlChoice) -> String {
        switch choice {
        case .off: "never use your apps"
        case .dryRun: "look at your screen and say what I would do"
        case .background: "use your apps in the background, with my own pointer"
        case .drive: "use your mouse and keyboard while you watch"
        }
    }

    /// What leaves the Mac: the brain's own lines while they describe the choices in force, else what the
    /// chosen voice means.
    @ViewBuilder private var leavesBlock: some View {
        if !changed, let status, let heading = status.egressHeading, let egress = status.egress {
            EgressLines(heading: heading, lines: egress.lines, offline: egress.offline)
        } else {
            (Text("What leaves your Mac: ").bold() + Text(Self.leaves(draft.backend)))
                .font(Typeface.body).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
        }
    }

    /// Where the voice and the shared window go for each voice provider, before the brain reports it.
    static func leaves(_ backend: VoiceBackend) -> String {
        let jobs = "The files and app window of a job go to the job provider in my settings file."
        switch backend {
        case .fake:
            return "the test voice runs on this Mac, so your voice and the shared window stay here. \(jobs)"
        case .local:
            return "your voice stays on this Mac. What you say goes as text to the talk model in your settings, and job files to the job provider; "
                + "with offline on, Jarvis connects only to programs on this Mac."
        case .openai, .gemini, .xai:
            return "your voice and the shared window go to \(backend.title). \(jobs)"
        }
    }

    private func words(_ text: String) -> some View {
        ForEach(Array(text.split(separator: " ").enumerated()), id: \.offset) { _, word in Text(word) }
    }

    private func pill(_ id: String, _ title: String, options: [Option]) -> some View {
        ChoicePill(id: id, title: title, options: options, draft: draft, enabled: !locked)
    }
}

/// One choice in a word's menu.
struct Option: Identifiable {
    let title: String
    let chosen: Bool
    let choose: () -> Void

    var id: String { title }
}

/// A word you can click: it opens a small menu of the other choices.
private struct ChoicePill: View {
    let id: String
    let title: String
    let options: [Option]
    let draft: AgreementDraft
    let enabled: Bool

    var body: some View {
        Button { draft.open = id } label: {
            HStack(spacing: 5) {
                Text(title).fontWeight(.semibold)
                Chevron().stroke(Palette.accent, style: StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round)).frame(width: 9, height: 9)
            }
            .foregroundStyle(Palette.accent)
            .padding(.horizontal, 8).padding(.vertical, 1)
            .background(Palette.accent.opacity(0.14), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            .contentShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        }
        .buttonStyle(.plain)
        .disabled(!enabled)
        .accessibilityLabel("\(title) Change")
        .popover(isPresented: Binding(get: { draft.open == id }, set: { if !$0 { draft.open = nil } }), arrowEdge: .bottom) {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(options) { option in
                    Button {
                        option.choose()
                        draft.open = nil
                    } label: {
                        HStack(spacing: 8) {
                            CheckMark().stroke(Palette.accent, style: StrokeStyle(lineWidth: 1.8, lineCap: .round, lineJoin: .round))
                                .frame(width: 11, height: 11).opacity(option.chosen ? 1 : 0)
                            Text(option.title).font(Typeface.body).foregroundStyle(Palette.text)
                        }
                        .padding(.horizontal, 10).frame(height: 30, alignment: .leading)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(option.chosen ? .isSelected : [])
                }
            }
            .padding(6)
            .frame(minWidth: 220)
            .background(Palette.surface)
            .jarvisRoot()
        }
    }
}

private struct Chevron: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path()
        path.move(to: CGPoint(x: rect.minX + rect.width * 0.2, y: rect.minY + rect.height * 0.38))
        path.addLine(to: CGPoint(x: rect.midX, y: rect.minY + rect.height * 0.66))
        path.addLine(to: CGPoint(x: rect.maxX - rect.width * 0.2, y: rect.minY + rect.height * 0.38))
        return path
    }
}

/// A paragraph of words and pills that wraps like text.
private struct Paragraph<Content: View>: View {
    @ViewBuilder let content: () -> Content

    var body: some View {
        FlowLayout(spacing: 6, lineSpacing: 8) { content() }
    }
}

/// Lays its children out left to right, wrapping to a new line when the width runs out.
struct FlowLayout: Layout {
    var spacing: CGFloat
    var lineSpacing: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let rows = arrange(width: proposal.width ?? .infinity, subviews: subviews)
        let width = rows.map(\.width).max() ?? 0
        let height = rows.map(\.height).reduce(0, +) + lineSpacing * CGFloat(max(0, rows.count - 1))
        return CGSize(width: proposal.width ?? width, height: height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for row in arrange(width: bounds.width, subviews: subviews) {
            var x = bounds.minX
            for index in row.indices {
                let size = subviews[index].sizeThatFits(.unspecified)
                subviews[index].place(at: CGPoint(x: x, y: y + row.height / 2), anchor: .leading, proposal: ProposedViewSize(size))
                x += size.width + spacing
            }
            y += row.height + lineSpacing
        }
    }

    private struct Row {
        var indices: [Int] = []
        var width: CGFloat = 0
        var height: CGFloat = 0
    }

    private func arrange(width: CGFloat, subviews: Subviews) -> [Row] {
        var rows: [Row] = []
        var row = Row()
        for index in subviews.indices {
            let size = subviews[index].sizeThatFits(.unspecified)
            let needed = row.indices.isEmpty ? size.width : row.width + spacing + size.width
            if needed > width, !row.indices.isEmpty {
                rows.append(row)
                row = Row()
            }
            row.width = row.indices.isEmpty ? size.width : row.width + spacing + size.width
            row.height = max(row.height, size.height)
            row.indices.append(index)
        }
        if !row.indices.isEmpty { rows.append(row) }
        return rows
    }
}
