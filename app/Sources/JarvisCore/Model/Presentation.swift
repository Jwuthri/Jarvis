import CoreGraphics
import Foundation

// What the capsule, the orb, the meter and the scope show, worked out from the session as plain values.
// The views only draw these, so every rule here is unit tested.

/// Jarvis's face: how the orb moves.
public enum OrbMood: String, Sendable, CaseIterable {
    case standby, listening, working, speaking, asking
}

/// The one button a paused capsule offers.
public enum CapsuleAction: Equatable, Sendable {
    case start, resume, resumeAtCap, restartBrain, reconnect, openTranscript

    public var title: String {
        switch self {
        case .start: "Start"
        case .resume, .resumeAtCap: "Resume"
        case .restartBrain: "Restart"
        case .reconnect: "Reconnect"
        case .openTranscript: "Open"
        }
    }
}

/// The capsule under the menu bar shows exactly one of these.
public enum CapsuleState: Equatable, Sendable {
    case standby(String)
    case listening
    case speaking(caption: String)
    case working(jobId: String, app: String?, step: String, startedAt: Double, elapsedS: Double, stopping: Bool)
    case asking(ConfirmCard)
    case paused(String, action: CapsuleAction?)

    public var mood: OrbMood {
        switch self {
        case .standby, .paused: .standby
        case .listening: .listening
        case .speaking: .speaking
        case .working: .working
        case .asking: .asking
        }
    }

    /// What VoiceOver announces when the capsule changes to this state.
    public var announcement: String {
        switch self {
        case .standby(let text), .paused(let text, _): "Jarvis: \(text)"
        case .listening: "Jarvis is listening"
        case .speaking: "Jarvis is speaking. Press space to cut it off."
        case .working(_, let app, let step, _, _, _): app.map { "Jarvis is working in \($0): \(step)" } ?? "Jarvis is working: \(step)"
        case .asking(let card): "Jarvis asks: \(card.title ?? card.question)"
        }
    }

    /// Whether two states show the same kind of capsule (a new caption or step is not a change of state).
    public func sameKind(as other: CapsuleState) -> Bool {
        switch (self, other) {
        case (.standby, .standby), (.listening, .listening), (.speaking, .speaking), (.working, .working), (.paused, .paused):
            true
        case (.asking(let a), .asking(let b)):
            a.id == b.id
        default:
            false
        }
    }
}

extension SessionModel {
    /// The capsule for the session as it is now. A question waiting for a click comes first, then
    /// whatever stops Jarvis from listening, then what Jarvis is doing.
    public var capsule: CapsuleState {
        if let card = confirms.first(where: { $0.answer == nil }) { return .asking(card) }
        if case .stopped = brainProcess { return .paused("I am not running.", action: .restartBrain) }
        if case .failed = link { return .paused("I lost the connection to my brain.", action: .reconnect) }
        guard connected else { return .paused("Starting…", action: nil) }
        if halted { return .paused("Stopped. Nothing runs.", action: .resume) }
        if brainLive == "capped" { return .paused("I stopped at your cost limit.", action: .resumeAtCap) }
        if questions.contains(where: { !$0.answered }) { return .paused("A job asks you something.", action: .openTranscript) }
        if brainLive == "speaking" { return .speaking(caption: Caption.live(spokenText)) }
        if let job, job.state == .running {
            return .working(
                jobId: job.id, app: job.app, step: job.notes.last ?? job.goal, startedAt: job.startedAt,
                elapsedS: job.elapsedS, stopping: job.stopping
            )
        }
        guard liveRequested else { return .paused("Not listening.", action: .start) }
        switch brainLive {
        case "listening", "hearing": return .listening
        case "thinking": return .standby("Thinking…")
        case "standby": return .standby("Standby. Say something.")
        default: return .standby("Getting ready…")
        }
    }

    /// The words of the reply Jarvis is speaking: the newest model line.
    public var spokenText: String {
        transcript.last(where: { $0.role == .model })?.text ?? ""
    }
}

/// The one line of live caption in the capsule.
public enum Caption {
    public static let maxCharacters = 64

    /// The end of what Jarvis is saying, so the newest words stay in view: at most `maxCharacters`,
    /// cut at a word and led by an ellipsis when longer.
    public static func live(_ text: String, maxCharacters: Int = maxCharacters) -> String {
        let words = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        guard words.count > maxCharacters else { return words }
        let tail = words.suffix(maxCharacters - 1)
        // A tail that starts inside a word drops that piece, unless the tail is one word.
        let startsAWord = words[words.index(before: tail.startIndex)] == " "
        if !startsAWord, let space = tail.firstIndex(of: " "), tail.index(after: space) < tail.endIndex {
            return "…" + tail[tail.index(after: space)...]
        }
        return "…" + tail
    }
}

/// Times and the confirmation countdown, in tabular figures.
public enum TimeText {
    /// "0:42", "12:05" or "1:02:03".
    public static func elapsed(_ seconds: Double) -> String {
        let total = max(0, Int(seconds))
        let hours = total / 3600, minutes = (total % 3600) / 60, rest = total % 60
        return hours > 0 ? String(format: "%d:%02d:%02d", hours, minutes, rest) : String(format: "%d:%02d", minutes, rest)
    }

    /// The seconds a confirmation card has left: "60 s".
    public static func countdown(_ card: ConfirmCard, now: Double) -> String { "\(card.secondsLeft(now: now)) s" }

    /// The share of the card's time that is left, 1 when it opened and 0 at its deadline.
    public static func countdownFraction(_ card: ConfirmCard, now: Double) -> Double {
        let total = card.deadline - card.openedAt
        guard total > 0 else { return 0 }
        return min(1, max(0, (card.deadline - now) / total))
    }
}

/// One line of the cost meter: the money spent against one cap.
public struct MeterRow: Equatable, Sendable {
    public let title: String
    public let used: Double
    public let cap: Double
    public let estimated: Bool

    /// The share of the cap spent (above 1 past the cap), or nil without a cap.
    public var fraction: Double? { cap > 0 ? used / cap : nil }

    public var text: String {
        let spent = (estimated ? "est. " : "") + Meter.usd(used)
        return cap > 0 ? "\(spent) of \(Meter.usd(cap))" : "\(spent), no cap"
    }
}

/// The cost meter: a segmented ring for today's share of the day cap, and the two rows the brain
/// sends figures for. The brain gives no split by role, so none is drawn.
public struct MeterReading: Equatable, Sendable {
    public let today: MeterRow
    public let hour: MeterRow
    public let level: Display.Level

    public init(_ usage: Usage) {
        today = MeterRow(title: "Today", used: usage.usdToday, cap: usage.capDayUsd, estimated: usage.estimated)
        hour = MeterRow(title: "This hour", used: usage.usdHour, cap: usage.capHourUsd, estimated: usage.estimated)
        level = Display.usage(usage).level
    }

    /// The ring's text: today's share of the day cap, or "no cap".
    public var percentText: String {
        guard let fraction = today.fraction else { return "no cap" }
        return "\(Int((fraction * 100).rounded()))%"
    }

    public var accessibilityLabel: String {
        guard let fraction = today.fraction else { return "No daily cost cap. \(today.text) today." }
        return "\(Int((fraction * 100).rounded())) percent of today's cap used: \(today.text)"
    }
}

public enum Meter {
    public static let segments = 48

    public static func usd(_ value: Double) -> String { String(format: "$%.2f", value) }

    /// How many of `count` ring segments are lit for a share: none for no cap, all at or past the cap,
    /// and at least one once anything was spent.
    public static func litSegments(_ fraction: Double?, count: Int = segments) -> Int {
        guard let fraction, fraction > 0 else { return 0 }
        return min(count, max(1, Int((fraction * Double(count)).rounded(.down))))
    }
}

/// The scope: while a control job runs, a dial with one contact where Jarvis's own pointer is inside
/// the target window.
public struct ScopeReading: Equatable, Sendable {
    public let title: String
    public let line: String
    /// The contact in the dial, both axes in -1...1 from the centre (y down), or nil when the pointer's
    /// place in a window is not known. Never a guess.
    public let contact: CGPoint?

    /// The window is drawn as the square inscribed in the dial, so every contact stays inside the circle.
    public static let inscribed = 1 / 2.0.squareRoot()

    /// The scope for the running control job, or nil when none runs.
    public static func reading(job: JobView?, cursor: JarvisCursor?) -> ScopeReading? {
        guard let job, job.isControl, job.state == .running else { return nil }
        let title = job.app.map { "Working in \($0)" } ?? (job.dryRun ? "Looking at your screen" : "Working on your screen")
        let pointer = cursor.flatMap { $0.jobId == job.id ? $0 : nil }
        let line: String
        if let pointer {
            let action = pointer.text.prefix(1).uppercased() + pointer.text.dropFirst()
            line = pointer.mode == "background" ? "\(action). Your pointer stays free." : String(action)
        } else {
            line = "Getting ready."
        }
        return ScopeReading(title: title, line: line, contact: pointer.flatMap(contact))
    }

    /// Where `cursor` sits in the dial: its point relative to the target window, in the inscribed square.
    public static func contact(_ cursor: JarvisCursor) -> CGPoint? {
        guard let window = cursor.window, window.w > 0, window.h > 0 else { return nil }
        let rx = min(1, max(0, (cursor.x - window.x) / window.w))
        let ry = min(1, max(0, (cursor.y - window.y) / window.h))
        return CGPoint(x: (rx * 2 - 1) * inscribed, y: (ry * 2 - 1) * inscribed)
    }
}

/// Microphone and playback loudness as the 0...1 the orb and the waveform use.
public enum AudioLevel {
    /// Quieter than this is 0; louder than `ceilingDb` is 1.
    public static let floorDb = -60.0
    public static let ceilingDb = -12.0

    public static func level(rms: Float) -> Double {
        guard rms > 0 else { return 0 }
        let db = 20 * log10(Double(rms))
        return min(1, max(0, (db - floorDb) / (ceilingDb - floorDb)))
    }

    /// One step of a level meter: quick to rise, slow to fall.
    public static func follow(_ current: Double, toward target: Double, attack: Double = 0.6, release: Double = 0.15) -> Double {
        current + (target - current) * (target > current ? attack : release)
    }
}

/// The last levels, oldest first, for the capsule's waveform.
public struct LevelHistory: Equatable, Sendable {
    public let count: Int
    public private(set) var levels: [Double]

    public init(count: Int = 18) {
        self.count = count
        levels = Array(repeating: 0, count: count)
    }

    public mutating func push(_ level: Double) {
        levels.removeFirst()
        levels.append(min(1, max(0, level)))
    }
}

/// The transcript as blocks: each line with the jobs that started after it, as margin notes.
public struct TranscriptBlock: Identifiable, Equatable, Sendable {
    /// Nil for jobs that started before any line that is still kept.
    public let line: TranscriptLine?
    public let jobs: [JobView]

    public var id: String { line?.id ?? "jobs:" + jobs.map(\.id).joined(separator: ",") }

    /// Jobs go beside the line they were anchored to; a job whose line is no longer kept goes first.
    public static func blocks(_ lines: [TranscriptLine], jobs: [JobView], anchors: [String: String]) -> [TranscriptBlock] {
        let ids = Set(lines.map(\.id))
        var byLine: [String: [JobView]] = [:]
        var orphans: [JobView] = []
        for job in jobs {
            if let anchor = anchors[job.id], ids.contains(anchor) { byLine[anchor, default: []].append(job) } else { orphans.append(job) }
        }
        var blocks = orphans.isEmpty ? [] : [TranscriptBlock(line: nil, jobs: orphans)]
        blocks += lines.map { TranscriptBlock(line: $0, jobs: byLine[$0.id] ?? []) }
        return blocks
    }
}
