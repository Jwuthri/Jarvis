import Foundation
import Testing
@testable import JarvisCore

private func pace(_ screen: Double, camera: Double = 0, heartbeat: Double = 30) -> CapturePace {
    CapturePace(screenFps: screen, cameraFps: camera, heartbeatS: heartbeat)
}

private let thumbA = [Float](repeating: 100, count: 32 * 18)
private let thumbB = [Float](repeating: 110, count: 32 * 18)  // differs by 10/255 = 0.039

@Suite struct PacingTests {
    @Test func scaledSize() {
        #expect(Capture.scaledSize(width: 3024, height: 1964) == (1024, 665))
        #expect(Capture.scaledSize(width: 800, height: 600) == (800, 600), "never upscaled")
        #expect(Capture.scaledSize(width: 1964, height: 3024, longEdge: 3072) == (1964, 3024))
        #expect(Capture.scaledSize(width: 10000, height: 1) == (1024, 1))
    }

    @Test func thumbnailLumaOfAFlatImageAndPadding() {
        // 64x36 BGRA with 16 bytes of padding per row; blue 0, green 255, red 0 -> luma 0.587 * 255.
        let width = 64, height = 36, bytesPerRow = 64 * 4 + 16
        var bytes = [UInt8](repeating: 7, count: bytesPerRow * height)
        for y in 0..<height {
            for x in 0..<width {
                let p = y * bytesPerRow + x * 4
                bytes[p] = 0; bytes[p + 1] = 255; bytes[p + 2] = 0; bytes[p + 3] = 255
            }
        }
        let luma = bytes.withUnsafeBytes { Capture.thumbnailLuma(bgra: $0, width: width, height: height, bytesPerRow: bytesPerRow) }
        #expect(luma.count == 576)
        #expect(luma.allSatisfy { abs($0 - 0.587 * 255) < 0.01 })
    }

    @Test func thumbnailOfAnImageSmallerThanTheGrid() {
        let bytes = [UInt8](repeating: 200, count: 4 * 4 * 4)
        let luma = bytes.withUnsafeBytes { Capture.thumbnailLuma(bgra: $0, width: 4, height: 4, bytesPerRow: 16) }
        #expect(luma.allSatisfy { abs($0 - 200) < 0.01 })
    }

    @Test func lumaDifference() {
        #expect(Capture.lumaDifference(thumbA, thumbA) == 0)
        #expect(abs(Capture.lumaDifference(thumbA, thumbB) - 10.0 / 255) < 1e-6)
    }

    @Test func frameIdWraps() { #expect(Capture.nextFrameId(65535) == 0) }

    @Test func imageType() {
        #expect(Capture.imageType(Data([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0])) == .png)
        #expect(Capture.imageType(Data([0xFF, 0xD8, 0xFF, 0xE0])) == .jpeg)
        #expect(Capture.imageType(Data([0xFF, 0xD8])) == nil)
    }

    @Test func snapshotIsPNGUnlessTooLarge() throws {
        let png = Data([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + Data(count: 100)
        let small = try Capture.encodeSnapshot { type, _ in type == .png ? png : Data() }
        #expect(small.type == .png && small.data == png)

        let bigPNG = Data([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + Data(count: Capture.snapshotPNGMaxBytes)
        let jpeg = Data([0xFF, 0xD8, 0xFF]) + Data(count: 1000)
        var asked: [(Capture.ImageType, Double?)] = []
        let large = try Capture.encodeSnapshot { type, quality in
            asked.append((type, quality))
            return type == .png ? bigPNG : jpeg
        }
        #expect(large.type == .jpeg && large.data == jpeg)
        #expect(asked.count == 2 && asked[1].1 == 0.9)

        let hugeJPEG = Data([0xFF, 0xD8, 0xFF]) + Data(count: Capture.snapshotMaxBytes)
        #expect(throws: Capture.SnapshotError.tooLarge(hugeJPEG.count)) {
            try Capture.encodeSnapshot { type, _ in type == .png ? bigPNG : hugeJPEG }
        }
        #expect(throws: Capture.SnapshotError.wrongFormat(expected: .png)) { try Capture.encodeSnapshot { _, _ in jpeg } }
    }
}

/// One gate check, outside #expect (which cannot hold a mutating call).
private func check(_ gate: inout FrameGate, _ now: Double) -> Bool { gate.wantsThumbnail(now: now) }

@Suite struct FrameGateTests {
    @Test func nothingAtZeroFps() {
        var gate = FrameGate()
        #expect(check(&gate, 10) == false)
    }

    @Test func firstFrameIsForcedThenChangesAndHeartbeat() {
        var gate = FrameGate()
        gate.setPace(pace(1, heartbeat: 5))
        #expect(check(&gate, 0) == true)
        #expect(gate.reason(now: 0, thumb: thumbA) == .start)
        gate.markSent(now: 0, thumb: thumbA)
        // Within 1.1 / fps of the last frame, no check at all.
        #expect(check(&gate, 1.0) == false)
        #expect(check(&gate, 1.2) == true)
        #expect(gate.reason(now: 1.2, thumb: thumbA) == nil, "unchanged")
        #expect(check(&gate, 1.3) == false, "checks at most every 250 ms")
        #expect(check(&gate, 1.5) == true)
        #expect(gate.reason(now: 1.5, thumb: thumbB) == .change)
        #expect(gate.reason(now: 5.0, thumb: thumbA) == .heartbeat)
    }

    @Test func resumingAfterAPauseForcesAFrame() {
        var gate = FrameGate()
        gate.setPace(pace(1))
        gate.markSent(now: 0, thumb: thumbA)
        #expect(gate.reason(now: 2, thumb: thumbA) == nil)
        gate.setPace(pace(0))
        gate.setPace(pace(0.5))
        #expect(gate.reason(now: 3, thumb: thumbA) == .start)
        gate.markSent(now: 3, thumb: thumbA)
        gate.force()
        #expect(gate.reason(now: 4, thumb: thumbA) == .start)
    }

    @Test func cameraPacer() {
        var pacer = CameraPacer()
        #expect(!pacer.due(now: 0))
        pacer.setPace(pace(1, camera: 0.5))
        #expect(pacer.due(now: 0))
        pacer.markSent(now: 0)
        #expect(!pacer.due(now: 2.1))
        #expect(pacer.due(now: 2.2))
    }
}

@Suite struct SenderTests {
    private func decode(_ messages: [Data]) throws -> [Frame] { try messages.map(Frame.decode) }

    @Test func micGoesFirstThenTwoPieces() throws {
        var sender = Sender()
        sender.enqueueFrame(.screen, id: 3, jpeg: Data(repeating: 1, count: 8176 * 2 + 10))
        let frames = try decode(sender.tick(micPCM: Data(count: 960), bufferedBytes: 0, nowUs: 7))
        #expect(frames.map(\.kind) == [.mic, .screen, .screen])
        #expect(frames[1].flags == FrameFlag.first && frames[1].payload.count == 8176 && frames[1].stream == 3)
        #expect(frames[2].flags == 0 && frames.allSatisfy { $0.tUs == 7 })
        let last = try decode(sender.tick(micPCM: nil, bufferedBytes: 0, nowUs: 8))
        #expect(last.count == 1 && last[0].flags == FrameFlag.last && last[0].payload.count == 10 && last[0].seq == 2)
        #expect(sender.queuedPieces == 0)
    }

    @Test func playedAudioGoesJustBeforeTheMicAndOnlyWithIt() throws {
        var sender = Sender()
        let frames = try decode(sender.tick(micPCM: Data(count: 960), playedPCM: Data(count: 480), bufferedBytes: 0, nowUs: 0))
        #expect(frames.map(\.kind) == [.played, .mic])
        #expect(frames[0].payload.count == 480 && frames[0].seq == 0 && frames[1].seq == 0)
        // The mic is muted: what was played goes nowhere, so the brain's canceller sees neither stream.
        #expect(sender.tick(micPCM: nil, playedPCM: Data(count: 480), bufferedBytes: 0, nowUs: 0).isEmpty)
    }

    @Test func onePieceImageHasBothFlags() throws {
        var sender = Sender()
        sender.enqueueSnapshot(id: 9, image: Data([1, 2, 3]))
        let frames = try decode(sender.tick(micPCM: nil, bufferedBytes: 0, nowUs: 0))
        #expect(frames.count == 1 && frames[0].kind == .snapshot && frames[0].flags == FrameFlag.first | FrameFlag.last)
    }

    @Test func backpressureStopsImagesNotAudio() throws {
        var sender = Sender()
        sender.enqueueFrame(.screen, id: 0, jpeg: Data(count: 100))
        let frames = try decode(sender.tick(micPCM: Data(count: 960), bufferedBytes: Sender.maxBufferedBytes, nowUs: 0))
        #expect(frames.map(\.kind) == [.mic])
        #expect(sender.queuedPieces == 1)
    }

    @Test func snapshotsGoBeforeFrames() throws {
        var sender = Sender()
        sender.enqueueFrame(.screen, id: 1, jpeg: Data(count: 10))
        sender.enqueueSnapshot(id: 4, image: Data(count: 10))
        let frames = try decode(sender.tick(micPCM: nil, bufferedBytes: 0, nowUs: 0))
        #expect(frames.map(\.kind) == [.snapshot, .screen])
    }

    @Test func newerFrameReplacesAWaitingOneButNotAStartedOne() throws {
        var sender = Sender()
        let big = Data(count: 8176 * 3)
        sender.enqueueFrame(.screen, id: 1, jpeg: big)
        _ = sender.tick(micPCM: nil, bufferedBytes: 0, nowUs: 0)  // frame 1 started
        sender.enqueueFrame(.screen, id: 2, jpeg: Data(count: 10))
        sender.enqueueFrame(.screen, id: 3, jpeg: Data(count: 10))  // replaces 2
        let frames = try decode(sender.tick(micPCM: nil, bufferedBytes: 0, nowUs: 0))
        #expect(frames.map(\.stream) == [1, 3])
        #expect(frames[0].flags == FrameFlag.last)
        #expect(frames.map(\.seq) == [2, 3], "seq counts what was sent, so a replaced frame leaves no gap")
    }

    @Test func dropping() {
        var sender = Sender()
        sender.enqueueFrame(.camera, id: 1, jpeg: Data(count: 10))
        sender.enqueueFrame(.screen, id: 1, jpeg: Data(count: 10))
        sender.enqueueSnapshot(id: 5, image: Data(count: 10))
        sender.enqueueSnapshot(id: 6, image: Data(count: 10))
        sender.dropFrames(.camera)
        #expect(sender.queuedPieces == 3)
        let first = sender.dropSnapshot(id: 5)
        let again = sender.dropSnapshot(id: 5)
        let rest = sender.dropSnapshots()
        #expect(first && !again)
        #expect(rest == [6])
        #expect(sender.queuedPieces == 1)
    }
}

@Suite struct ScreenGeometryTests {
    /// The main display 1512 x 982 points; a second display of 1920 x 1080 to its left (tops aligned) and
    /// a third above it. Their frames in the protocol's points (top-left origin, y down) and in AppKit's
    /// (bottom-left origin, y up), as macOS reports them.
    @Test func protocolPointsLandOnTheRightDisplay() {
        let mainHeight = 982.0
        let left = ScreenGeometry.appKitRect(x: -1920, y: 0, width: 1920, height: 1080, mainDisplayHeight: mainHeight)
        #expect(left == CGRect(x: -1920, y: -98, width: 1920, height: 1080))
        let above = ScreenGeometry.appKitRect(x: -200, y: -1080, width: 1920, height: 1080, mainDisplayHeight: mainHeight)
        #expect(above == CGRect(x: -200, y: 982, width: 1920, height: 1080))
        #expect(ScreenGeometry.appKitRect(x: 0, y: 0, width: 1512, height: 982, mainDisplayHeight: mainHeight) == CGRect(x: 0, y: 0, width: 1512, height: 982))

        #expect(ScreenGeometry.appKitPoint(x: 0, y: 0, mainDisplayHeight: mainHeight) == CGPoint(x: 0, y: 982))
        let onLeft = ScreenGeometry.appKitPoint(x: -960, y: 540, mainDisplayHeight: mainHeight)
        #expect(onLeft == CGPoint(x: -960, y: 442) && left.contains(onLeft))
        let onAbove = ScreenGeometry.appKitPoint(x: 760, y: -540, mainDisplayHeight: mainHeight)
        #expect(onAbove == CGPoint(x: 760, y: 1522) && above.contains(onAbove))
    }

    @Test func pointerTipSitsAtThePanelsTopLeftCorner() {
        let frame = ScreenGeometry.pointerFrame(tip: CGPoint(x: 100, y: 500), size: CGSize(width: 340, height: 48), inset: 2)
        #expect(frame == CGRect(x: 98, y: 454, width: 340, height: 48))
        #expect(frame.minX + 2 == 100 && frame.maxY - 2 == 500)
    }
}
