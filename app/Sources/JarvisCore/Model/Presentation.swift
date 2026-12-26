import CoreGraphics
import Foundation

// What the capsule, the console's orb block and the meter show, worked out from the session as plain values.
// The views only draw these, so every rule here is unit tested.

/// Jarvis's face: how the orb moves.
public enum OrbMood: String, Sendable, CaseIterable {
    case standby, listening, working, speaking, asking
}

/// The one button a paused capsule offers.
public enum CapsuleAction: Equatable, Sendable {
    case start, resume, resumeAtCap, restartBrain, reconnect, answer

    public var title: String {
        switch self {
        case .start: "Start"
        case .resume, .resumeAtCap: "Resume"
        case .restartBrain: "Restart"
        case .reconnect: "Reconnect"
        case .answer: "Answer"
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

    /// One word for the kind of capsule, without its words: standby, listening, speaking, working, asking
    /// or paused.
    public var kindName: String {
        switch self {
        case .standby: "standby"
        case .listening: "listening"
        case .speaking: "speaking"
        case .working: "working"
        case .asking: "asking"
        case .paused: "paused"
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
        if questions.contains(where: { !$0.answered }) { return .paused("A job asks you something.", action: .answer) }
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

    /// True when Start can begin a session: the brain is connected, and no session runs or is starting.
    public var canStart: Bool { connected && !liveRequested && !starting && !stopping }

    /// True when a click on the orb starts a session: Start can begin one, and nothing else (a stop, a
    /// cost limit, a question) is what the capsule shows.
    public var orbStarts: Bool {
        if case .paused(_, action: .start) = capsule { return canStart }
        return false
    }

    /// The words of the reply Jarvis is speaking: the newest model line.
    public var spokenText: String {
        transcript.last(where: { $0.role == .model && $0.image == nil })?.text ?? ""
    }
}

/// The console's orb block: the state label and the caption line under the orb.
public struct ConsoleHeading: Equatable, Sendable {
    public let label: String
    public let line: String

    public init(label: String, line: String) {
        self.label = label
        self.line = line
    }

    /// The longest caption line: about three lines of the console's 20 pt type.
    public static let maxCharacters = 96

    /// The caption while no session runs, where a click on the orb starts one.
    public static let orbStartsLine = "Not listening. Click the orb to start."

    /// The board's four states: Standby, Listening (your words), Working (the job's step), Speaking
    /// (Jarvis's words). A question and a pause keep the capsule's own words; where the orb is a button
    /// (`orbStarts`), the pause of no session says that a click on the orb starts one.
    @MainActor
    public static func of(_ model: SessionModel, orbStarts: Bool = false) -> ConsoleHeading {
        switch model.capsule {
        case .paused(_, action: .start) where orbStarts && model.orbStarts:
            ConsoleHeading(label: "Paused", line: orbStartsLine)
        case .standby(let text):
            switch model.brainLive {
            case "standby": ConsoleHeading(label: "Standby", line: "Say something and I wake up.")
            case "thinking": ConsoleHeading(label: "Working", line: text)
            default: ConsoleHeading(label: "Standby", line: text)
            }
        case .listening:
            // Your words while you speak; nothing once Jarvis has answered them.
            ConsoleHeading(label: "Listening", line: model.transcript.last.map { $0.role == .user ? Caption.live($0.text, maxCharacters: maxCharacters) : "" } ?? "")
        case .speaking:
            ConsoleHeading(label: "Speaking", line: Caption.live(model.spokenText, maxCharacters: maxCharacters))
        case .working(_, _, let step, _, _, _): ConsoleHeading(label: "Working", line: step)
        case .asking(let card): ConsoleHeading(label: "Asking", line: card.title ?? card.question)
        case .paused(let text, _): ConsoleHeading(label: "Paused", line: text)
        }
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
    /// Today's spending in the board's rows (Voice, Jobs, Apps, Looking, then any other role that spent
    /// something), or nil when the brain sends no split: the card then keeps the Today and This hour rows.
    public let roles: [MeterRole]?
    /// False before the brain has reported, when the app does not know the day cap either: the cap is
    /// left to the brain's settings file.
    public private(set) var capKnown = true

    public init(_ usage: Usage) {
        today = MeterRow(title: "Today", used: usage.usdToday, cap: usage.capDayUsd, estimated: usage.estimated)
        hour = MeterRow(title: "This hour", used: usage.usdHour, cap: usage.capHourUsd, estimated: usage.estimated)
        level = Display.usage(usage).level
        let lit = Meter.litSegments(today.fraction)
        roles = usage.usdTodayByRole.map { MeterRole.rows($0, today: usage.usdToday, lit: lit) }
    }

    /// The meter before the brain has sent any usage: the same card with an empty ring and the board's
    /// four rows at $0.00, against the day cap the user chose (`dayCap`, 0 for no cap), or against no
    /// known cap when the cap is left to the brain's settings file (nil).
    public static func beforeUsage(dayCap: Double?) -> MeterReading {
        let zero = Usage(usdSession: 0, usdHour: 0, usdToday: 0, capHourUsd: 0, capDayUsd: dayCap ?? 0, estimated: false, usdTodayByRole: [:])
        var reading = MeterReading(zero)
        reading.capKnown = dayCap != nil
        return reading
    }

    /// The ring's text: today's share of the day cap, "no cap", or the amount when the cap is not known.
    public var percentText: String {
        guard capKnown else { return Meter.usd(today.used) }
        guard let fraction = today.fraction else { return "no cap" }
        return "\(Int((fraction * 100).rounded()))%"
    }

    /// The line under "Today": the amount against the cap, or the words for nothing spent when the cap
    /// is not known.
    public var todayText: String {
        capKnown ? today.text : "Nothing spent yet"
    }

    public var accessibilityLabel: String {
        guard capKnown else { return "Nothing spent yet today." }
        guard let fraction = today.fraction else { return "No daily cost cap. \(today.text) today." }
        return "\(Int((fraction * 100).rounded())) percent of today's cap used: \(today.text)"
    }
}

/// One row of the meter's card: a role's colour, name, share bar and amount, and its run of lit ring
/// segments.
public struct MeterRole: Equatable, Sendable {
    /// The role whose colour the row has: voice, worker, control, vision, summary, unknown, or another
    /// name the brain sent.
    public let key: String
    public let title: String
    public let usd: Double
    /// The share of today's spending, for the row's bar.
    public let share: Double
    public let segments: Int

    public var text: String { Meter.usd(usd) }

    /// The board's four rows always, with what the brain did not list at $0.00; then memory, what was
    /// spent before the split was kept, and any role the app does not know, each only above zero.
    static func rows(_ split: [String: Double], today: Double, lit: Int) -> [MeterRole] {
        func amount(_ keys: String...) -> Double { keys.reduce(0) { $0 + max(0, split[$1] ?? 0) } }
        var rows: [(key: String, title: String, usd: Double)] = [
            ("voice", "Voice", amount("voice", "talk")),
            ("worker", "Jobs", amount("worker")),
            ("control", "Apps", amount("control")),
            ("vision", "Looking", amount("vision")),
        ]
        let known: Set = ["voice", "talk", "worker", "control", "vision", "summary", "unknown"]
        let others = split.keys.filter { !known.contains($0) }.sorted().map { ($0, $0.prefix(1).uppercased() + $0.dropFirst()) }
        // "unknown" is what today spent before the split by role was kept: no role can be shown for it.
        for (key, title) in [("summary", "Memory"), ("unknown", "Earlier today")] + others where amount(key) > 0 {
            rows.append((key, title, amount(key)))
        }
        let segments = Meter.share(lit, among: rows.map(\.usd))
        return zip(rows, segments).map { row, count in
            MeterRole(key: row.key, title: row.title, usd: row.usd, share: today > 0 ? min(1, row.usd / today) : 0, segments: count)
        }
    }
}

public enum Meter {
    public static let segments = 48

    public static func usd(_ value: Double) -> String { String(format: "$%.2f", value) }

    /// Splits `lit` segments between amounts in proportion (largest remainder), so the parts add up to
    /// `lit`; an amount above zero keeps at least one segment while there are enough to go round.
    public static func share(_ lit: Int, among amounts: [Double]) -> [Int] {
        let total = amounts.reduce(0) { $0 + max(0, $1) }
        guard lit > 0, total > 0 else { return amounts.map { _ in 0 } }
        let exact = amounts.map { max(0, $0) / total * Double(lit) }
        var parts = exact.map { Int($0.rounded(.down)) }
        let spent = amounts.filter { $0 > 0 }.count
        if lit >= spent {
            for index in parts.indices where amounts[index] > 0 && parts[index] == 0 { parts[index] = 1 }
        }
        // Hand out what is left by the largest remainder; take back any excess from the largest parts.
        var left = lit - parts.reduce(0, +)
        let byRemainder = exact.indices.sorted { exact[$0] - Double(parts[$0]) > exact[$1] - Double(parts[$1]) }
        var cursor = 0
        while left > 0 {
            parts[byRemainder[cursor % byRemainder.count]] += 1
            cursor += 1
            left -= 1
        }
        while left < 0, let largest = parts.indices.max(by: { parts[$0] < parts[$1] }) {
            parts[largest] -= 1
            left += 1
        }
        return parts
    }

    /// How many of `count` ring segments are lit for a share: none for no cap, all at or past the cap,
    /// and at least one once anything was spent.
    public static func litSegments(_ fraction: Double?, count: Int = segments) -> Int {
        guard let fraction, fraction > 0 else { return 0 }
        return min(count, max(1, Int((fraction * Double(count)).rounded(.down))))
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
