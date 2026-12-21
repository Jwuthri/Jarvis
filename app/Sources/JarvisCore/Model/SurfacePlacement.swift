import CoreGraphics

/// Where the capsule and the console go on the menu-bar screen, in AppKit's points (origin at the
/// bottom-left corner of the main display, y up).
///
/// Each panel is larger than what it draws by `margin` on every side: room for the shadow. The capsule
/// hangs from an anchor under the menu bar (under the camera notch when there is one); the console hangs
/// under the capsule. The console never leaves the screen's visible frame: when its content is taller
/// than the room under the capsule, the panel takes all of that room and the content scrolls inside.
public enum SurfacePlacement {
    /// The menu-bar screen, as the panels see it.
    public struct Screen: Equatable, Sendable {
        /// The whole screen.
        public var frame: CGRect
        /// The part the menu bar and the Dock leave free.
        public var visibleFrame: CGRect
        /// The middle of the camera notch's bottom edge, on a screen that has a notch.
        public var notchBottom: CGPoint?

        public init(frame: CGRect, visibleFrame: CGRect, notchBottom: CGPoint? = nil) {
            self.frame = frame
            self.visibleFrame = visibleFrame
            self.notchBottom = notchBottom
        }
    }

    /// Where the console goes.
    public struct Console: Equatable, Sendable {
        /// The panel's frame, inside the screen's visible frame.
        public var frame: CGRect
        /// The height the content has inside the margins: less than the content's own height when the
        /// content scrolls.
        public var contentHeight: CGFloat
        /// True when the content is taller than the room under the capsule.
        public var scrolls: Bool
    }

    /// Why the console cannot be placed.
    public enum Refusal: Error, Equatable, CustomStringConvertible {
        /// The content reported no usable size.
        case noSize(CGSize)
        /// The console is wider than the screen's visible frame.
        case tooWide(width: CGFloat, visibleWidth: CGFloat)
        /// No room is left under the capsule.
        case noRoom(top: CGFloat, visibleFrame: CGRect)

        public var description: String {
            switch self {
            case .noSize(let size): "the content reported no usable size (\(size.width) x \(size.height))"
            case .tooWide(let width, let visible): "the console (\(width) pt) is wider than the screen's visible frame (\(visible) pt)"
            case .noRoom(let top, let visible): "no room under the capsule: top \(top), visible frame \(visible)"
            }
        }
    }

    /// What a panel's frame is worked out from: the size its content measured, or a stated provisional
    /// size when the measure was unusable.
    public enum Content: Equatable, Sendable {
        case measured(CGSize)
        case provisional(CGSize)
    }

    /// True for a size a panel can be given: finite, and wider and taller than zero.
    public static func isUsable(_ size: CGSize) -> Bool {
        size.width.isFinite && size.height.isFinite && size.width > 0 && size.height > 0
    }

    /// The measured size when it is usable, else `provisional`, so a panel is never given an empty frame.
    public static func content(measured: CGSize, provisional: CGSize) -> Content {
        isUsable(measured) ? .measured(measured) : .provisional(provisional)
    }

    /// The top-centre point the capsule hangs from: `gap` under the notch when the screen has one, else
    /// `gap` under the menu bar, centred on the screen.
    public static func anchor(on screen: Screen, gap: CGFloat) -> CGPoint {
        if let notch = screen.notchBottom { return CGPoint(x: notch.x, y: notch.y - gap) }
        return CGPoint(x: screen.frame.midX, y: screen.visibleFrame.maxY - gap)
    }

    /// The capsule's panel for content of `content` size: its visible top at the anchor, the margin above
    /// it being shadow room.
    public static func capsule(content: CGSize, anchor: CGPoint, margin: CGFloat) -> CGRect {
        let width = content.width + 2 * margin
        let height = content.height + 2 * margin
        return CGRect(x: anchor.x - width / 2, y: anchor.y + margin - height, width: width, height: height)
    }

    /// The console's panel for content of `content` size, `gap` under the capsule's visible bottom
    /// (`capsule` is the capsule panel's rest frame), or under the anchor before the capsule has a frame.
    /// The frame lies inside the screen's visible frame; its height is the content's, or the room under
    /// the capsule when that is less.
    public static func console(content: CGSize, capsule: CGRect?, on screen: Screen, gap: CGFloat, margin: CGFloat) throws(Refusal) -> Console {
        guard isUsable(content) else { throw .noSize(content) }
        let visible = screen.visibleFrame
        let width = content.width + 2 * margin
        guard width <= visible.width else { throw .tooWide(width: width, visibleWidth: visible.width) }
        let hangsFrom: CGFloat, midX: CGFloat
        if let capsule {
            // The capsule's visible bottom is the margin above its panel's bottom.
            hangsFrom = capsule.minY + margin - gap
            midX = capsule.midX
        } else {
            let point = Self.anchor(on: screen, gap: gap)
            hangsFrom = point.y
            midX = point.x
        }
        let top = min(hangsFrom + margin, visible.maxY)
        let room = top - visible.minY
        guard room > 2 * margin else { throw .noRoom(top: top, visibleFrame: visible) }
        let wanted = content.height + 2 * margin
        let height = min(wanted, room)
        let x = min(max(midX - width / 2, visible.minX), visible.maxX - width)
        return Console(
            frame: CGRect(x: x, y: top - height, width: width, height: height),
            contentHeight: height - 2 * margin,
            scrolls: wanted > room
        )
    }
}
