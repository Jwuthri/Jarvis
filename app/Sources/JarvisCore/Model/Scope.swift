import CoreGraphics
import Foundation

/// The scope card: while a control job runs, a radar with Jarvis's pointer as the bright contact and the
/// place it acted before as the faint one, inside the target window. It shows only what the brain
/// reported, from the `cursor` messages of the job that runs now. With no control job it has no contact.
public struct ScopeReading: Sendable, Equatable {
    public let title: String
    public let line: String
    /// Jarvis's pointer now, in dial units (-1...1 from the centre, y down), or nil before it moves.
    public let contact: CGPoint?
    /// The place it acted before, or nil.
    public let previous: CGPoint?

    public init(title: String, line: String, contact: CGPoint?, previous: CGPoint?) {
        self.title = title
        self.line = line
        self.contact = contact
        self.previous = previous
    }

    /// The window (or the screen) fits in the square inscribed in the dial's middle ring.
    public static let inscribed = 0.62
    /// The places kept: the pointer now and the one before.
    public static let trailLength = 2

    /// The scope while no job uses an app: the sweep turns over an empty dial.
    public static let idle = ScopeReading(title: "No app in use", line: "Jarvis's pointer shows here while it works in an app.", contact: nil, previous: nil)

    /// The scope for the session: the control job's, or the idle one when no control job runs.
    @MainActor
    public static func card(_ model: SessionModel, screen: CGSize?) -> ScopeReading {
        reading(model, screen: screen) ?? idle
    }

    /// The scope for the session, or nil when no control job runs.
    @MainActor
    public static func reading(_ model: SessionModel, screen: CGSize?) -> ScopeReading? {
        guard model.controlRunning, let job = model.job else { return nil }
        let title = job.app.map { "Working in \($0)" } ?? "Working on your screen"
        let trail = model.cursorTrail.filter { $0.jobId == job.id }
        guard let now = trail.last else {
            return ScopeReading(title: title, line: "Getting ready.", contact: nil, previous: nil)
        }
        let at = position(now)
        let line = now.mode == "background"
            ? "Its own pointer is at \(Int(at.x.rounded())), \(Int(at.y.rounded())). Yours stays free."
            : "Its pointer is at \(Int(at.x.rounded())), \(Int(at.y.rounded()))."
        let before = trail.dropLast().last
        return ScopeReading(
            title: title, line: line,
            contact: contact(now, screen: screen), previous: before.flatMap { contact($0, screen: screen) }
        )
    }

    /// The pointer inside its window (window points from the top left), or on the screen without one.
    public static func position(_ cursor: JarvisCursor) -> CGPoint {
        guard let window = cursor.window else { return CGPoint(x: cursor.x, y: cursor.y) }
        return CGPoint(x: cursor.x - window.x, y: cursor.y - window.y)
    }

    /// Where a pointer shows on the dial: its place in the window (or the screen, in drive mode), the
    /// window fitted to the inscribed square with its shape kept, clamped to the window.
    public static func contact(_ cursor: JarvisCursor, screen: CGSize?) -> CGPoint? {
        let rect: CGRect
        if let window = cursor.window, window.w > 0, window.h > 0 {
            rect = CGRect(x: window.x, y: window.y, width: window.w, height: window.h)
        } else if let screen, screen.width > 0, screen.height > 0 {
            rect = CGRect(origin: .zero, size: screen)
        } else {
            return nil
        }
        let scale = 2 * inscribed / max(rect.width, rect.height)
        let rx = min(1, max(0, (cursor.x - rect.minX) / rect.width)) - 0.5
        let ry = min(1, max(0, (cursor.y - rect.minY) / rect.height)) - 0.5
        return CGPoint(x: rx * rect.width * scale, y: ry * rect.height * scale)
    }
}
