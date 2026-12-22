import JarvisCore
import SwiftUI

/// What Settings does with models and presets.
public enum LocalModelAction: Sendable, Equatable {
    case download(String)
    case cancelDownload(String)
    case use(LocalModel, ModelPart)
    case choose(ModelChoice)
    /// The voice name of the live voice in use.
    case voiceName(String)
    /// Ask for the key of a provider.
    case addKey(String)
    case confirm, cancel
}

/// Settings > Models: speech to text, text to speech, agent, decisions and memory notes. Each row says what it runs on now, and
/// opens to the models of this Mac or the online ones. Looking at the other side changes nothing: "Use" does.
public struct ModelsSection: View {
    let status: BrainStatus
    let downloads: [String: ModelProgress]
    let confirm: SettingsConfirm?
    let note: String?
    let enabled: Bool
    /// OpenRouter's whole list, to search; nil shows the suggestions only.
    let openRouter: OpenRouterList?
    let action: (LocalModelAction) -> Void
    @State private var open: Set<ModelPart>
    /// The side a row shows, once the user picked one: true for this Mac.
    @State private var side: [ModelPart: Bool]

    public init(status: BrainStatus, downloads: [String: ModelProgress], confirm: SettingsConfirm?, note: String?, enabled: Bool,
                openRouter: OpenRouterList? = nil, open: Set<ModelPart> = [], side: [ModelPart: Bool] = [:], action: @escaping (LocalModelAction) -> Void) {
        self.status = status
        self.downloads = downloads
        self.confirm = confirm
        self.note = note
        self.enabled = enabled
        self.openRouter = openRouter
        self.action = action
        _open = State(initialValue: open)
        _side = State(initialValue: side)
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(ModelPart.allCases) { part in
                if let now = status.now(part) { row(part, now) }
            }
        }
    }

    private func row(_ part: ModelPart, _ now: PartInUse) -> some View {
        let shown = open.contains(part)
        let local = side[part] ?? now.onThisMac
        let downloading = status.models.first { $0.kind == part.localKind && $0.state(with: downloads[$0.id]) == "downloading" }
        return VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                Button { open.formSymmetricDifference([part]) } label: {
                    HStack(spacing: 10) {
                        Image(systemName: "chevron.right").font(.system(size: 10, weight: .bold)).foregroundStyle(Palette.secondary)
                            .rotationEffect(.degrees(shown ? 90 : 0)).frame(width: 12)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(part.title).font(Typeface.bodyStrong)
                            HStack(spacing: 8) {
                                Text(now.model).font(Typeface.body).foregroundStyle(Palette.secondary).lineLimit(1).truncationMode(.middle)
                                PlaceBadge(place: now.place, onThisMac: now.onThisMac)
                            }
                        }
                        Spacer(minLength: 8)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityValue(shown ? "Open" : "Closed")
                Picker("\(part.title): local or cloud", selection: Binding(get: { local }, set: { side[part] = $0; open.insert(part) })) {
                    Text("Local").tag(true)
                    Text("Cloud").tag(false)
                }
                .pickerStyle(.segmented).labelsHidden().fixedSize()
                .help("Shows the models of this Mac or the online ones. Nothing changes until you press Use.")
            }
            .padding(.vertical, 12)
            if let problem = now.problem {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(Palette.stop)
                    Text(problem).font(Typeface.small).foregroundStyle(Palette.text).fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 8)
                    if let provider = now.missingKey { addKey(provider) }
                }
                .padding(.leading, 22).padding(.bottom, 12)
            }
            if let downloading, !(shown && local) {
                Text("Downloading \(downloading.label)…").font(Typeface.small).foregroundStyle(Palette.secondary)
                    .padding(.leading, 22).padding(.bottom, 12)
            }
            if shown {
                if let note = part.note {
                    Text(note).font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
                        .padding(.leading, 22).padding(.bottom, 12)
                }
                if part == .agent { agentExceptions }
                if local { localList(part) } else { cloudList(part, now) }
            }
        }
        .rowDivider()
        .accessibilityElement(children: .contain)
    }

    private func addKey(_ provider: String) -> some View {
        Button("Add key…") { action(.addKey(provider)) }
            .buttonStyle(JarvisButtonStyle(.primary, height: 26, compact: true)).disabled(!enabled)
            .accessibilityLabel("Add the \(status.label(ofProvider: provider)) key")
    }

    /// What the agent leaves to another model, so nothing it uses is hidden. Most of the time: nothing.
    private var agentExceptions: some View {
        ForEach(status.agentExceptions) { part in
            HStack(spacing: 8) {
                Text(part.title).font(Typeface.small)
                Spacer(minLength: 8)
                if let provider = part.missingKey { addKey(provider) }
                Text(part.model).font(Typeface.small).foregroundStyle(Palette.secondary).lineLimit(1).truncationMode(.middle)
                PlaceBadge(place: part.place, onThisMac: part.onThisMac)
            }
            .padding(.leading, 22).padding(.bottom, 10)
        }
    }

    private func list<Content: View>(note: String?, @ViewBuilder _ content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 0, content: content)
                .background(Palette.inset, in: RoundedRectangle(cornerRadius: Radius.button, style: .continuous))
            if let note { Text(note).font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true) }
        }
        .padding(.bottom, 12)
    }

    private func localList(_ part: ModelPart) -> some View {
        let rows = status.models.filter { $0.kind == part.localKind }
        let speech = part == .speech || part == .voice
        return list(note: (speech && status.now(part)?.onThisMac == false ? "Local speech changes both speech rows. " : "")
            + "Nothing downloads until you press Download.") {
            if rows.isEmpty { Text("The brain lists no local model for this.").font(Typeface.small).foregroundStyle(Palette.secondary).padding(14) }
            ForEach(rows) { model in
                LocalModelRow(model: model, part: part, inUse: status.inUse(model, for: part), progress: downloads[model.id], enabled: enabled, action: action)
                if model.id != rows.last?.id { Divider().overlay(Palette.hairline) }
            }
        }
    }

    private func cloudList(_ part: ModelPart, _ now: PartInUse) -> some View {
        let groups = status.cloudModels(part)
        let speech = part == .speech || part == .voice
        return list(note: speech ? "A live voice model hears and speaks, so it covers both speech rows." : nil) {
            if part == .voice, !now.onThisMac, let voice = status.roles["voice"], let names = status.voices[voice.provider ?? ""], names.count > 1 {
                HStack {
                    Text("Voice").font(Typeface.bodyStrong)
                    Spacer()
                    Picker("Voice", selection: Binding(get: { voice.voice ?? "" }, set: { action(.voiceName($0)) })) {
                        ForEach(names.contains(voice.voice ?? "") ? names : [voice.voice ?? ""] + names, id: \.self) { Text($0).tag($0) }
                    }
                    .pickerStyle(.menu).labelsHidden().fixedSize().disabled(!enabled)
                }
                .padding(.horizontal, 14).padding(.vertical, 10)
                Divider().overlay(Palette.hairline)
            }
            ForEach(groups, id: \.provider) { group in
                let noKey = status.lacksKey(role: part.role, provider: group.provider)
                HStack(spacing: 8) {
                    Text(status.label(ofProvider: group.provider)).font(Typeface.smallStrong).foregroundStyle(Palette.secondary)
                    Spacer()
                    if noKey {
                        Text("No key yet").font(Typeface.small).foregroundStyle(Palette.secondary)
                        Button("Add key…") { action(.addKey(group.provider)) }.buttonStyle(JarvisButtonStyle(.quiet, height: 24, compact: true)).disabled(!enabled)
                    }
                }
                .frame(minHeight: 24).padding(.horizontal, 14).padding(.top, 10)
                if group.provider == "openrouter", let openRouter {
                    OpenRouterSearch(list: openRouter, part: part, offline: status.offline == true, suggested: group.models) { model in
                        cloudRow(part, model, noKey: noKey)
                    }
                } else {
                    ForEach(group.models) { cloudRow(part, $0, noKey: noKey) }
                }
                if group.provider != groups.last?.provider { Divider().overlay(Palette.hairline).padding(.top, 4) }
            }
        }
    }

    private func cloudRow(_ part: ModelPart, _ model: CloudModel, noKey: Bool) -> some View {
        HStack(spacing: 8) {
            Text(model.label).font(Typeface.bodyStrong).lineLimit(1).truncationMode(.middle)
            if let hint = model.hint { Text(hint).font(Typeface.small).foregroundStyle(Palette.secondary).lineLimit(1) }
            Spacer(minLength: 8)
            if status.roles[part.role]?.provider == model.provider && status.roles[part.role]?.model == model.model {
                if noKey { Text("Chosen").font(Typeface.smallStrong).foregroundStyle(Palette.secondary) } else { InUseMark() }
            } else {
                Button("Use") { action(.choose(.cloud(part, model))) }
                    .buttonStyle(JarvisButtonStyle(.secondary, height: 28, compact: true)).disabled(!enabled)
                    .help(noKey ? "Asks for your \(status.label(ofProvider: model.provider)) key first." : "Jarvis restarts with it.")
                    .accessibilityLabel("Use \(model.label)")
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 7)
    }
}

/// Every OpenRouter model that can do the part, behind a search field; a few suggestions until something is typed.
private struct OpenRouterSearch<Row: View>: View {
    /// More rows than anyone reads: a longer query finds the rest.
    static var shown: Int { 30 }

    let list: OpenRouterList
    let part: ModelPart
    let offline: Bool
    let suggested: [CloudModel]
    @ViewBuilder let row: (CloudModel) -> Row
    @State private var query: String

    init(list: OpenRouterList, part: ModelPart, offline: Bool, suggested: [CloudModel], query: String = "", @ViewBuilder row: @escaping (CloudModel) -> Row) {
        self.list = list
        self.part = part
        self.offline = offline
        self.suggested = suggested
        self.row = row
        _query = State(initialValue: query)
    }

    var body: some View {
        let fitting = list.models.filter { $0.fits(part) }
        let words = query.trimmingCharacters(in: .whitespaces)
        VStack(alignment: .leading, spacing: 0) {
            if offline {
                line("Offline mode is on, so OpenRouter's full list is not loaded.")
            } else if let problem = list.problem {
                HStack {
                    line(problem)
                    Button("Try again") { Task { await list.load() } }.buttonStyle(JarvisButtonStyle(.quiet, height: 24, compact: true))
                }
            } else {
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass").foregroundStyle(Palette.secondary)
                    TextField(fitting.isEmpty ? "Loading OpenRouter's models…" : "Search \(fitting.count) models", text: $query)
                        .textFieldStyle(.plain).font(Typeface.body).disabled(fitting.isEmpty)
                        .accessibilityLabel("Search OpenRouter's models")
                }
                .padding(.horizontal, 10).frame(height: 32)
                .background(Palette.background, in: RoundedRectangle(cornerRadius: Radius.button, style: .continuous))
                .padding(.horizontal, 14).padding(.vertical, 8)
            }
            if words.isEmpty {
                ForEach(suggested) { row($0) }
            } else {
                let found = fitting.filter { $0.matches(words) }
                ForEach(found.prefix(Self.shown)) { row($0.cloud) }
                if found.isEmpty { line("No model that can do this matches “\(words)”.") }
                if found.count > Self.shown { line("\(found.count - Self.shown) more. Type more to narrow it down.") }
            }
        }
        .task { if !offline { await list.load() } }
    }

    private func line(_ text: String) -> some View {
        Text(text).font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 14).padding(.vertical, 8)
    }
}

struct InUseMark: View {
    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: "checkmark.circle.fill")
            Text("In use").font(Typeface.smallStrong)
        }
        .foregroundStyle(Palette.done)
        .padding(.horizontal, 10).padding(.vertical, 4)
        .overlay(Capsule().stroke(Palette.done.opacity(0.6)))
    }
}

/// The main window's line for a provider without a key that a part in use needs.
struct KeyLine: View {
    let text: String
    let addKey: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: "key.fill").foregroundStyle(Palette.accent)
            Text(text).font(Typeface.body).frame(maxWidth: .infinity, alignment: .leading)
            Button("Add key…", action: addKey).buttonStyle(JarvisButtonStyle(.primary, height: 28, compact: true))
        }
        .padding(14).card(radius: Radius.insetCard)
    }
}
