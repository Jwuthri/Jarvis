import CoreGraphics
import Foundation

/// How the sonar moves.
public enum SonarMode: String, Sendable, CaseIterable {
    /// Nothing runs and Jarvis does not listen: rings and ticks only.
    case idle
    /// A job uses an app: the beam turns and lights the places Jarvis's pointer acted.
    case sweep
    /// Jarvis listens or waits for your voice: rings rise from the centre.
    case pulse
}

/// One place Jarvis's pointer acted, in dial units (-1...1 from the centre, y down).
public struct SonarContact: Sendable, Equatable {
    public let x: Double
    public let y: Double
    /// 1 for the newest contact, less for older ones.
    public let strength: Double

    public init(x: Double, y: Double, strength: Double) {
        self.x = x
        self.y = y
        self.strength = strength
    }
}

/// What the sonar shows: only what the brain reported. Contacts come from the cursor messages of the job
/// that runs now, placed inside the frame of their target window (or of the screen, in drive mode, where
/// the brain sends no window).
public struct SonarReading: Sendable, Equatable {
    public let mode: SonarMode
    public let title: String
    public let line: String
    public let contacts: [SonarContact]
    /// The target window (or the screen) in dial units, or nil without contacts.
    public let frame: CGRect?

    public init(mode: SonarMode, title: String, line: String, contacts: [SonarContact], frame: CGRect?) {
        self.mode = mode
        self.title = title
        self.line = line
        self.contacts = contacts
        self.frame = frame
    }

    public static let maxContacts = 12
    /// The frame fits in the square inscribed in the dial's range rings.
    public static let inscribed = 0.62
    /// The faintest contact; the newest is 1.
    public static let oldestStrength = 0.3

    /// The sonar for the session as it is now.
    @MainActor
    public static func reading(_ model: SessionModel, screen: CGSize?) -> SonarReading {
        let mode = mode(model)
        guard mode == .sweep, let job = model.job else {
            let words = switch mode {
            case .pulse: ("Listening", model.brainLive == "standby" ? "Waiting for your voice." : "Speak when you like.")
            default: ("Quiet", "No job runs.")
            }
            return SonarReading(mode: mode, title: words.0, line: words.1, contacts: [], frame: nil)
        }
        let title = job.app.map { "Working in \($0)" } ?? (job.dryRun ? "Looking at your screen" : "Working on your screen")
        let trail = model.cursorTrail.filter { $0.jobId == job.id }
        let line: String
        if let last = trail.last {
            let action = last.text.prefix(1).uppercased() + last.text.dropFirst()
            line = last.mode == "background" ? "\(action). Your pointer stays free." : String(action)
        } else {
            line = "Getting ready."
        }
        let placed = contacts(trail, screen: screen)
        return SonarReading(mode: .sweep, title: title, line: line, contacts: placed.contacts, frame: placed.frame)
    }

    /// Sweep while a control job runs; pulse while Jarvis listens or waits in standby; else idle.
    @MainActor
    public static func mode(_ model: SessionModel) -> SonarMode {
        if model.controlRunning { return .sweep }
        guard model.connected, model.liveRequested, !model.halted else { return .idle }
        return ["listening", "hearing", "standby"].contains(model.brainLive) ? .pulse : .idle
    }

    /// The newest contacts, newest brightest, each at its place inside the frame of its window (or of the
    /// screen when the brain sent no window); the frame is the newest contact's.
    public static func contacts(_ trail: [JarvisCursor], screen: CGSize?) -> (contacts: [SonarContact], frame: CGRect?) {
        let placeable = trail.suffix(maxContacts).compactMap { cursor -> (CGRect, CGPoint)? in
            if let window = cursor.window, window.w > 0, window.h > 0 {
                return (CGRect(x: window.x, y: window.y, width: window.w, height: window.h), CGPoint(x: cursor.x, y: cursor.y))
            }
            if let screen, screen.width > 0, screen.height > 0 {
                return (CGRect(origin: .zero, size: screen), CGPoint(x: cursor.x, y: cursor.y))
            }
            return nil
        }
        guard let newest = placeable.last else { return ([], nil) }
        let count = placeable.count
        let contacts = placeable.enumerated().map { index, item -> SonarContact in
            let frame = frame(for: item.0.size)
            let rx = min(1, max(0, (item.1.x - item.0.minX) / item.0.width))
            let ry = min(1, max(0, (item.1.y - item.0.minY) / item.0.height))
            let strength = count == 1 ? 1 : oldestStrength + (1 - oldestStrength) * Double(index) / Double(count - 1)
            return SonarContact(x: frame.minX + rx * frame.width, y: frame.minY + ry * frame.height, strength: strength)
        }
        return (contacts, frame(for: newest.0.size))
    }

    /// A rectangle of `size`'s shape, centred, as large as fits in the inscribed square.
    public static func frame(for size: CGSize) -> CGRect {
        let side = 2 * inscribed
        let scale = side / max(size.width, size.height)
        let width = size.width * scale, height = size.height * scale
        return CGRect(x: -width / 2, y: -height / 2, width: width, height: height)
    }
}
