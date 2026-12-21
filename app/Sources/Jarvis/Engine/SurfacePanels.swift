import AppKit
import JarvisCore
import JarvisUI
import Observation
import SwiftUI

/// The capsule under the menu bar (under the camera notch when there is one) and the console that opens
/// under it.
///
/// Both are non-activating panels on all Spaces, above app windows and left out of screen captures, so
/// the screenshots a job takes do not show them. They never activate Jarvis: a background job ends when
/// the app in front changes. The capsule never becomes key; the console becomes key only so that Esc
/// closes it, which a non-activating panel does without bringing Jarvis to the front.
@MainActor
final class SurfacePanels {
    /// Space between the menu bar (or the notch) and the capsule, and between the capsule and the console.
    private static let gap = 6.0
    /// How long the capsule's morph takes; the panel keeps the larger frame until it is over.
    private static let morph = 0.35

    private let model: SessionModel
    private let capsule: SurfacePanel
    private let capsuleHost: FirstClickHostingView<AnyView>
    private let console: SurfacePanel
    private var clickMonitors: [Any] = []
    private var shrink: DispatchWorkItem?

    init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState) {
        self.model = model
        capsule = SurfacePanel.make(canBecomeKey: false)
        // Top-centred at its ideal size, so while the panel is larger during a morph the capsule hangs from the top.
        capsuleHost = FirstClickHostingView(rootView: AnyView(
            CapsuleRoot(model: model, levels: levels, commands: commands, ui: ui).fixedSize()
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top).jarvisRoot()
        ))
        capsuleHost.sizingOptions = []
        capsule.contentView = capsuleHost
        console = SurfacePanel.make(canBecomeKey: true)
        let consoleHost = FirstClickHostingView(rootView: AnyView(ConsoleView(model: model, commands: commands).fixedSize().jarvisRoot()))
        consoleHost.sizingOptions = []
        console.contentView = consoleHost
        NotificationCenter.default.addObserver(self, selector: #selector(screensChanged), name: NSApplication.didChangeScreenParametersNotification, object: nil)
    }

    var consoleIsOpen: Bool { console.isVisible }

    func show() {
        fitCapsule(animated: false)
        capsule.orderFrontRegardless()
        watchCapsule()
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
        fitConsole()
        console.makeKeyAndOrderFront(nil)
        watchConsole()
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

    /// The console's size follows its content (the meter and the scope come and go), under the capsule.
    private func fitConsole() {
        guard let content = console.contentView else { return }
        content.layoutSubtreeIfNeeded()
        let size = content.fittingSize
        let top = capsule.frame.minY - Self.gap
        console.setFrame(NSRect(x: capsule.frame.midX - size.width / 2, y: top - size.height, width: size.width, height: size.height), display: true)
    }

    private func watchConsole() {
        withObservationTracking {
            _ = model.usage == nil
            _ = model.job?.isLive
            _ = model.job?.state
            _ = model.share
        } onChange: { [weak self] in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self, self.consoleIsOpen else { return }
                    self.fitConsole()
                    self.watchConsole()
                }
            }
        }
    }

    func closeConsole() {
        for monitor in clickMonitors { NSEvent.removeMonitor(monitor) }
        clickMonitors = []
        console.orderOut(nil)
    }

    /// Re-fit the capsule each time the state it shows changes.
    private func watchCapsule() {
        withObservationTracking {
            _ = model.capsule
        } onChange: { [weak self] in
            // The hosting view lays out the new state on the next pass; measure after it.
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self?.fitCapsule(animated: true)
                    self?.watchCapsule()
                }
            }
        }
    }

    private func fitCapsule(animated: Bool) {
        guard let anchor = Self.anchor() else { return }
        capsuleHost.layoutSubtreeIfNeeded()
        let size = capsuleHost.fittingSize
        let target = NSRect(x: anchor.x - size.width / 2, y: anchor.y - size.height, width: size.width, height: size.height)
        shrink?.cancel()
        guard animated, capsule.isVisible else {
            capsule.setFrame(target, display: true)
            return
        }
        // Grow at once, shrink once the morph is over, so the content is never cut while it moves.
        capsule.setFrame(capsule.frame.union(target), display: true)
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                self?.capsule.setFrame(target, display: true)
                if self?.consoleIsOpen == true { self?.fitConsole() }
            }
        }
        shrink = work
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.morph, execute: work)
    }

    @objc private func screensChanged() {
        fitCapsule(animated: false)
        if consoleIsOpen { closeConsole() }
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
