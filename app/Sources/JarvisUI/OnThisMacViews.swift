import JarvisCore
import SwiftUI

/// Apple's speech recognition for the voice on this Mac, as the app finds it: the model for the language
/// and, on systems that ask for it, the permission.
public struct SpeechSetup: Sendable, Equatable {
    public enum Model: Sendable, Equatable {
        case installed
        /// Apple has a model for the language; it is not on this Mac yet.
        case notInstalled
        case installing
        /// Apple has no on-device model for the language.
        case unsupported
        /// Before macOS 26 the system manages the model: on device or not.
        case system(onDevice: Bool)
        /// Installing failed; the system's words.
        case failed(String)
    }

    public enum Permission: Sendable, Equatable {
        /// macOS 26 and later recognise on device without asking.
        case notNeeded
        case allowed
        case notAsked
        case denied
    }

    public enum Action: Sendable, Equatable {
        case installModel, allowRecognition, openPrivacySettings
    }

    /// The language as people read it, such as "English (United States)".
    public let language: String
    public let model: Model
    public let permission: Permission

    public init(language: String, model: Model, permission: Permission) {
        self.language = language
        self.model = model
        self.permission = permission
    }

    /// The sentence about the model, or nil when the model row shows a button instead.
    public var modelText: String? {
        switch model {
        case .installed: "Apple's speech model for \(language) is on this Mac."
        case .notInstalled: nil
        case .installing: "Installing Apple's speech model for \(language)…"
        case .unsupported: "Apple speech cannot recognise \(language) on this Mac."
        case .system(let onDevice): onDevice ? "This Mac recognises \(language) on device." : "This Mac cannot recognise \(language) on device yet."
        case .failed(let message): "Installing Apple's speech model for \(language) failed: \(message)"
        }
    }

    /// Whether the voice on this Mac can start, as far as the app can tell.
    public var ready: Bool {
        let modelReady = switch model {
        case .installed: true
        case .system(let onDevice): onDevice
        default: false
        }
        return modelReady && (permission == .notNeeded || permission == .allowed)
    }
}

/// The speech model and permission under the voice word of the letter.
struct SpeechSetupRow: View {
    let setup: SpeechSetup
    let action: (SpeechSetup.Action) -> Void
    let enabled: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Circle().fill(setup.ready ? Palette.done : Palette.slotMark).frame(width: 7, height: 7)
                if let text = setup.modelText {
                    Text(text).font(Typeface.body).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
                } else {
                    Button("Install Apple's speech model for \(setup.language)") { action(.installModel) }
                        .buttonStyle(JarvisButtonStyle(.secondary, height: 30, compact: true)).disabled(!enabled)
                        .help("Apple downloads the model once; after that, recognition runs on this Mac.")
                }
            }
            switch setup.permission {
            case .notAsked:
                Button("Allow speech recognition") { action(.allowRecognition) }
                    .buttonStyle(JarvisButtonStyle(.secondary, height: 30, compact: true)).disabled(!enabled)
                    .padding(.leading, 17)
            case .denied:
                HStack(spacing: 10) {
                    Text("Speech recognition is off for Jarvis.").font(Typeface.body).foregroundStyle(Palette.secondary)
                    Button("Open System Settings") { action(.openPrivacySettings) }
                        .buttonStyle(JarvisButtonStyle(.quiet, height: 30, compact: true))
                }
                .padding(.leading, 17)
            case .notNeeded, .allowed:
                EmptyView()
            }
        }
        .accessibilityElement(children: .contain)
    }
}

/// The brain's own lines on what leaves the Mac, under their heading.
struct EgressLines: View {
    let heading: String
    let lines: [String]
    let offline: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(heading).font(Typeface.bodyStrong).foregroundStyle(Palette.text).fixedSize(horizontal: false, vertical: true)
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                Text(line).font(Typeface.body).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// The one calm mark of offline mode.
struct OfflineMark: View {
    var body: some View {
        HStack(spacing: 6) {
            Circle().fill(Palette.accent).frame(width: 6, height: 6)
            Text("Offline").font(Typeface.keycap).foregroundStyle(Palette.accent)
        }
        .padding(.horizontal, 8).padding(.vertical, 2)
        .background(Palette.accent.opacity(0.12), in: Capsule())
        .accessibilityLabel("Offline mode is on")
    }
}

/// The offline switch beside what leaves the Mac.
struct OfflineSwitch: View {
    let on: Bool
    let enabled: Bool
    /// Roles that run off this Mac now: offline mode cannot start with them.
    let offThisMac: [BrainStatus.Role]
    let set: (Bool) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 12) {
                Text("Offline").font(Typeface.bodyStrong)
                HStack(spacing: 4) {
                    ForEach([false, true], id: \.self) { value in
                        Button { set(value) } label: {
                            Text(value ? "On" : "Off").font(Typeface.smallStrong).foregroundStyle(value == on ? Palette.text : Palette.secondary)
                                .frame(width: 56, height: 30)
                                .background(value == on ? Palette.raised : .clear, in: RoundedRectangle(cornerRadius: Radius.button, style: .continuous))
                                .contentShape(RoundedRectangle(cornerRadius: Radius.button, style: .continuous))
                        }
                        .buttonStyle(.plain)
                        .focusable(false)
                        .accessibilityLabel("Offline \(value ? "on" : "off")")
                        .accessibilityAddTraits(value == on ? .isSelected : [])
                    }
                }
                .padding(4)
                .card(radius: Radius.button + 4)
                .disabled(!enabled)
                if on { OfflineMark() }
            }
            Text(on ? "Every model must be on this Mac, and the brain refuses connections to other computers. Programs on this Mac are outside that rule."
                : "Off: models can be on other computers, as chosen.")
                .font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
            if on, !offThisMac.isEmpty {
                Text("Not on this Mac now: " + offThisMac.map { "\(BrainStatus.roleTitle($0.role)) (\($0.provider ?? ""))" }.joined(separator: ", ")
                    + ". The brain will not start offline until they are.")
                    .font(Typeface.small).foregroundStyle(Palette.text).fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

/// The programs on this Mac and the roles that cannot run, in the brain's words, for Settings.
struct LocalStatusSection: View {
    let status: BrainStatus

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Text("On this Mac").font(Typeface.bodyStrong)
                if status.offline == true { OfflineMark() }
            }
            VStack(alignment: .leading, spacing: 6) {
                if let line = status.serverLine { statusLine(line, ready: status.server?.reachable == true) }
                if let refused = status.refusedLine { statusLine(refused, ready: nil) }
                ForEach(status.unavailableRoles) { role in
                    statusLine("\(BrainStatus.roleTitle(role.role)): \(role.reason ?? "not available")", ready: false)
                }
            }
        }
    }

    private func statusLine(_ text: String, ready: Bool?) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Circle().fill(ready == true ? Palette.done : ready == false ? Palette.slotMark : Palette.accent).frame(width: 6, height: 6)
                .alignmentGuide(.firstTextBaseline) { $0[.bottom] - 1 }
            Text(text).font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
        }
    }

    /// Whether the section has anything to say without what leaves the Mac.
    static func showsLines(_ status: BrainStatus) -> Bool {
        status.serverLine != nil || status.refusedLine != nil || !status.unavailableRoles.isEmpty
    }
}

/// What Settings does with models and presets.
public enum LocalModelAction: Sendable, Equatable {
    case download(String)
    case cancelDownload(String)
    case use(LocalModel)
    case usePreset(String)
    case confirm, cancel
}

/// "In use now": every part of Jarvis with its model, and whether that is an online provider or this Mac.
struct InUseList: View {
    let status: BrainStatus

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(status.inUseSummary).font(Typeface.body).foregroundStyle(Palette.secondary)
                .fixedSize(horizontal: false, vertical: true).padding(.vertical, 12)
            ForEach(status.inUseNow) { part in
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 12) {
                        Text(part.title).font(Typeface.bodyStrong)
                        Spacer(minLength: 8)
                        Text(part.model).font(Typeface.body).foregroundStyle(Palette.secondary).lineLimit(1).truncationMode(.middle)
                        PlaceBadge(place: part.place, onThisMac: part.onThisMac).frame(width: 104, alignment: .trailing)
                    }
                    if let problem = part.problem {
                        Text(problem).font(Typeface.small).foregroundStyle(Palette.text).fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(.vertical, 10)
                .rowDivider()
                .accessibilityElement(children: .combine)
            }
        }
    }
}

/// "OpenAI" with a cloud, or "This Mac" with a computer.
struct PlaceBadge: View {
    let place: String
    let onThisMac: Bool

    var body: some View {
        HStack(spacing: 5) {
            Image(systemName: onThisMac ? "desktopcomputer" : "cloud.fill").font(.system(size: 10, weight: .semibold))
            Text(place).font(Typeface.smallStrong).lineLimit(1)
        }
        .foregroundStyle(onThisMac ? Palette.done : Palette.accent)
        .padding(.horizontal, 9).padding(.vertical, 4)
        .background((onThisMac ? Palette.done : Palette.accent).opacity(0.12), in: Capsule())
    }
}

/// What the brain answered to a change of the models: a question to confirm, or one line.
struct ModelsNotice: View {
    let section: LocalModelsSection

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let confirm = section.confirm {
                ForEach(Array(confirm.lines.enumerated()), id: \.offset) { _, line in
                    Text(line).font(Typeface.body).foregroundStyle(Palette.text).fixedSize(horizontal: false, vertical: true)
                }
                HStack(spacing: 8) {
                    Button("Change") { section.action(.confirm) }.buttonStyle(JarvisButtonStyle(.primary, height: 30, compact: true))
                    Button("Cancel") { section.action(.cancel) }.buttonStyle(JarvisButtonStyle(.quiet, height: 30, compact: true))
                }
            } else if let note = section.note {
                Text(note).font(Typeface.body).foregroundStyle(Palette.text).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .card(radius: Radius.insetCard)
    }
}

/// The models of this Mac in four lists that open with a click: name, Recommended, size, one line of trade-offs
/// and a state (In use, Use, Download with its progress and Cancel). A closed list says what it is used for now.
public struct LocalModelsSection: View {
    let status: BrainStatus
    let downloads: [String: ModelProgress]
    let confirm: SettingsConfirm?
    let note: String?
    let enabled: Bool
    let action: (LocalModelAction) -> Void
    /// The lists the user opened or closed; one never touched is open only while it downloads.
    @State private var open: [String: Bool]

    public init(status: BrainStatus, downloads: [String: ModelProgress], confirm: SettingsConfirm?, note: String?, enabled: Bool,
                open: [String: Bool] = [:], action: @escaping (LocalModelAction) -> Void) {
        self.status = status
        self.downloads = downloads
        self.confirm = confirm
        self.note = note
        self.enabled = enabled
        self.action = action
        _open = State(initialValue: open)
    }

    private func isDownloading(_ model: LocalModel) -> Bool { model.state(with: downloads[model.id]) == "downloading" }

    /// The closed list in a few words.
    private func summary(_ rows: [LocalModel]) -> String {
        if let model = rows.first(where: isDownloading) { return "Downloading \(model.label)" }
        if let model = rows.first(where: status.inUse) {
            return (model.state(with: downloads[model.id]) == "missing" ? "Chosen, not downloaded: " : "In use: ") + model.label
        }
        return "Not in use"
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(LocalModel.kinds(of: status.models), id: \.kind) { kind in
                let rows = status.models.filter { $0.kind == kind.kind }
                let shown = open[kind.kind] ?? rows.contains(where: isDownloading)
                VStack(alignment: .leading, spacing: 0) {
                    Button { open[kind.kind] = !shown } label: {
                        HStack(spacing: 10) {
                            Image(systemName: "chevron.right").font(.system(size: 10, weight: .bold)).foregroundStyle(Palette.secondary)
                                .rotationEffect(.degrees(shown ? 90 : 0)).frame(width: 12)
                            Text(kind.title).font(Typeface.bodyStrong)
                            Spacer(minLength: 8)
                            Text(summary(rows)).font(Typeface.small).foregroundStyle(Palette.secondary).lineLimit(1)
                        }
                        .padding(.vertical, 12)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityValue(shown ? "Open" : "Closed")
                    if shown {
                        VStack(spacing: 0) {
                            ForEach(rows) { model in
                                LocalModelRow(model: model, inUse: status.inUse(model), progress: downloads[model.id], enabled: enabled, action: action)
                                if model.id != rows.last?.id { Divider().overlay(Palette.hairline) }
                            }
                        }
                        .background(Palette.inset, in: RoundedRectangle(cornerRadius: Radius.button, style: .continuous))
                        .padding(.bottom, 12)
                    }
                }
                .rowDivider()
            }
            Text("Nothing downloads until you press Download. Models go to ~/.cache/huggingface, or to Ollama.")
                .font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
                .padding(.vertical, 12).frame(maxWidth: .infinity, alignment: .leading).rowDivider()
        }
    }
}

extension LocalModel {
    /// The state with what this app saw since the brain's last settings message, which may still say "downloading".
    func state(with progress: ModelProgress?) -> String {
        switch progress?.state {
        case "downloading": "downloading"
        case "done": "installed"
        case "cancelled", "failed": state == "downloading" ? "missing" : state
        default: state
        }
    }
}

struct LocalModelRow: View {
    let model: LocalModel
    let inUse: Bool
    let progress: ModelProgress?
    let enabled: Bool
    let action: (LocalModelAction) -> Void

    private var state: String { model.state(with: progress) }

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: model.kind == "speech" || model.kind == "voice" ? "waveform" : "cpu")
                .foregroundStyle(Palette.secondary).frame(width: 18).padding(.top, 2)
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(model.label).font(Typeface.bodyStrong).foregroundStyle(Palette.text)
                    Text(([model.recommended ? "Recommended" : nil, model.sizeText]
                        .compactMap { $0 }).joined(separator: " · "))
                        .font(Typeface.small).foregroundStyle(Palette.secondary)
                }
                Text(model.note).font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
                if state == "downloading" {
                    let total = progress?.totalBytes ?? model.sizeMB * 1_000_000
                    let done = progress?.bytes ?? model.bytes ?? 0
                    Capsule().fill(Palette.meterEmpty).frame(width: 260, height: 5)
                        .overlay(alignment: .leading) {
                            Capsule().fill(Palette.accent).frame(width: 260 * Double(min(done, total)) / Double(max(total, 1)), height: 5)
                        }
                        .accessibilityLabel("Downloaded \(LocalModel.size(bytes: done) ?? "0 MB")")
                    Text("\(LocalModel.size(bytes: done) ?? "0 MB") of \(LocalModel.size(bytes: total) ?? "?")")
                        .font(Typeface.small).foregroundStyle(Palette.secondary)
                }
                if progress?.state == "failed", let message = progress?.message {
                    Text(message).font(Typeface.small).foregroundStyle(Palette.text).fixedSize(horizontal: false, vertical: true)
                }
                if state == "missing", let command = model.command {
                    Text(command).font(.system(size: 11, design: .monospaced)).foregroundStyle(Palette.secondary)
                        .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                        .help("Or download it in Terminal with this command.")
                }
            }
            Spacer(minLength: 8)
            trailing
        }
        .padding(.horizontal, 14).padding(.vertical, 10)
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder private var trailing: some View {
        // A model chosen but not on this Mac shows Download: In use only when it can run.
        if inUse && state != "missing" && state != "downloading" {
            HStack(spacing: 4) {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(Palette.done)
                Text("In use").font(Typeface.smallStrong).foregroundStyle(Palette.done)
            }
            .padding(.horizontal, 10).padding(.vertical, 4)
            .overlay(Capsule().stroke(Palette.done.opacity(0.6)))
        } else if state == "downloading" {
            Button("Cancel") { action(.cancelDownload(model.id)) }
                .buttonStyle(JarvisButtonStyle(.secondary, height: 30, compact: true))
                .help("Stops the download. What is here already stays, so Download goes on from it.")
                .accessibilityLabel("Cancel the download of \(model.label)")
        } else if state == "missing" {
            Button("Download") { action(.download(model.id)) }
                .buttonStyle(JarvisButtonStyle(.secondary, height: 30, compact: true)).disabled(!enabled)
                .help(model.sizeText.map { "Downloads \($0) to this Mac." } ?? "Downloads it to this Mac.")
        } else if model.selectable {
            Button("Use") { action(.use(model)) }
                .buttonStyle(JarvisButtonStyle(.secondary, height: 30, compact: true)).disabled(!enabled)
        } else {
            Text(state == "builtin" ? "On this Mac" : "Installed").font(Typeface.small).foregroundStyle(Palette.secondary)
        }
    }
}
