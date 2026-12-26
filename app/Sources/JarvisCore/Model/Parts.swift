import Foundation

/// The parts of the UI state, kept as plain values so views can be replaced without touching the logic.

public enum LinkStatus: Equatable, Sendable {
    case connecting
    case open
    case reconnecting(inSeconds: Double)
    case failed(String)
}

public enum BrainProcessStatus: Equatable, Sendable {
    case notStarted
    case starting
    case running
    case restarting(inSeconds: Double, reason: String)
    case stopped(String)
}

public struct TranscriptLine: Identifiable, Equatable, Sendable {
    public enum Role: String, Sendable { case user, model, typed, system }

    public let id: String
    public let role: Role
    public var text: String
    public var final: Bool
    public var cut: Bool
    /// A bounded JPEG preview. File paths are never accepted from the model.
    public var image: Data? = nil

    /// A model line that is not final is still being spoken: shown dimmer, never as said.
    public var speaking: Bool { role == .model && !final && !cut }
    /// A finished user line in which the provider heard no words.
    public var noWords: Bool { role == .user && final && !cut && text.trimmingCharacters(in: .whitespaces).isEmpty }

    public var who: String {
        switch role {
        case .user: "you"
        case .model: "jarvis"
        case .typed: "you (typed)"
        case .system: "note"
        }
    }
}

public struct JobView: Equatable, Sendable {
    public enum State: String, Sendable { case waiting, running, done, failed, stopped }

    public var id: String
    public var state: State
    public var access: String
    public var dryRun: Bool
    /// The one app a background control job works in.
    public var app: String?
    /// How the job was allowed: "click", "session" or "setting" (nil for a read job).
    public var approval: String?
    public var goal: String
    public var notes: [String]
    public var result: String?
    public var costUsd: Double?
    /// When the job started, on the model's clock; the elapsed time counts from it while it is live.
    public var startedAt: Double
    public var elapsedS: Double
    public var stopping = false
    public var undo = false
    public var undoing = false
    public var undoneText: String?

    public var isLive: Bool { state == .waiting || state == .running }
    public var isEnded: Bool { !isLive }
    public var isControl: Bool { access == "control" }

    public var stateText: String {
        let text = switch state {
        case .waiting: "Waiting for your OK"
        case .running: "Working"
        case .done: "Done"
        case .failed: "Failed"
        case .stopped: "Stopped"
        }
        return app.map { "\(text) in \($0)" } ?? text
    }

    /// How a job that did not need a click was allowed, or nil.
    public var approvalText: String? {
        switch approval {
        case "session": "allowed for this session"
        case "setting": "allowed by the approval setting"
        default: nil
        }
    }

    public var accessText: String {
        if isControl && dryRun { return "dry run: shows what it would do" }
        if isControl, let app { return "works in \(app) with its own pointer" }
        switch access {
        case "read": return "read-only"
        case "write": return "can change files"
        case "control": return "controls this Mac"
        default: return "access \(access)"
        }
    }

    public func elapsed(now: Double) -> Double { isLive ? max(0, now - startedAt) : elapsedS }

    /// Whether Undo changes is shown (also while the undo is being sent).
    public var showsUndo: Bool { isEnded && (undo || undoing) }
}

public struct ConfirmCard: Identifiable, Equatable, Sendable {
    public enum Answer: Equatable, Sendable {
        case yes(session: Bool)
        case no
    }

    public let id: String
    public let jobId: String?
    public let action: String
    public let question: String
    public let deadline: Double
    /// When the card opened, for the countdown ring.
    public let openedAt: Double
    /// Allow stays disabled until this time, so a click meant for something else cannot land on it.
    public let armedAt: Double
    public let dryRun: Bool
    /// The one app of a background control job, when the job's waiting phase named it.
    public let app: String?
    /// The card also offers "Allow for this session".
    public let offersSession: Bool
    public var answer: Answer?

    public var isControl: Bool { action == "worker.control" || action == "worker.control.step" }
    public var title: String? {
        guard isControl else { return nil }
        if action == "worker.control.step" { return "Allow this action?" }
        if dryRun { return "Look at your screen? Dry run: nothing is clicked." }
        return app.map { "Work in \($0) with my own pointer?" } ?? "Use your mouse and keyboard?"
    }
    /// The label of the button that allows this job only.
    public var allowLabel: String {
        if offersSession || action == "worker.control.step" { return "Allow once" }
        guard isControl else { return "Allow" }
        return dryRun ? "Allow dry run" : "Allow control"
    }

    public func secondsLeft(now: Double) -> Int { max(0, Int((deadline - now).rounded(.up))) }

    public func status(now: Double) -> String {
        switch answer {
        case .yes(let session): session ? "Allowed for this session: starting..." : "Allowed: starting..."
        case .no: "Denied"
        case nil: "\(secondsLeft(now: now)) s left"
        }
    }
}

public struct QuestionCard: Identifiable, Equatable, Sendable {
    public let id: String
    public let jobId: String
    public let text: String
    public let deadline: Double
    public var answered = false
}

public struct MemoryPanelState: Equatable, Sendable {
    public var open = false
    /// The last memory.items list, or nil before the first answer.
    public var items: [MemoryItem]?
    public var loading = false
    public var deleting: Set<String> = []
    /// Why the brain refused the last request (memory off, a control job running).
    public var refusal: String?

    public func status(connected: Bool) -> String {
        if let refusal { return refusal }
        guard let items else { return loading ? "Loading..." : connected ? "" : "Not connected to the brain." }
        if items.isEmpty { return "Jarvis remembers nothing yet." }
        return "\(items.count) \(items.count == 1 ? "fact" : "facts")"
    }
}

public enum SourceState: Equatable, Sendable {
    case off
    case starting
    case on(label: String)

    public var isOn: Bool { if case .on = self { true } else { false } }
}

/// What is shared: one window, or a whole display. Sent to the brain as media.state's `share`.
public enum ShareKind: String, Sendable, Equatable, CaseIterable, Identifiable {
    case screen
    case window

    public var id: String { rawValue }
    /// The default share mode (Settings, Privacy): listed first in the share menu.
    public static let defaultsKey = "JarvisShareMode"

    public static func saved(in defaults: UserDefaults) -> ShareKind {
        defaults.string(forKey: defaultsKey).flatMap(ShareKind.init(rawValue:)) ?? .screen
    }

    public var title: String { self == .screen ? "Whole screen" : "One window" }

    /// The one line under the choice in Settings.
    public var note: String {
        switch self {
        case .screen: "Leaves out Jarvis and apps like password managers, and pauses while one is in front."
        case .window: "Jarvis sees only the window you pick each time."
        }
    }
}

/// A display the user can share whole.
public struct ShareDisplay: Equatable, Sendable {
    public var id: UInt32
    public var name: String

    public init(id: UInt32, name: String) {
        self.id = id
        self.name = name
    }
}

/// What the user picked in the share menu: a window (in the system's picker) or a display.
public enum ShareTarget: Equatable, Sendable {
    case window
    /// id 0: the main display.
    case display(id: UInt32)
}

/// One item of the share menu.
public struct ShareChoice: Equatable, Sendable {
    public var title: String
    public var target: ShareTarget

    /// "Whole screen" (one "Whole screen: <name>" per display when there are several) and "One window…",
    /// the default share mode first.
    public static func all(displays: [ShareDisplay], preferred: ShareKind = .screen) -> [ShareChoice] {
        let screens = displays.count > 1
            ? displays.map { ShareChoice(title: "Whole screen: \($0.name)", target: .display(id: $0.id)) }
            : [ShareChoice(title: "Whole screen", target: .display(id: displays.first?.id ?? 0))]
        let window = ShareChoice(title: "One window…", target: .window)
        return preferred == .screen ? screens + [window] : [window] + screens
    }
}

/// A shared window or display as the capture reports it.
public struct ShareInfo: Equatable, Sendable {
    public var label: String
    public var width: Int?
    public var height: Int?
    public var kind: ShareKind

    public init(label: String, width: Int?, height: Int?, kind: ShareKind = .window) {
        self.label = label
        self.width = width
        self.height = height
        self.kind = kind
    }
}

public struct LinkStats: Equatable, Sendable {
    public var rttMs: Double?
    public var underruns = 0
    public var bufferedMs = 0
    public var screenFrames = 0
    public var cameraFrames = 0
}

/// What the audio and capture threads need to know, set by the model on every change.
public struct LiveGate: Equatable, Sendable {
    /// Mic audio is uploaded.
    public var upload = false
    /// Window and camera frames may be queued.
    public var frames = false
    /// STOP: voice is dropped.
    public var halted = false

    public init(upload: Bool = false, frames: Bool = false, halted: Bool = false) {
        self.upload = upload
        self.frames = frames
        self.halted = halted
    }
}

/// Jarvis's own cursor during a control job, in the protocol's global points (origin at the top-left
/// corner of the main display, y down).
public struct JarvisCursor: Equatable, Sendable {
    public var jobId: String
    public var mode: String
    public var x: Double
    public var y: Double
    public var label: String
    /// Set once the action ended: "done", "refused" or "failed".
    public var outcome: String?
    /// The target window of a background job.
    public var window: CursorWindow?

    /// Only in background mode is Jarvis's pointer the one place the action shows. In drive and dry-run
    /// modes the job takes full-screen screenshots, so the overlay stays small and wordless there.
    public var showsLabel: Bool { mode == "background" }

    /// The text next to the pointer.
    public var text: String {
        switch outcome {
        case "refused": "\(label) (refused)"
        case "failed": "\(label) (failed)"
        default: label
        }
    }
}

/// The approvals of one access level, which approval.revoke takes back together.
public struct ApprovalGroup: Equatable, Sendable, Identifiable {
    public let access: String
    public let lines: [String]

    public var id: String { access }
    public var takeBackLabel: String { access == "control" ? "Take back (apps)" : "Take back (files)" }

    /// The approvals grouped by access level, in the order the brain listed them.
    public static func groups(_ approvals: [Approval]) -> [ApprovalGroup] {
        var order: [String] = []
        var lines: [String: [String]] = [:]
        for approval in approvals {
            if lines[approval.access] == nil { order.append(approval.access) }
            let line = approval.until == "setting" ? "\(approval.text) (by setting)" : approval.text
            lines[approval.access, default: []].append(line)
        }
        return order.map { ApprovalGroup(access: $0, lines: lines[$0]!) }
    }
}
