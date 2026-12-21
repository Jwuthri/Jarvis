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

/// What Settings does with the models of this Mac.
public enum LocalModelAction: Sendable, Equatable {
    case download(String)
    case use(LocalModel)
    case usePreset(String)
    case confirm, cancel
}

/// The models of this Mac in four lists, as Freefall's voice screen: name, Recommended, size, one line of
/// trade-offs and a state (In use, Use, Download with its progress), with the Terminal command of a model not here.
public struct LocalModelsSection: View {
    let status: BrainStatus
    let downloads: [String: ModelProgress]
    let confirm: SettingsConfirm?
    let note: String?
    let enabled: Bool
    let action: (LocalModelAction) -> Void

    public init(status: BrainStatus, downloads: [String: ModelProgress], confirm: SettingsConfirm?, note: String?, enabled: Bool,
                action: @escaping (LocalModelAction) -> Void) {
        self.status = status
        self.downloads = downloads
        self.confirm = confirm
        self.note = note
        self.enabled = enabled
        self.action = action
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 12) {
                Button("Use All on this Mac") { action(.usePreset("on_this_mac")) }
                    .buttonStyle(JarvisButtonStyle(.secondary, height: 30, compact: true)).disabled(!enabled)
                Text("Every role on these models, offline mode on, and every job asks first.").font(Typeface.small).foregroundStyle(Palette.secondary)
            }
            if let confirm {
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(Array(confirm.lines.enumerated()), id: \.offset) { _, line in
                        Text(line).font(Typeface.body).foregroundStyle(Palette.text).fixedSize(horizontal: false, vertical: true)
                    }
                    HStack(spacing: 8) {
                        Button("Change") { action(.confirm) }.buttonStyle(JarvisButtonStyle(.primary, height: 30, compact: true))
                        Button("Cancel") { action(.cancel) }.buttonStyle(JarvisButtonStyle(.quiet, height: 30, compact: true))
                    }
                }
            }
            if let note {
                Text(note).font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
            }
            ForEach(LocalModel.kinds(of: status.models), id: \.kind) { kind in
                let rows = status.models.filter { $0.kind == kind.kind }
                if !rows.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(kind.title).font(Typeface.bodyStrong)
                        if kind.kind == "decision", let line = status.decisionLine {
                            HStack(alignment: .firstTextBaseline, spacing: 8) {
                                Circle().fill(line.ready ? Palette.done : Palette.stop).frame(width: 6, height: 6)
                                Text(line.text).font(Typeface.small).foregroundStyle(line.ready ? Palette.secondary : Palette.text)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            .accessibilityElement(children: .combine)
                        }
                        VStack(spacing: 0) {
                            ForEach(rows) { model in
                                LocalModelRow(model: model, inUse: status.inUse(model), progress: downloads[model.id], enabled: enabled, action: action)
                                if model.id != rows.last?.id { Divider().overlay(Palette.hairline) }
                            }
                        }
                        .card(radius: Radius.button + 4)
                    }
                }
            }
            Text("Nothing downloads until you press Download. Models go to ~/.cache/huggingface, or to Ollama.")
                .font(Typeface.small).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
        }
    }
}

struct LocalModelRow: View {
    let model: LocalModel
    let inUse: Bool
    let progress: ModelProgress?
    let enabled: Bool
    let action: (LocalModelAction) -> Void

    /// The model's state with what this app saw since the brain's last settings message.
    private var state: String {
        switch progress?.state {
        case "downloading": "downloading"
        case "done": "installed"
        default: model.state
        }
    }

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
                if state == "missing" || state == "downloading", let command = model.command {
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
            Text("Downloading…").font(Typeface.small).foregroundStyle(Palette.secondary)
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
