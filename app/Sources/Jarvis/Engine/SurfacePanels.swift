import AppKit
import JarvisCore
import JarvisUI
import SwiftUI

/// The capsule under the menu bar (under the camera notch when there is one) and the console that opens
/// under it.
///
/// Both are non-activating panels on all Spaces, above app windows and left out of screen captures, so
/// the screenshots a job takes do not show them. They never activate Jarvis: a background job ends when
/// the app in front changes. The capsule never becomes key; the console becomes key only so that Esc
/// closes it and a job's question can be typed, which a non-activating panel does without bringing
/// Jarvis to the front. Each panel follows the size its content reports.
@MainActor
final class SurfacePanels {
    /// Space between the menu bar (or the notch) and the capsule, and between the capsule and the console.
    private static let gap = 6.0
    /// Room around the content for its shadow.
    private static let margin = 20.0
    /// How long the capsule's morph takes; the panel keeps the larger frame until it is over.
    private static let morph = 0.35
    /// After Esc closes the console it stays key, unseen, this long, so a second Esc still means STOP.
    static let escapeWindow = 1.0

    private let capsule = SurfacePanel.make(canBecomeKey: false)
    private let console = SurfacePanel.make(canBecomeKey: true)
    private var capsuleSize = CGSize.zero
    private var consoleSize = CGSize.zero
    /// Where the capsule rests once its morph is over. The console hangs from this, never from the
    /// capsule's frame mid-morph, which is the union of the old and new frames.
    private var capsuleTarget: NSRect?
    private var clickMonitors: [Any] = []
    private var shrink: DispatchWorkItem?
    private var hideAfterEscape: DispatchWorkItem?
    private(set) var consoleIsOpen = false

    init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState) {
        let capsuleRoot = CapsuleRoot(model: model, levels: levels, commands: commands, ui: ui)
            .fixedSize()
            .reportingSize { [weak self] size in self?.capsuleChanged(size) }
            .padding(Self.margin)
            // While the panel is larger during a morph, the capsule hangs from the top.
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            .jarvisRoot()
        capsule.contentView = Self.host(capsuleRoot)
        let consoleRoot = ConsoleView(model: model, levels: levels, commands: commands, ui: ui)
            .fixedSize()
            .reportingSize { [weak self] size in self?.consoleChanged(size) }
            .padding(Self.margin)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            .jarvisRoot()
        console.contentView = Self.host(consoleRoot)
        NotificationCenter.default.addObserver(self, selector: #selector(screensChanged), name: NSApplication.didChangeScreenParametersNotification, object: nil)
    }

    private static func host(_ view: some View) -> NSView {
        let host = FirstClickHostingView(rootView: AnyView(view))
        // The panels keep the frames set here.
        host.sizingOptions = []
        return host
    }

    func show() {
        placeCapsule(animated: false)
        capsule.orderFrontRegardless()
    }

    func hide() {
        closeConsole()
        capsule.orderOut(nil)
    }

    func toggleConsole() {
        consoleIsOpen ? closeConsole() : openConsole()
    }

    func openConsole() {
        guard !consoleIsOpen else { return }
        hideAfterEscape?.cancel()
        consoleIsOpen = true
        console.alphaValue = 1
        console.ignoresMouseEvents = false
        placeConsole()
        console.makeKeyAndOrderFront(nil)
        // A click anywhere else closes it: in another app (global) or in another Jarvis window (local).
        if let monitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown], handler: { [weak self] _ in
            MainActor.assumeIsolated { self?.closeConsole() }
        }) {
            clickMonitors.append(monitor)
        }
        if let monitor = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown], handler: { [weak self] event in
            let window = event.window
            MainActor.assumeIsolated {
                guard let self, window !== self.console, window !== self.capsule else { return }
                self.closeConsole()
            }
            return event
        }) {
            clickMonitors.append(monitor)
        }
    }

    func closeConsole() {
        endWatchingClicks()
        consoleIsOpen = false
        hideAfterEscape?.cancel()
        console.orderOut(nil)
    }

    /// Esc closed the console: it goes out of sight at once but keeps the keyboard for a moment, so a
    /// second Esc still reaches Jarvis and stops everything.
    func closeConsoleByEscape() {
        endWatchingClicks()
        consoleIsOpen = false
        console.alphaValue = 0
        console.ignoresMouseEvents = true
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self, !self.consoleIsOpen else { return }
                self.console.orderOut(nil)
                self.console.alphaValue = 1
                self.console.ignoresMouseEvents = false
            }
        }
        hideAfterEscape = work
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.escapeWindow, execute: work)
    }

    private func endWatchingClicks() {
        for monitor in clickMonitors { NSEvent.removeMonitor(monitor) }
        clickMonitors = []
    }

    // MARK: - Size and place

    private func capsuleChanged(_ size: CGSize) {
        guard size != capsuleSize, size.width > 0 else { return }
        capsuleSize = size
        placeCapsule(animated: true)
    }

    private func consoleChanged(_ size: CGSize) {
        guard size != consoleSize, size.width > 0 else { return }
        consoleSize = size
        if consoleIsOpen { placeConsole() }
    }

    private func placeCapsule(animated: Bool) {
        guard let anchor = Self.anchor(), capsuleSize.width > 0 else { return }
        let width = capsuleSize.width + 2 * Self.margin
        let height = capsuleSize.height + 2 * Self.margin
        // The capsule's visible top sits at the anchor; the margin above it is shadow room.
        let target = NSRect(x: anchor.x - width / 2, y: anchor.y + Self.margin - height, width: width, height: height)
        capsuleTarget = target
        shrink?.cancel()
        // A panel not placed yet has the empty frame at the screen's corner: a union with it would
        // span from that corner, and stay that large while the capsule keeps changing size.
        guard animated, capsule.isVisible, !capsule.frame.isEmpty else {
            capsule.setFrame(target, display: true)
            return
        }
        // Grow at once, shrink once the morph is over, so the content is never cut while it moves.
        capsule.setFrame(capsule.frame.union(target), display: true)
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                self?.capsule.setFrame(target, display: true)
                if self?.consoleIsOpen == true { self?.placeConsole() }
            }
        }
        shrink = work
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.morph, execute: work)
    }

    private func placeConsole() {
        guard consoleSize.width > 0 else { return }
        let width = consoleSize.width + 2 * Self.margin
        let height = consoleSize.height + 2 * Self.margin
        // Under the capsule's visible bottom, which is the margin above the panel's bottom. Before the
        // capsule has a size, under the anchor it will hang from.
        let top: CGFloat, midX: CGFloat
        if let capsule = capsuleTarget {
            top = capsule.minY + Self.margin - Self.gap + Self.margin
            midX = capsule.midX
        } else if let anchor = Self.anchor() {
            top = anchor.y + Self.margin
            midX = anchor.x
        } else {
            return
        }
        console.setFrame(NSRect(x: midX - width / 2, y: top - height, width: width, height: height), display: true)
    }

    @objc private func screensChanged() {
        placeCapsule(animated: false)
        if consoleIsOpen { placeConsole() }
    }

    /// The top-centre point the capsule hangs from: under the camera notch when the menu-bar screen has
    /// one, else under the menu bar, centred.
    private static func anchor() -> CGPoint? {
        guard let screen = NSScreen.screens.first else { return nil }
        if screen.safeAreaInsets.top > 0, let left = screen.auxiliaryTopLeftArea, let right = screen.auxiliaryTopRightArea {
            return CGPoint(x: (left.maxX + right.minX) / 2, y: screen.frame.maxY - screen.safeAreaInsets.top - gap)
        }
        return CGPoint(x: screen.frame.midX, y: screen.visibleFrame.maxY - gap)
    }
}

/// A borderless, transparent, non-activating panel above app windows on all Spaces, left out of screen
/// captures. Clicks on its fully transparent parts go to the windows below.
final class SurfacePanel: NSPanel {
    private var keyable = false

    override var canBecomeKey: Bool { keyable }
    override var canBecomeMain: Bool { false }

    static func make(canBecomeKey: Bool) -> SurfacePanel {
        let panel = SurfacePanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        panel.keyable = canBecomeKey
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.sharingType = .none
        panel.hidesOnDeactivate = false
        panel.canHide = false
        panel.isReleasedWhenClosed = false
        panel.animationBehavior = .none
        panel.appearance = NSAppearance(named: .darkAqua)
        return panel
    }
}

/// A hosting view that takes the first click, so a button in a panel of an inactive app works at once.
final class FirstClickHostingView<Content: View>: NSHostingView<Content> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}
