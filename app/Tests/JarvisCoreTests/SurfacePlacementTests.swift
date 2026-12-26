import CoreGraphics
import Foundation
import Testing
@testable import JarvisCore

@Suite struct SurfacePlacementTests {
    private let gap: CGFloat = 6
    private let margin: CGFloat = 20
    private let capsuleContent = CGSize(width: 300, height: 44)
    private let consoleContent = CGSize(width: 380, height: 1335)

    /// A display of `width` x `height` points at `origin`, with a 25 pt menu bar and `dock` points of Dock
    /// at the bottom.
    private func screen(_ width: CGFloat, _ height: CGFloat, at origin: CGPoint = .zero, dock: CGFloat = 0) -> SurfacePlacement.Screen {
        let frame = CGRect(origin: origin, size: CGSize(width: width, height: height))
        let visible = CGRect(x: origin.x, y: origin.y + dock, width: width, height: height - 25 - dock)
        return SurfacePlacement.Screen(frame: frame, visibleFrame: visible)
    }

    private func capsule(_ content: CGSize? = nil, on screen: SurfacePlacement.Screen) -> CGRect {
        SurfacePlacement.capsule(content: content ?? capsuleContent, anchor: SurfacePlacement.anchor(on: screen, gap: gap), margin: margin)
    }

    private func console(_ content: CGSize, on screen: SurfacePlacement.Screen, underCapsule: Bool = true) throws -> SurfacePlacement.Console {
        try SurfacePlacement.console(content: content, capsule: underCapsule ? capsule(on: screen) : nil, on: screen, gap: gap, margin: margin)
    }

    @Test func theCapsuleHangsUnderTheMenuBarOrTheNotch() {
        let plain = screen(1920, 1080)
        #expect(SurfacePlacement.anchor(on: plain, gap: gap) == CGPoint(x: 960, y: 1049))
        let frame = capsule(on: plain)
        #expect(frame == CGRect(x: 790, y: 985, width: 340, height: 84))
        // The capsule's visible top is at the anchor.
        #expect(frame.maxY - margin == 1049)
        let notched = SurfacePlacement.Screen(
            frame: CGRect(x: 0, y: 0, width: 1512, height: 982),
            visibleFrame: CGRect(x: 0, y: 0, width: 1512, height: 944),
            notchBottom: CGPoint(x: 756, y: 950)
        )
        #expect(SurfacePlacement.anchor(on: notched, gap: gap) == CGPoint(x: 756, y: 944))
    }

    @Test func smallContentKeepsItsSizeUnderTheCapsule() throws {
        let display = screen(1920, 1080)
        let placed = try console(CGSize(width: 380, height: 600), on: display)
        let capsule = capsule(on: display)
        #expect(placed.frame.size == CGSize(width: 420, height: 640))
        #expect(placed.contentHeight == 600 && !placed.scrolls)
        #expect(placed.frame.midX == capsule.midX)
        // The console's visible top is `gap` under the capsule's visible bottom.
        #expect((placed.frame.maxY - margin) == (capsule.minY + margin) - gap)
        #expect(display.visibleFrame.contains(placed.frame))
    }

    @Test func tallContentScrollsInTheRoomUnderTheCapsule() throws {
        let display = screen(1920, 1080)
        let placed = try console(consoleContent, on: display)
        #expect(placed.scrolls)
        #expect(placed.frame.minY == display.visibleFrame.minY)
        #expect(placed.contentHeight == placed.frame.height - 2 * margin)
        #expect(placed.contentHeight < consoleContent.height)
        #expect(display.visibleFrame.contains(placed.frame))
    }

    @Test func largeContentOnALargeDisplayFitsWhole() throws {
        let display = screen(2560, 1440)
        let placed = try console(CGSize(width: 380, height: 1100), on: display)
        #expect(!placed.scrolls && placed.contentHeight == 1100)
        #expect(display.visibleFrame.contains(placed.frame))
    }

    @Test func aDisplayShorterThanTheConsoleWithTheDockBelow() throws {
        let display = screen(1280, 720, dock: 70)
        let placed = try console(consoleContent, on: display)
        #expect(placed.scrolls)
        #expect(placed.frame.minY == 70)
        #expect(display.visibleFrame.contains(placed.frame))
    }

    @Test func aMenuBarScreenAwayFromTheOrigin() throws {
        // A display to the left of and above the origin of the global coordinates.
        let display = screen(1512, 982, at: CGPoint(x: -1512, y: 300))
        let placed = try console(consoleContent, on: display)
        #expect(placed.frame.midX == display.frame.midX)
        #expect(placed.frame.minY == 300)
        #expect(display.visibleFrame.contains(placed.frame))
    }

    @Test func aSecondDisplayToTheRight() throws {
        let display = screen(2560, 1440, at: CGPoint(x: 1920, y: -180))
        let small = try console(CGSize(width: 380, height: 700), on: display)
        let tall = try console(CGSize(width: 380, height: 2000), on: display)
        #expect(small.frame.midX == display.frame.midX && !small.scrolls)
        #expect(tall.scrolls && tall.frame.minY == -180)
        #expect(display.visibleFrame.contains(small.frame) && display.visibleFrame.contains(tall.frame))
    }

    @Test func beforeTheCapsuleHasAFrameTheConsoleHangsFromTheAnchor() throws {
        let display = screen(1920, 1080)
        let placed = try console(CGSize(width: 380, height: 600), on: display, underCapsule: false)
        // The anchor's margin would reach into the menu bar: the console's top stays under it.
        #expect(placed.frame.maxY == display.visibleFrame.maxY)
        #expect(display.visibleFrame.contains(placed.frame))
    }

    @Test func aConsoleOffCentreIsKeptOnTheScreen() throws {
        let display = screen(1920, 1080)
        let nearTheEdge = CGRect(x: 1700, y: 965, width: 340, height: 84)
        let placed = try SurfacePlacement.console(content: CGSize(width: 380, height: 600), capsule: nearTheEdge, on: display, gap: gap, margin: margin)
        #expect(placed.frame.maxX == display.visibleFrame.maxX)
        #expect(display.visibleFrame.contains(placed.frame))
    }

    @Test func theFrameAlwaysLiesInsideTheVisibleFrame() throws {
        let displays = [
            screen(1440, 900), screen(1920, 1080, dock: 60), screen(1280, 720),
            screen(2560, 1440, at: CGPoint(x: 1920, y: -180)), screen(1512, 982, at: CGPoint(x: -1512, y: 300)),
        ]
        for display in displays {
            for height in [1.0, 120, 600, 1000, 1335, 3000] {
                for underCapsule in [true, false] {
                    let placed = try console(CGSize(width: 380, height: height), on: display, underCapsule: underCapsule)
                    #expect(display.visibleFrame.contains(placed.frame), "\(display.visibleFrame) \(height)")
                    #expect(placed.contentHeight > 0 && placed.contentHeight <= height)
                }
            }
        }
    }

    @Test func aMeasuredSizeIsUsedOnlyWhenUsable() {
        let provisional = CGSize(width: 300, height: 44)
        #expect(SurfacePlacement.content(measured: capsuleContent, provisional: provisional) == .measured(capsuleContent))
        for unusable in [CGSize.zero, CGSize(width: 300, height: 0), CGSize(width: -1, height: 44), CGSize(width: CGFloat.nan, height: 44), CGSize(width: 300, height: CGFloat.infinity)] {
            #expect(!SurfacePlacement.isUsable(unusable), "\(unusable)")
            #expect(SurfacePlacement.content(measured: unusable, provisional: provisional) == .provisional(provisional))
        }
    }

    @Test func theCapsuleHasAFrameBeforeItIsOrderedIn() {
        // Measured or provisional, the content gives the capsule a frame inside the screen, under the menu bar.
        for display in [screen(1920, 1080), screen(1512, 982, at: CGPoint(x: -1512, y: 300)), screen(2560, 1440, at: CGPoint(x: 1920, y: -180))] {
            for content in [capsuleContent, CGSize(width: 300, height: 44), CGSize(width: 420, height: 160)] {
                let frame = capsule(content, on: display)
                #expect(!frame.isEmpty && frame.size == CGSize(width: content.width + 2 * margin, height: content.height + 2 * margin))
                #expect(display.frame.contains(frame), "\(display.frame) \(content)")
                #expect(frame.maxY - margin <= display.visibleFrame.maxY, "its visible top is under the menu bar")
            }
        }
    }

    @Test func refusesWhatCannotBePlaced() {
        let display = screen(1920, 1080)
        #expect(throws: SurfacePlacement.Refusal.noSize(.zero)) { try console(.zero, on: display) }
        #expect(throws: SurfacePlacement.Refusal.self) { try console(CGSize(width: 380, height: CGFloat.nan), on: display) }
        #expect(throws: SurfacePlacement.Refusal.self) { try console(CGSize(width: 380, height: CGFloat.infinity), on: display) }
        #expect(throws: SurfacePlacement.Refusal.tooWide(width: 2020, visibleWidth: 1920)) { try console(CGSize(width: 1980, height: 400), on: display) }
        // A capsule pushed down to the bottom of the visible frame leaves no room.
        let low = CGRect(x: 790, y: -20, width: 340, height: 84)
        #expect(throws: SurfacePlacement.Refusal.self) {
            try SurfacePlacement.console(content: CGSize(width: 380, height: 400), capsule: low, on: display, gap: gap, margin: margin)
        }
    }
}

@Suite struct SurfaceOptionsTests {
    /// The options read from defaults of their own that hold only `values`; the defaults are removed after.
    private func load(_ values: [String: Any]) -> SurfaceOptions {
        let name = "dev.jarvis.app.tests.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: name)!
        defer { defaults.removePersistentDomain(forName: name) }
        for (key, value) in values { defaults.set(value, forKey: key) }
        return SurfaceOptions.load(defaults)
    }

    @Test func bothAreOffUnlessSet() {
        #expect(load([:]) == SurfaceOptions(consoleAtLaunch: false, panelsInCaptures: false))
    }

    @Test func storedSwitchesTurnThemOn() {
        #expect(load(["JarvisConsoleAtLaunch": true, "JarvisPanelsInCaptures": true]) == SurfaceOptions(consoleAtLaunch: true, panelsInCaptures: true))
    }

    /// A launch argument such as "-JarvisConsoleAtLaunch YES" reaches the defaults as the text YES.
    @Test func launchArgumentTextTurnsThemOn() {
        #expect(load(["JarvisConsoleAtLaunch": "YES"]) == SurfaceOptions(consoleAtLaunch: true, panelsInCaptures: false))
        #expect(load(["JarvisPanelsInCaptures": "true"]) == SurfaceOptions(consoleAtLaunch: false, panelsInCaptures: true))
        #expect(load(["JarvisConsoleAtLaunch": "NO", "JarvisPanelsInCaptures": false]) == SurfaceOptions())
    }
}
