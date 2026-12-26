import AppKit
import JarvisCore
import JarvisUI
import os
import SwiftUI

/// The capsule under the menu bar (under the camera notch when there is one) and the console that opens
/// under it.
///
/// Both are non-activating panels on all Spaces, above app windows and left out of screen captures, so
/// the screenshots a job takes do not show them; the option JarvisPanelsInCaptures lets them into
/// captures, and the panels' log says so at launch. They never activate Jarvis: a background job ends when
/// the app in front changes. The capsule never becomes key; the console becomes key only so that Esc
/// closes it and a job's question can be typed, which a non-activating panel does without bringing
/// Jarvis to the front. Each panel gets its frame before it is ordered in, from its content measured at
/// that moment, and then follows the size its content reports; the console is never taller than the
/// room under the capsule, and its content scrolls when it is taller than that.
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
    /// How long the console's content has to report its size once the panel is on screen.
    private static let sizeDeadline = 1.0
    /// The capsule's content when it cannot be measured: the board's listening capsule, 300 x 44 pt.
    private static let provisionalCapsule = CGSize(width: 300, height: Metrics.capsuleHeight)

    private let capsule: SurfacePanel
    private let console: SurfacePanel
    private var capsuleSize = CGSize.zero
    private var consoleSize = CGSize.zero
    /// The panels' content, fixed at its own size, measured before a panel is ordered in.
    private let capsuleContent: AnyView
    private let consoleContent: AnyView
    /// Where the capsule rests once its morph is over. The console hangs from this, never from the
    /// capsule's frame mid-morph, which is the union of the old and new frames.
    private var capsuleTarget: NSRect?
    private var clickMonitors: [Any] = []
    private var shrink: DispatchWorkItem?
    private var hideAfterEscape: DispatchWorkItem?
    private(set) var consoleIsOpen = false
    private let log = Logger(subsystem: BrainSettings.defaultsDomain, category: "panels")
    private let model: SessionModel
    private let ui: UIState
    /// Between launch and quit; the capsule is on screen only then.
    private var running = false
    private var measureAfterMorph: DispatchWorkItem?
    /// The kind of capsule last logged while it is shown; nil while it is hidden.
    private var shownKind: String?

    init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState, inCaptures: Bool) {
        self.model = model
        self.ui = ui
        capsule = SurfacePanel.make(canBecomeKey: false, inCaptures: inCaptures)
        console = SurfacePanel.make(canBecomeKey: true, inCaptures: inCaptures)
        capsuleContent = AnyView(CapsuleRoot(model: model, levels: levels, commands: commands, ui: ui).fixedSize().jarvisRoot())
        consoleContent = AnyView(ConsoleView(model: model, levels: levels, commands: commands, ui: ui).fixedSize().jarvisRoot())
        if inCaptures {
            log.notice("the capsule and the console may appear in screen captures (\(SurfaceOptions.panelsInCapturesKey, privacy: .public) is on)")
        }
        let capsuleRoot = CapsuleRoot(model: model, levels: levels, commands: commands, ui: ui)
            .fixedSize()
            .reportingSize { [weak self] size in self?.capsuleChanged(size, from: Self.report) }
            .padding(Self.margin)
            // While the panel is larger during a morph, the capsule hangs from the top.
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            .jarvisRoot()
        capsule.contentView = Self.host(capsuleRoot)
        // The panel is at most as tall as the room under the capsule: a taller console scrolls inside it.
        let consoleRoot = ScrollView(.vertical) {
            ConsoleView(model: model, levels: levels, commands: commands, ui: ui)
                .fixedSize()
                .reportingSize { [weak self] size in self?.consoleChanged(size, from: Self.report) }
                .padding(Self.margin)
        }
        .scrollBounceBehavior(.basedOnSize)
        .jarvisRoot()
        console.contentView = Self.host(consoleRoot)
        NotificationCenter.default.addObserver(self, selector: #selector(screensChanged), name: NSApplication.didChangeScreenParametersNotification, object: nil)
        followState()
    }

    private static func host(_ view: some View) -> NSView {
        let host = FirstClickHostingView(rootView: AnyView(view))
        // The panels keep the frames set here.
        host.sizingOptions = []
        return host
    }

    func show() {
        running = true
        followClosed()
    }

    func hide() {
        running = false
        hideCapsule(because: "the panels hide")
    }

    /// Shows or hides the capsule as the user left it.
    private func followClosed() {
        let wanted = running && ui.showsCapsule(model.capsule)
        guard wanted != capsule.isVisible else { return }
        if wanted { showCapsule() } else { hideCapsule(because: "the user closed the bar") }
    }

    /// Measures the capsule, gives it its frame, then orders it in. It is never ordered in without a frame.
    private func showCapsule() {
        log.notice("capsule show asked")
        switch SurfacePlacement.content(measured: Self.measure(capsuleContent), provisional: Self.provisionalCapsule) {
        case .measured(let size):
            log.notice("capsule measured \(size.width, privacy: .public) x \(size.height, privacy: .public)")
            capsuleSize = size
        case .provisional(let size):
            log.error("the capsule's content measured no usable size; it takes the provisional \(size.width, privacy: .public) x \(size.height, privacy: .public) until it reports one")
            capsuleSize = size
        }
        guard placeCapsule(animated: false), !capsule.frame.isEmpty else {
            log.error("capsule not shown: it has no frame (\(Self.text(self.capsule.frame), privacy: .public))")
            return
        }
        capsule.orderFrontRegardless()
        log.notice("capsule shown: visible \(self.capsule.isVisible, privacy: .public), frame \(Self.text(self.capsule.frame), privacy: .public), screen \(self.capsule.screen.map { Self.describe($0) } ?? "none", privacy: .public)")
        shownKind = nil
        logKind()
    }

    private func hideCapsule(because reason: String) {
        closeConsole(because: reason)
        shrink?.cancel()
        capsule.orderOut(nil)
        shownKind = nil
        log.notice("capsule hidden")
    }

    /// Logs the kind of capsule when it is not the one last logged, while the capsule is shown: one word,
    /// never its text.
    private func logKind() {
        let kind = model.capsule.kindName
        guard capsule.isVisible, kind != shownKind else { return }
        shownKind = kind
        log.notice("capsule shows: \(kind, privacy: .public)")
    }

    /// Opens the console, or closes it when it is open; `source` names what asked, for the log.
    func toggleConsole(from source: String) {
        guard consoleIsOpen else { return openConsole(from: source) }
        guard consoleIsShown else {
            // Open in name only: a toggle that closed it would leave the user with nothing on screen.
            log.error("console open asked from \(source, privacy: .public): it was open but not on screen (visible \(self.console.isVisible, privacy: .public), alpha \(self.console.alphaValue, privacy: .public), frame \(Self.text(self.console.frame), privacy: .public)); opening it again")
            closeConsole(because: "it was not on screen")
            return openConsole(from: source)
        }
        closeConsole(because: "toggled from \(source)")
    }

    func openConsole(from source: String) {
        guard !consoleIsOpen else {
            log.notice("console open asked from \(source, privacy: .public): already open")
            return
        }
        log.notice("console open asked from \(source, privacy: .public)")
        hideAfterEscape?.cancel()
        let measured = Self.measure(consoleContent)
        if SurfacePlacement.isUsable(measured) {
            log.notice("console measured \(measured.width, privacy: .public) x \(measured.height, privacy: .public)")
            consoleSize = measured
        } else {
            log.error("the console's content measured no usable size (\(measured.width, privacy: .public) x \(measured.height, privacy: .public)); it takes the provisional frame until it reports one")
        }
        // Open before it is placed: the content may report its size while the frame is set.
        consoleIsOpen = true
        console.alphaValue = 1
        console.ignoresMouseEvents = false
        guard placeConsole() else {
            // A console closed by Esc a moment ago is still ordered in, now opaque again: take it away.
            consoleIsOpen = false
            console.orderOut(nil)
            return
        }
        // In front of its level and key even while another app is active, without activating Jarvis.
        console.orderFrontRegardless()
        console.makeKey()
        log.notice("console on screen: visible \(self.console.isVisible, privacy: .public), key \(self.console.isKeyWindow, privacy: .public), frame \(Self.text(self.console.frame), privacy: .public), screen \(self.console.screen.map { Self.describe($0) } ?? "none", privacy: .public)")
        if consoleSize.width == 0 { checkConsoleReportsSize() }
        // A click anywhere else closes it: in another app (global) or in another Jarvis window (local).
        if let monitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown], handler: { [weak self] _ in
            MainActor.assumeIsolated { self?.closeConsole(because: "a click in another app") }
        }) {
            clickMonitors.append(monitor)
        }
        if let monitor = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown], handler: { [weak self] event in
            let window = event.window
            MainActor.assumeIsolated {
                guard let self, window !== self.console, window !== self.capsule else { return }
                self.closeConsole(because: "a click in another Jarvis window")
            }
            return event
        }) {
            clickMonitors.append(monitor)
        }
    }

    /// Closes the console; `reason` says why, for the log.
    func closeConsole(because reason: String) {
        if consoleIsOpen { log.notice("console closed: \(reason, privacy: .public)") }
        endWatchingClicks()
        consoleIsOpen = false
        hideAfterEscape?.cancel()
        console.orderOut(nil)
    }

    /// Esc closed the console: it goes out of sight at once but keeps the keyboard for a moment, so a
    /// second Esc still reaches Jarvis and stops everything.
    func closeConsoleByEscape() {
        log.notice("console closed: Esc")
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

    /// True when the open console can be seen: ordered in, opaque, with a frame.
    private var consoleIsShown: Bool {
        console.isVisible && console.alphaValue > 0 && !console.frame.isEmpty
    }

    /// The content of a console just put on screen must report its size; it is logged when it does not.
    private func checkConsoleReportsSize() {
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.sizeDeadline) { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.consoleIsOpen, self.consoleSize.width == 0 else { return }
                self.log.error("the console's content reported no size \(Self.sizeDeadline, privacy: .public) s after it opened; it keeps the frame \(Self.text(self.console.frame), privacy: .public)")
            }
        }
    }

    // MARK: - Size and place

    /// What told the panels a new size, for the log: the content's own report, or a measure after the
    /// state changed.
    private static let report = "its report"
    private static let stateChange = "a state change"

    /// A change of what the capsule or the console shows measures their content again, so a panel gets
    /// its new size even when the content's own report does not arrive; a panel left at an old size cuts
    /// its content off. The content is measured at once and again when the capsule's morph is over. A new
    /// kind of capsule is logged first.
    private func followState() {
        withObservationTracking {
            _ = model.capsule
            _ = model.connected
            _ = model.questions
            _ = model.share
            _ = model.job
            _ = ui.capsuleClosed
        } onChange: { [weak self] in
            // This is called before the change is made: measure on the next turn of the main loop.
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self else { return }
                    self.followClosed()
                    self.logKind()
                    self.measureAgain()
                    self.measureAfterMorph?.cancel()
                    let work = DispatchWorkItem { [weak self] in
                        MainActor.assumeIsolated { self?.measureAgain() }
                    }
                    self.measureAfterMorph = work
                    DispatchQueue.main.asyncAfter(deadline: .now() + Self.morph + 0.05, execute: work)
                    self.followState()
                }
            }
        }
    }

    private func measureAgain() {
        guard capsule.isVisible else { return }
        capsuleChanged(Self.measure(capsuleContent), from: Self.stateChange)
        if consoleIsOpen { consoleChanged(Self.measure(consoleContent), from: Self.stateChange) }
    }

    private func capsuleChanged(_ size: CGSize, from source: String) {
        guard size != capsuleSize else { return }
        guard SurfacePlacement.isUsable(size) else {
            log.error("the capsule's content has an unusable size \(size.width, privacy: .public) x \(size.height, privacy: .public) from \(source, privacy: .public); the panel keeps its frame")
            return
        }
        log.notice("capsule content size \(size.width, privacy: .public) x \(size.height, privacy: .public) from \(source, privacy: .public)")
        capsuleSize = size
        placeCapsule(animated: true)
    }

    private func consoleChanged(_ size: CGSize, from source: String) {
        guard size != consoleSize else { return }
        guard SurfacePlacement.isUsable(size) else {
            log.error("the console's content has an unusable size \(size.width, privacy: .public) x \(size.height, privacy: .public) from \(source, privacy: .public); the panel keeps its frame")
            return
        }
        log.notice("console content size \(size.width, privacy: .public) x \(size.height, privacy: .public) from \(source, privacy: .public)")
        consoleSize = size
        if consoleIsOpen { placeConsole() }
    }

    /// Puts the capsule under the menu bar or the notch of the menu-bar screen. False, and the reason
    /// logged, when it cannot be placed.
    @discardableResult
    private func placeCapsule(animated: Bool) -> Bool {
        guard let screen = NSScreen.screens.first else {
            log.error("capsule not placed: no screen")
            return false
        }
        guard SurfacePlacement.isUsable(capsuleSize) else {
            log.error("capsule not placed: its content has no usable size (\(self.capsuleSize.width, privacy: .public) x \(self.capsuleSize.height, privacy: .public))")
            return false
        }
        let anchor = SurfacePlacement.anchor(on: Self.placement(screen), gap: Self.gap)
        let target = SurfacePlacement.capsule(content: capsuleSize, anchor: anchor, margin: Self.margin)
        capsuleTarget = target
        shrink?.cancel()
        let message = "capsule placed at \(Self.text(target)) on \(Self.describe(screen))"
        if animated { log.info("\(message, privacy: .public)") } else { log.notice("\(message, privacy: .public)") }
        // A panel not placed yet has the empty frame at the screen's corner: a union with it would
        // span from that corner, and stay that large while the capsule keeps changing size.
        guard animated, capsule.isVisible, !capsule.frame.isEmpty else {
            capsule.setFrame(target, display: true)
            return true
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
        return true
    }

    /// Puts the console under the capsule, inside the menu-bar screen's visible frame. False, and the
    /// reason logged, when it cannot be placed.
    @discardableResult
    private func placeConsole() -> Bool {
        guard let screen = NSScreen.screens.first else {
            log.error("console not placed: no screen")
            return false
        }
        // Without a measured or reported size, the panel takes the console's width and all the room under
        // the capsule, so it is never on screen with an empty frame; the content hangs from the top and the
        // panel shrinks to the size it reports.
        let known = SurfacePlacement.isUsable(consoleSize)
        let content = known ? consoleSize : CGSize(width: Metrics.consoleWidth, height: screen.visibleFrame.height)
        do {
            let placed = try SurfacePlacement.console(content: content, capsule: capsuleTarget, on: Self.placement(screen), gap: Self.gap, margin: Self.margin)
            console.setFrame(placed.frame, display: true)
            log.notice("console placed at \(Self.text(placed.frame), privacy: .public) on \(Self.describe(screen), privacy: .public): content \(known ? "size" : "provisional size", privacy: .public) \(content.width, privacy: .public) x \(content.height, privacy: .public), \(placed.contentHeight, privacy: .public) pt shown\(placed.scrolls ? ", scrolls" : "", privacy: .public)")
            return true
        } catch {
            log.error("console not placed on \(Self.describe(screen), privacy: .public): \(error.description, privacy: .public)")
            return false
        }
    }

    @objc private func screensChanged() {
        log.notice("screens changed: \(NSScreen.screens.map(Self.describe).joined(separator: "; "), privacy: .public)")
        placeCapsule(animated: false)
        if consoleIsOpen { placeConsole() }
    }

    /// The screen as the placement sees it, with its notch when it has one.
    private static func placement(_ screen: NSScreen) -> SurfacePlacement.Screen {
        var notch: CGPoint?
        if screen.safeAreaInsets.top > 0, let left = screen.auxiliaryTopLeftArea, let right = screen.auxiliaryTopRightArea {
            notch = CGPoint(x: (left.maxX + right.minX) / 2, y: screen.frame.maxY - screen.safeAreaInsets.top)
        }
        return SurfacePlacement.Screen(frame: screen.frame, visibleFrame: screen.visibleFrame, notchBottom: notch)
    }

    /// A screen for the log: its frame and visible frame.
    private static func describe(_ screen: NSScreen) -> String {
        "frame \(text(screen.frame)) visible \(text(screen.visibleFrame))"
    }

    /// The size SwiftUI lays `content` out at, now, without a window. The panels' hosting views have no
    /// sizing options, so they keep the frames set here; that also means they make no size constraints,
    /// and their fitting size, which comes from constraints, says nothing about the content. A hosting
    /// controller's sizeThatFits lays the SwiftUI content out directly. The content is fixed at its own
    /// size, so the size proposed here does not change the answer.
    private static func measure(_ content: AnyView) -> CGSize {
        NSHostingController(rootView: content).sizeThatFits(in: CGSize(width: 10_000, height: 10_000))
    }

    /// A rectangle for the log: x, y, width x height, in points.
    private static func text(_ rect: NSRect) -> String {
        "(\(rect.minX), \(rect.minY), \(rect.width) x \(rect.height))"
    }
}

/// A borderless, transparent, non-activating panel above app windows on all Spaces, left out of screen
/// captures unless `inCaptures`. Clicks on its fully transparent parts go to the windows below.
final class SurfacePanel: NSPanel {
    private var keyable = false

    override var canBecomeKey: Bool { keyable }
    override var canBecomeMain: Bool { false }

    static func make(canBecomeKey: Bool, inCaptures: Bool) -> SurfacePanel {
        let panel = SurfacePanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        panel.keyable = canBecomeKey
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        // readOnly is a window's usual sharing type: other apps may capture it.
        panel.sharingType = inCaptures ? .readOnly : .none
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
