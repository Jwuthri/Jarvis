import CoreGraphics

/// Converts the protocol's global screen points to AppKit's.
///
/// The protocol (like Quartz) puts the origin at the top-left corner of the main display, y down. AppKit
/// puts it at the bottom-left corner of the main display, y up. Both use the same points on every
/// display, so only y flips, around the main display's height.
public enum ScreenGeometry {
    public static func appKitPoint(x: Double, y: Double, mainDisplayHeight: Double) -> CGPoint {
        CGPoint(x: x, y: mainDisplayHeight - y)
    }

    /// A rectangle given by its top-left corner (x, y) and size.
    public static func appKitRect(x: Double, y: Double, width: Double, height: Double, mainDisplayHeight: Double) -> CGRect {
        CGRect(x: x, y: mainDisplayHeight - y - height, width: width, height: height)
    }

    /// The frame of the pointer panel whose top-left corner, moved in by `inset`, is the pointer's tip.
    public static func pointerFrame(tip: CGPoint, size: CGSize, inset: Double) -> CGRect {
        CGRect(x: tip.x - inset, y: tip.y - size.height + inset, width: size.width, height: size.height)
    }
}
