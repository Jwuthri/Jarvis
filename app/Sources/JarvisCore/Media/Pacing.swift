import Foundation

/// Sizes and pacing of window and camera frames (the pure part of capture.js and camera.js). Times are
/// seconds on one monotonic clock, passed in by the caller.
public enum Capture {
    /// The gate looks at a thumbnail at most this often.
    public static let gateInterval = 0.25
    public static let thumbWidth = 32
    public static let thumbHeight = 18
    /// Mean absolute luma difference from the last sent frame, as a fraction of full scale, above which
    /// the window counts as changed.
    public static let changeThreshold: Float = 0.015
    /// Long edge of frames: every image costs the same tokens whatever its size, and 1024 px is the
    /// smallest long edge at which 14-16 px UI text is read reliably.
    public static let longEdge = 1024
    public static let jpegQuality = 0.6
    /// The brain measures the gap between frames when the last piece arrives, so jitter can make two
    /// frames sent exactly 1/fps apart arrive closer than that and be dropped; 10% above absorbs it.
    public static let paceMargin = 1.1
    /// Snapshots keep the native resolution up to this long edge, PNG first.
    public static let snapshotLongEdge = 3072
    public static let snapshotPNGMaxBytes = 4 * 1024 * 1024
    public static let snapshotJPEGQuality = 0.9
    /// What the sender can upload within the brain's transfer window (x-binary kind 5 limits.transfer_s).
    public static let snapshotMaxBytes = 5_000_000

    /// Output size for a source of width x height: long edge at most `longEdge`, aspect kept, never upscaled.
    public static func scaledSize(width: Int, height: Int, longEdge: Int = longEdge) -> (width: Int, height: Int) {
        precondition(width > 0 && height > 0, "source size \(width)x\(height) must be positive")
        let scale = min(1, Double(longEdge) / Double(max(width, height)))
        return (max(1, Int((Double(width) * scale).rounded())), max(1, Int((Double(height) * scale).rounded())))
    }

    /// The 32x18 luma thumbnail (Rec. 601, 0...255) of a BGRA image, each cell the mean of the pixels
    /// it covers. `bytesPerRow` may exceed width * 4 (row padding).
    public static func thumbnailLuma(bgra: UnsafeRawBufferPointer, width: Int, height: Int, bytesPerRow: Int) -> [Float] {
        precondition(width > 0 && height > 0 && bytesPerRow >= width * 4 && bgra.count >= bytesPerRow * (height - 1) + width * 4)
        var luma = [Float](repeating: 0, count: thumbWidth * thumbHeight)
        for cy in 0..<thumbHeight {
            let y0 = cy * height / thumbHeight
            let y1 = max(y0 + 1, (cy + 1) * height / thumbHeight)
            for cx in 0..<thumbWidth {
                let x0 = cx * width / thumbWidth
                let x1 = max(x0 + 1, (cx + 1) * width / thumbWidth)
                var sum: Float = 0
                // Sampling a sparse grid inside the cell keeps this cheap on a 1024 px frame.
                let stepY = max(1, (y1 - y0) / 4)
                let stepX = max(1, (x1 - x0) / 4)
                var count: Float = 0
                var y = y0
                while y < min(y1, height) {
                    var x = x0
                    while x < min(x1, width) {
                        let p = y * bytesPerRow + x * 4
                        sum += 0.114 * Float(bgra[p]) + 0.587 * Float(bgra[p + 1]) + 0.299 * Float(bgra[p + 2])
                        count += 1
                        x += stepX
                    }
                    y += stepY
                }
                luma[cy * thumbWidth + cx] = count > 0 ? sum / count : 0
            }
        }
        return luma
    }

    /// Mean absolute difference of two luma thumbnails as a fraction of full scale (0...1).
    public static func lumaDifference(_ a: [Float], _ b: [Float]) -> Float {
        precondition(a.count == b.count && !a.isEmpty, "thumbnails of \(a.count) and \(b.count) pixels cannot be compared")
        var sum: Float = 0
        for i in a.indices { sum += abs(a[i] - b[i]) }
        return sum / (Float(a.count) * 255)
    }

    /// The frame id after `id`: a u16 that wraps.
    public static func nextFrameId(_ id: UInt16) -> UInt16 { id &+ 1 }

    public enum ImageType: String, Sendable { case png = "image/png", jpeg = "image/jpeg" }

    /// The image type from the leading magic bytes, or nil.
    public static func imageType(_ data: Data) -> ImageType? {
        let png: [UInt8] = [0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]
        if data.count >= png.count && Array(data.prefix(png.count)) == png { return .png }
        if data.count >= 3 && Array(data.prefix(3)) == [0xFF, 0xD8, 0xFF] { return .jpeg }
        return nil
    }

    public enum SnapshotError: Error, Equatable, CustomStringConvertible {
        case tooLarge(Int)
        case wrongFormat(expected: ImageType)

        public var description: String {
            switch self {
            case .tooLarge(let bytes): "the snapshot is too large to send (\(bytes) bytes)"
            case .wrongFormat(let type): "the encoder did not produce \(type.rawValue)"
            }
        }
    }

    /// Encode a snapshot already at its final size: PNG first, JPEG at `snapshotJPEGQuality` when the PNG
    /// is over `snapshotPNGMaxBytes`. `encode(type, quality)` returns the image bytes.
    public static func encodeSnapshot(_ encode: (ImageType, Double?) throws -> Data) throws -> (type: ImageType, data: Data) {
        var type = ImageType.png
        var data = try encode(type, nil)
        if data.count > snapshotPNGMaxBytes {
            type = .jpeg
            data = try encode(type, snapshotJPEGQuality)
        }
        guard imageType(data) == type else { throw SnapshotError.wrongFormat(expected: type) }
        guard data.count <= snapshotMaxBytes else { throw SnapshotError.tooLarge(data.count) }
        return (type, data)
    }
}

/// When to send a window frame. Use: if `wantsThumbnail(now)`, make a thumbnail and ask `reason`; if a
/// reason comes back, encode and queue the frame, then call `markSent` with the time it was queued and
/// the same thumbnail.
public struct FrameGate: Sendable {
    public enum Reason: String, Sendable { case start, change, heartbeat }

    private var fps: Double = 0
    private var heartbeat: Double = .infinity
    private var lastSentAt: Double?
    private var lastThumb: [Float]?
    private var lastCheckAt: Double = -.infinity
    private var forced = true  // one forced frame when sharing starts

    public init() {}

    /// Apply a pace. When frames resume after a pause, the next one is forced: the model may have missed
    /// what happened while frames were paused.
    public mutating func setPace(_ pace: CapturePace) {
        if fps == 0 && pace.screenFps > 0 { forced = true }
        fps = max(0, pace.screenFps)
        heartbeat = pace.heartbeatS
    }

    public mutating func force() { forced = true }

    /// True when a thumbnail check is due. A true answer counts as a check.
    public mutating func wantsThumbnail(now: Double) -> Bool {
        guard fps > 0 else { return false }
        if let lastSentAt, now - lastSentAt < Capture.paceMargin / fps { return false }
        guard now - lastCheckAt >= Capture.gateInterval else { return false }
        lastCheckAt = now
        return true
    }

    public func reason(now: Double, thumb: [Float]) -> Reason? {
        if forced { return .start }
        guard let lastThumb, let lastSentAt else { return .start }
        if Capture.lumaDifference(thumb, lastThumb) > Capture.changeThreshold { return .change }
        if now - lastSentAt >= heartbeat { return .heartbeat }
        return nil
    }

    public mutating func markSent(now: Double, thumb: [Float]) {
        lastSentAt = now
        lastThumb = thumb
        forced = false
    }
}

/// When to send a camera frame: at most one per 1/camera_fps (with the gate's margin), none at 0. A
/// camera image changes with every frame, so there is no change gate.
public struct CameraPacer: Sendable {
    private var fps: Double = 0
    private var lastSentAt: Double?

    public init() {}

    public mutating func setPace(_ pace: CapturePace) { fps = max(0, pace.cameraFps) }

    public func due(now: Double) -> Bool {
        guard fps > 0 else { return false }
        guard let lastSentAt else { return true }
        return now - lastSentAt >= Capture.paceMargin / fps
    }

    public mutating func markSent(now: Double) { lastSentAt = now }
}
