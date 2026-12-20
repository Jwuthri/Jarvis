import CoreMedia
import JarvisCore
import os
import ScreenCaptureKit

/// One shared window, chosen by the user in the system's own picker, which offers single windows only
/// (never a whole screen). The stream delivers the window at native resolution (long edge at most
/// 3072 px) and at most 5 frames per second; the media hub keeps the newest frame, scales the frames it
/// sends to 1024 px, and a look_closely snapshot is that newest frame, as in the web page. Pictures stay
/// in memory and are never written to disk or a log.
@MainActor
final class WindowShare: NSObject {
    enum Failure: LocalizedError {
        case busy
        case pickerFailed(String)

        var errorDescription: String? {
            switch self {
            case .busy: "The window picker is already open."
            case .pickerFailed(let reason): "The window picker failed: \(reason)"
            }
        }
    }

    /// The window picker allows at most this many frames per second; the brain's pace is lower.
    static let captureMaxFps: Int32 = 5

    private let hub: MediaHub
    private let log = Logger(subsystem: BrainSettings.defaultsDomain, category: "share")
    private let frames = DispatchQueue(label: "jarvis.share", qos: .userInitiated)
    private var picking: CheckedContinuation<SCContentFilter?, Error>?
    private var stream: SCStream?
    private var filter: SCContentFilter?
    /// The user stopped sharing from the system, or the stream failed.
    var onEnded: (@MainActor (String?) -> Void)?

    init(hub: MediaHub) {
        self.hub = hub
    }

    /// Show the picker and start the stream for the chosen window. Nil when the user cancelled.
    func open() async throws -> ShareInfo? {
        guard picking == nil, stream == nil else { throw Failure.busy }
        let picker = SCContentSharingPicker.shared
        var configuration = SCContentSharingPickerConfiguration()
        configuration.allowedPickerModes = .singleWindow
        // Sharing Jarvis itself would only show the model its own transcript; switching sources mid-share
        // would bypass the window-only rule.
        configuration.excludedBundleIDs = Bundle.main.bundleIdentifier.map { [$0] } ?? []
        configuration.allowsChangingSelectedContent = false
        picker.defaultConfiguration = configuration
        picker.maximumStreamCount = 1
        picker.add(self)
        picker.isActive = true
        let chosen: SCContentFilter?
        do {
            chosen = try await withCheckedThrowingContinuation { continuation in
                picking = continuation
                picker.present(using: .window)
            }
        } catch {
            endPicker()
            throw error
        }
        guard let chosen else {
            endPicker()
            return nil
        }
        do {
            return try await startStream(chosen)
        } catch {
            endPicker()
            throw error
        }
    }

    func close() {
        if let picking {
            self.picking = nil
            picking.resume(returning: nil)
        }
        let stream = self.stream
        self.stream = nil
        filter = nil
        endPicker()
        guard let stream else { return }
        stream.stopCapture { @Sendable [log] error in
            if let error { log.error("stopping the window stream: \(error.localizedDescription, privacy: .public)") }
        }
    }

    /// The window's newest frame at native resolution (long edge at most 3072 px), encoded for look_closely.
    func snapshot() async throws -> Data {
        guard stream != nil, let frame = hub.latestScreenFrame() else { throw SnapshotUnavailable() }
        let buffer = Unchecked(value: frame)
        return try await withCheckedThrowingContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                continuation.resume(with: Result { try ImageCoding.snapshot(try ImageCoding.cgImage(buffer.value)) })
            }
        }
    }

    struct SnapshotUnavailable: LocalizedError {
        var errorDescription: String? { "the shared window has not sent a picture yet" }
    }

    // MARK: - Private

    private func startStream(_ chosen: SCContentFilter) async throws -> ShareInfo {
        let native = Self.pixelSize(chosen)
        let stream = SCStream(filter: chosen, configuration: Self.configuration(for: native), delegate: self)
        try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: frames)
        // Before the capture starts: a still window sends one frame and then nothing until it changes.
        hub.setSharing(true)
        do {
            // The completion-handler form: the async one sends the non-Sendable stream off the main actor.
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                stream.startCapture { error in
                    if let error { continuation.resume(throwing: error) } else { continuation.resume() }
                }
            }
        } catch {
            hub.setSharing(false)
            throw error
        }
        self.stream = stream
        filter = chosen
        log.info("sharing a window of \(native.width)x\(native.height) px")
        return ShareInfo(label: Self.label(chosen), width: native.width, height: native.height)
    }

    private func endPicker() {
        let picker = SCContentSharingPicker.shared
        picker.remove(self)
        picker.isActive = false
        hub.setSharing(false)
    }

    private static func configuration(for native: (width: Int, height: Int)) -> SCStreamConfiguration {
        let size = Capture.scaledSize(width: native.width, height: native.height, longEdge: Capture.snapshotLongEdge)
        let configuration = SCStreamConfiguration()
        configuration.width = size.width
        configuration.height = size.height
        configuration.minimumFrameInterval = CMTime(value: 1, timescale: captureMaxFps)
        configuration.pixelFormat = kCVPixelFormatType_32BGRA
        // The hub keeps one frame and the encoder may hold another: leave the stream room.
        configuration.queueDepth = 5
        configuration.showsCursor = false
        configuration.ignoreShadowsSingleWindow = true
        // The frame size is set from the window at start; a resized window is scaled into it.
        configuration.preservesAspectRatio = true
        return configuration
    }

    private static func pixelSize(_ filter: SCContentFilter) -> (width: Int, height: Int) {
        let scale = CGFloat(filter.pointPixelScale)
        return (max(1, Int((filter.contentRect.width * scale).rounded())), max(1, Int((filter.contentRect.height * scale).rounded())))
    }

    private static func label(_ filter: SCContentFilter) -> String {
        if #available(macOS 15.2, *), let window = filter.includedWindows.first {
            let app = window.owningApplication?.applicationName ?? ""
            let title = window.title ?? ""
            let parts = [app, title].filter { !$0.isEmpty }
            if !parts.isEmpty { return parts.joined(separator: ": ") }
        }
        return "a window"
    }

}

extension WindowShare: SCContentSharingPickerObserver {
    nonisolated func contentSharingPicker(_ picker: SCContentSharingPicker, didCancelFor stream: SCStream?) {
        let id = stream.map(ObjectIdentifier.init)
        MainActor.assumeIsolatedOrHop {
            if let picking = self.picking {
                self.picking = nil
                picking.resume(returning: nil)
            } else if let id, id == self.stream.map(ObjectIdentifier.init) {
                self.onEnded?(nil)
            }
        }
    }

    nonisolated func contentSharingPicker(_ picker: SCContentSharingPicker, didUpdateWith filter: SCContentFilter, for stream: SCStream?) {
        // The filter is handed over once, from the picker to the main thread, and not touched here again.
        let chosen = Unchecked(value: filter)
        MainActor.assumeIsolatedOrHop {
            guard let picking = self.picking else { return }
            self.picking = nil
            picking.resume(returning: chosen.value)
        }
    }

    nonisolated func contentSharingPickerStartDidFailWithError(_ error: Error) {
        let message = error.localizedDescription
        MainActor.assumeIsolatedOrHop {
            guard let picking = self.picking else { return }
            self.picking = nil
            picking.resume(throwing: Failure.pickerFailed(message))
        }
    }
}

extension WindowShare: SCStreamDelegate, SCStreamOutput {
    nonisolated func stream(_ stream: SCStream, didStopWithError error: Error) {
        let nsError = error as NSError
        // Stopped by the user from the system's own control: not an error.
        let message = nsError.domain == SCStreamErrorDomain && nsError.code == SCStreamError.Code.userStopped.rawValue ? nil : error.localizedDescription
        let id = ObjectIdentifier(stream)
        MainActor.assumeIsolatedOrHop {
            guard id == self.stream.map(ObjectIdentifier.init) else { return }
            self.onEnded?(message)
        }
    }

    nonisolated func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sampleBuffer.isValid,
              let attachments = CMSampleBufferGetSampleAttachmentsArray(sampleBuffer, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
              let info = attachments.first,
              let rawStatus = info[.status] as? Int, let status = SCFrameStatus(rawValue: rawStatus),
              status == .complete || status == .started,
              let pixelBuffer = sampleBuffer.imageBuffer
        else { return }
        hub.screenFrame(pixelBuffer)
    }
}

/// A value moved between threads by hand, where the compiler cannot see that only one side uses it.
struct Unchecked<Value>: @unchecked Sendable {
    let value: Value
}

extension MainActor {
    /// Run on the main actor: at once when already on the main thread, else queued to it.
    static func assumeIsolatedOrHop(_ body: @escaping @MainActor @Sendable () -> Void) {
        if Thread.isMainThread {
            MainActor.assumeIsolated(body)
        } else {
            DispatchQueue.main.async { MainActor.assumeIsolated(body) }
        }
    }
}
