import AppKit
import JarvisCore
import SwiftUI

/// Jarvis's own cursor during a control job: a pointer with the brain's label where the job acts and, in
/// background mode, an outline of the target window.
///
/// Both are borderless panels that never take focus or clicks: a background job ends when the app in
/// front changes, so drawing must never activate Jarvis. They are left out of screen captures, so the
/// screenshots a job takes should not show them (not measured on every macOS version: in drive mode the
/// pointer is drawn without its label, see `JarvisCursor.showsLabel`).
@MainActor
final class CursorOverlay {
    private static let pointerSize = CGSize(width: 340, height: 48)
    /// The pointer's tip sits this far inside the panel's top-left corner, so its outline is not cut.
    private static let tipInset = 2.0
    private static let outlineMargin = 4.0

    private let pointer = OverlayPanel.make()
    private let outline = OverlayPanel.make()
    private let pointerView = NSHostingView(rootView: PointerView(text: "", problem: false))

    init() {
        // The panels keep the frames set here; SwiftUI must not resize them and move the pointer's tip.
        pointerView.sizingOptions = []
        let outlineView = NSHostingView(rootView: OutlineView())
        outlineView.sizingOptions = []
        pointer.contentView = pointerView
        outline.contentView = outlineView
    }

    func show(_ cursor: JarvisCursor?) {
        // AppKit's global origin is the bottom-left corner of the first screen, the one with the menu bar.
        guard let cursor, let main = NSScreen.screens.first else { return hide() }
        let height = main.frame.height
        pointerView.rootView = PointerView(text: cursor.showsLabel ? cursor.text : "", problem: cursor.outcome == "refused" || cursor.outcome == "failed")
        let tip = ScreenGeometry.appKitPoint(x: cursor.x, y: cursor.y, mainDisplayHeight: height)
        pointer.setFrame(ScreenGeometry.pointerFrame(tip: tip, size: Self.pointerSize, inset: Self.tipInset), display: true)
        pointer.orderFrontRegardless()
        if cursor.mode == "background", let window = cursor.window {
            let frame = ScreenGeometry.appKitRect(x: window.x, y: window.y, width: window.w, height: window.h, mainDisplayHeight: height)
            outline.setFrame(frame.insetBy(dx: -Self.outlineMargin, dy: -Self.outlineMargin), display: true)
            outline.orderFrontRegardless()
        } else {
            outline.orderOut(nil)
        }
    }

    func hide() {
        pointer.orderOut(nil)
        outline.orderOut(nil)
    }
}

/// A transparent, click-through panel that never becomes key or main and never activates the app.
private final class OverlayPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    static func make() -> OverlayPanel {
        let panel = OverlayPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        // Above app windows; menus and the screen saver stay above it.
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.sharingType = .none
        // Panels hide when their app is not active by default; Jarvis is not the active app during a job.
        panel.hidesOnDeactivate = false
        // Nor with Jarvis hidden (⌘H, or Hide Others in the app the job works in).
        panel.canHide = false
        panel.isReleasedWhenClosed = false
        panel.animationBehavior = .none
        return panel
    }
}

private let jarvisTint = Color(nsColor: .systemPurple)

private struct PointerView: View {
    let text: String
    let problem: Bool

    var body: some View {
        HStack(alignment: .top, spacing: 2) {
            PointerArrow().fill(jarvisTint)
                .overlay(PointerArrow().stroke(Color.white, lineWidth: 1.5))
                .frame(width: 16, height: 24)
            if !text.isEmpty {
                Text(text).font(.caption.bold()).foregroundStyle(.white).lineLimit(1)
                    .padding(.horizontal, 6).padding(.vertical, 2)
                    .background((problem ? Color.red : jarvisTint).opacity(0.9), in: Capsule())
                    .padding(.top, 16)
            }
        }
        .padding(2)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }
}

/// An arrow with its tip at the top-left corner, shaped like a pointer but drawn in Jarvis's colour.
private struct PointerArrow: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path()
        path.move(to: CGPoint(x: rect.minX, y: rect.minY))
        path.addLine(to: CGPoint(x: rect.minX, y: rect.maxY))
        path.addLine(to: CGPoint(x: rect.minX + rect.width * 0.32, y: rect.minY + rect.height * 0.72))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.minY + rect.height * 0.72))
        path.closeSubpath()
        return path
    }
}

private struct OutlineView: View {
    var body: some View {
        RoundedRectangle(cornerRadius: 10).stroke(jarvisTint, style: StrokeStyle(lineWidth: 3, dash: [8, 4]))
            .padding(1.5)
    }
}
