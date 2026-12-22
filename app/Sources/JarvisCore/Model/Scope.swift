import Foundation

/// One action of a control job, as the Scope card shows it: where it acted (global points), what the
/// brain called it, how it ended (nil while it runs), and the job frame it was decided on.
public struct ScopeStep: Equatable, Sendable {
    public var x: Double
    public var y: Double
    public var label: String
    /// "done", "refused" or "failed"; nil while the action runs.
    public var outcome: String?
    /// The `step` of the newest job frame when the action began, or nil before any frame.
    public var frame: Int?
    /// Its number in the job, from 1.
    public var number: Int
    /// What it acted on and what was expected of it, when the brain said so.
    public var about: String?
    /// What the user had last said when it began.
    public var asked: String?

    public init(x: Double, y: Double, label: String, outcome: String? = nil, frame: Int? = nil, number: Int = 1, about: String? = nil, asked: String? = nil) {
        self.x = x
        self.y = y
        self.label = label
        self.outcome = outcome
        self.frame = frame
        self.number = number
        self.about = about
        self.asked = asked
    }

    /// The brain's label as a title: "click at 512, 300" reads "Click at 512, 300", or "Click “Send” (button)"
    /// when the brain said what it is on.
    public var title: String {
        var text = label
        if let on = aboutParts.on { text = text.replacing(/\ at -?\d+, -?\d+$/, with: "") + " " + on }
        return text.prefix(1).uppercased() + text.dropFirst()
    }

    /// What was expected of it: "the message goes out".
    public var expected: String? { aboutParts.expected }

    private var aboutParts: (on: String?, expected: String?) {
        guard let about else { return (nil, nil) }
        let mark = about.hasPrefix("expected: ") ? "expected: " : "; expected: "
        guard let found = about.range(of: mark) else { return (about, nil) }
        let on = String(about[..<found.lowerBound])
        return (on.isEmpty ? nil : on, String(about[found.upperBound...]))
    }

    /// The first word of the label: "click", "type", "press", "scroll"…
    public var kind: String { String(label.split(separator: " ").first ?? "") }
}

/// The Scope card: while a control job runs, a lens on what is under Jarvis's pointer (the job's latest
/// frame, cropped around the action) and a strip of its steps; once it ended, the same steps to look back
/// at until the next job starts. It shows only what the brain sent for the current job.
public struct ScopeReading: Equatable, Sendable {
    public enum Phase: Sendable { case idle, working, done }

    public let phase: Phase
    public let title: String
    public let line: String
    public let steps: [ScopeStep]
    /// The job's frames still held, oldest first.
    public let frames: [JobFrame]

    public init(phase: Phase, title: String, line: String, steps: [ScopeStep] = [], frames: [JobFrame] = []) {
        self.phase = phase
        self.title = title
        self.line = line
        self.steps = steps
        self.frames = frames
    }

    /// The steps kept for one job, each with its frame of about 150 KB; older ones leave the strip.
    public static let stepLimit = 60

    public static let idle = ScopeReading(phase: .idle, title: "No app in use", line: "The lens shows what is under Jarvis's pointer while it works in an app.")

    /// The frame a step was decided on, if it is still held.
    public func frame(of step: ScopeStep) -> JobFrame? {
        guard let number = step.frame else { return nil }
        return frames.last { $0.step == number }
    }

    /// The scope for the session: the current control job's, or idle.
    @MainActor
    public static func card(_ model: SessionModel) -> ScopeReading {
        reading(model) ?? idle
    }

    /// The scope for the session, or nil when there is no control job to show.
    @MainActor
    public static func reading(_ model: SessionModel) -> ScopeReading? {
        guard let job = model.job, job.isControl else { return nil }
        let place = job.app.map { "in \($0)" } ?? "on your screen"
        let steps = model.scopeSteps
        if job.state == .running || job.state == .waiting {
            guard let now = steps.last else {
                return ScopeReading(phase: .working, title: "Working \(place)", line: "Getting ready.", frames: model.scopeFrames)
            }
            let line = now.title + (now.outcome.map { $0 == "done" ? "" : " (\($0))" } ?? "")
            return ScopeReading(phase: .working, title: "Working \(place)", line: line, steps: steps, frames: model.scopeFrames)
        }
        guard !steps.isEmpty else { return nil }
        let ended = switch job.state {
        case .done: "Done"
        case .stopped: "Stopped"
        default: "Failed"
        }
        let count = steps.count == 1 ? "1 step" : "\(steps.count) steps"
        return ScopeReading(
            phase: .done, title: "\(ended) \(place)", line: "\(count) in \(Int(job.elapsedS.rounded()))\u{00A0}s. Click a step to see it large.",
            steps: steps, frames: model.scopeFrames
        )
    }
}
