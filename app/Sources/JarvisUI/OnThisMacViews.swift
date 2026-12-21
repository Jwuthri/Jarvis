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

/// The console's view of the programs on this Mac, in the brain's words.
struct LocalStatusSection: View {
    let status: BrainStatus
    let localVoice: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Text("On this Mac").sectionLabel()
                if status.offline == true { OfflineMark() }
            }
            VStack(alignment: .leading, spacing: 6) {
                if let line = status.serverLine { statusLine(line, ready: status.server?.reachable == true) }
                if let refused = status.refusedLine { statusLine(refused, ready: nil) }
                if localVoice, let speech = status.appleSpeech {
                    statusLine(speech.ready ? "Apple speech is ready." : speech.reason ?? "Apple speech is not ready.", ready: speech.ready)
                }
                ForEach(status.unavailableRoles) { role in
                    statusLine("\(BrainStatus.roleTitle(role.role)): \(role.reason ?? "not available")", ready: false)
                }
            }
            if let heading = status.egressHeading, let egress = status.egress {
                EgressLines(heading: heading, lines: egress.lines, offline: egress.offline)
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .card(radius: Radius.insetCard, fill: Palette.inset)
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

    /// Whether the section has anything to say.
    static func shows(_ status: BrainStatus) -> Bool {
        status.server != nil || status.egress != nil || status.offline == true || !status.unavailableRoles.isEmpty
    }
}
