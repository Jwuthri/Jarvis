import AppKit
import CoreMedia
import JarvisCore
import os
import ScreenCaptureKit

/// One shared window, chosen by the user in the system's own picker (single windows only), or one whole
/// display chosen in the app's share menu. A display's frames leave out Jarvis's own windows (the panels and
/// the cursor overlay) and every app on the deny list (`DeniedApps`), and no frame is kept or sent while a
/// deny-listed app is in front. The stream delivers the source at native resolution (long edge at most
/// 3072 px) and at most 5 frames per second; the media hub keeps the newest frame, scales the frames it
/// sends to 1024 px, and a look_closely snapshot is that newest frame, as in the web page. Pictures stay
/// in memory and are never written to disk or a log.
@MainActor
final class WindowShare: NSObject {
    enum Failure: LocalizedError {
        case busy
        case pickerFailed(String)
        case noDisplay

        var errorDescription: String? {
            switch self {
            case .busy: "The window picker is already open."
            case .pickerFailed(let reason): "The window picker failed: \(reason)"
            case .noDisplay: "No display to share was found."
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
    /// A shared display paused for this deny-listed app in front, or went on (nil).
    var onPaused: (@MainActor (String?) -> Void)?
    /// The workspace observers while a display is shared.
    private var watchers: [NSObjectProtocol] = []

    /// The displays the user can share whole.
    static func displays() -> [ShareDisplay] {
        NSScreen.screens.compactMap { screen in
            guard let number = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber else { return nil }
            return ShareDisplay(id: number.uint32Value, name: screen.localizedName)
        }
    }

    init(hub: MediaHub) {
        self.hub = hub
    }

    /// Share a window (nil when the user cancelled the picker) or a whole display.
    func open(_ target: ShareTarget) async throws -> ShareInfo? {
        guard picking == nil, stream == nil else { throw Failure.busy }
        guard case .display(let id) = target else { return try await openWindow() }
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        let wanted = id == 0 ? CGMainDisplayID() : id
        guard let display = content.displays.first(where: { $0.displayID == wanted }) ?? content.displays.first else { throw Failure.noDisplay }
        displayId = display.displayID
        let info = try await startStream(Self.screenFilter(display, content), kind: .screen)
        watchApps()
        return info
    }

    private var displayId: CGDirectDisplayID?

    /// The whole display without Jarvis's own windows and without the deny-listed apps that run now.
    private static func screenFilter(_ display: SCDisplay, _ content: SCShareableContent) -> SCContentFilter {
        let own = Bundle.main.bundleIdentifier
        let excluded = content.applications.filter { $0.bundleIdentifier == own || DeniedApps.names[$0.bundleIdentifier] != nil }
        return SCContentFilter(display: display, excludingApplications: excluded, exceptingWindows: [])
    }

    /// While a display is shared: pause when a deny-listed app comes to the front, and cut out apps launched
    /// after the share began.
    private func watchApps() {
        let center = NSWorkspace.shared.notificationCenter
        watchers = [
            center.addObserver(forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.updatePause() }
            },
            center.addObserver(forName: NSWorkspace.didLaunchApplicationNotification, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.refreshFilter() }
            },
        ]
        updatePause()
    }

    private func updatePause() {
        guard stream != nil else { return }
        let front = NSWorkspace.shared.frontmostApplication?.bundleIdentifier
        let app = front.flatMap { DeniedApps.names[$0] }
        hub.setScreenPaused(app != nil)
        onPaused?(app)
    }

    private func refreshFilter() {
        guard let stream, let displayId else { return }
        Task { @MainActor [log] in
            do {
                let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
                guard self.stream === stream, let display = content.displays.first(where: { $0.displayID == displayId }) else { return }
                let filter = Self.screenFilter(display, content)
                try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                    stream.updateContentFilter(filter) { error in
                        if let error { continuation.resume(throwing: error) } else { continuation.resume() }
                    }
                }
            } catch {
                log.error("updating the screen filter: \(error.localizedDescription, privacy: .public)")
            }
        }
    }

    private func openWindow() async throws -> ShareInfo? {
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
            return try await startStream(chosen, kind: .window)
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
        displayId = nil
        watchers.forEach(NSWorkspace.shared.notificationCenter.removeObserver)
        watchers = []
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
        var errorDescription: String? { "the shared window or screen has no picture now" }
    }

    // MARK: - Private

    private func startStream(_ chosen: SCContentFilter, kind: ShareKind) async throws -> ShareInfo {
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
        log.info("sharing a \(kind.rawValue, privacy: .public) of \(native.width)x\(native.height) px")
        let label = kind == .screen ? "Entire screen" : Self.label(chosen)
        return ShareInfo(label: label, width: native.width, height: native.height, kind: kind)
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
