@preconcurrency import AVFoundation
import JarvisCore
import os

/// The camera: the default video device at about 1280x720 and at most 5 frames per second, frames handed
/// to the media hub (which scales them to 1024 px and paces them), and the session for the preview. Off
/// until the user turns it on; nothing is kept between uses.
@MainActor
final class CameraCapture: NSObject {
    enum Failure: LocalizedError {
        case denied
        case noCamera
        case cannotUse(String)

        var errorDescription: String? {
            switch self {
            case .denied: "Jarvis may not use the camera. Allow it in System Settings > Privacy & Security > Camera."
            case .noCamera: "No camera was found."
            case .cannotUse(let reason): "The camera cannot be used: \(reason)"
            }
        }
    }

    private let hub: MediaHub
    private let log = Logger(subsystem: BrainSettings.defaultsDomain, category: "camera")
    private let queue = DispatchQueue(label: "jarvis.camera", qos: .userInitiated)
    private var observers: [NSObjectProtocol] = []
    /// The running session, for the preview.
    private(set) var session: AVCaptureSession?
    /// The camera went away or failed.
    var onEnded: (@MainActor (String) -> Void)?

    init(hub: MediaHub) {
        self.hub = hub
    }

    /// Open the default camera; returns its name.
    func open() async throws -> String {
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized:
            break
        case .notDetermined:
            guard await AVCaptureDevice.requestAccess(for: .video) else { throw Failure.denied }
        default:
            throw Failure.denied
        }
        guard let device = AVCaptureDevice.default(for: .video) else { throw Failure.noCamera }
        let session = AVCaptureSession()
        session.beginConfiguration()
        if session.canSetSessionPreset(.hd1280x720) { session.sessionPreset = .hd1280x720 }
        do {
            let input = try AVCaptureDeviceInput(device: device)
            guard session.canAddInput(input) else { throw Failure.cannotUse("the camera input was refused") }
            session.addInput(input)
        } catch let error as Failure {
            throw error
        } catch {
            throw Failure.cannotUse(error.localizedDescription)
        }
        let output = AVCaptureVideoDataOutput()
        output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
        output.alwaysDiscardsLateVideoFrames = true
        output.setSampleBufferDelegate(self, queue: queue)
        guard session.canAddOutput(output) else { throw Failure.cannotUse("the frame output was refused") }
        session.addOutput(output)
        session.commitConfiguration()
        limitFrameRate(device)

        observers = [
            NotificationCenter.default.addObserver(forName: AVCaptureSession.runtimeErrorNotification, object: session, queue: .main) { [weak self] note in
                let error = (note.userInfo?[AVCaptureSessionErrorKey] as? Error)?.localizedDescription ?? "unknown error"
                MainActor.assumeIsolated { self?.onEnded?("the camera failed: \(error)") }
            },
            NotificationCenter.default.addObserver(forName: AVCaptureDevice.wasDisconnectedNotification, object: device, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.onEnded?("the camera was disconnected") }
            },
        ]
        hub.setCamera(true)
        await withCheckedContinuation { continuation in
            queue.async {
                session.startRunning()
                continuation.resume()
            }
        }
        self.session = session
        return device.localizedName
    }

    func close() {
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
        hub.setCamera(false)
        guard let session else { return }
        self.session = nil
        queue.async { session.stopRunning() }
    }

    /// At most 5 frames per second when the camera offers it: more only costs power.
    private func limitFrameRate(_ device: AVCaptureDevice) {
        let fiveFps = CMTime(value: 1, timescale: 5)
        let supported = device.activeFormat.videoSupportedFrameRateRanges.contains { $0.minFrameDuration <= fiveFps && fiveFps <= $0.maxFrameDuration }
        guard supported else {
            log.info("the camera cannot run at 5 fps; it runs at its own rate")
            return
        }
        do {
            try device.lockForConfiguration()
            // The longest frame duration first, so the shortest never exceeds it (AVFoundation raises then).
            device.activeVideoMaxFrameDuration = fiveFps
            device.activeVideoMinFrameDuration = fiveFps
            device.unlockForConfiguration()
        } catch {
            log.info("the camera frame rate could not be limited: \(error.localizedDescription, privacy: .public)")
        }
    }
}

extension CameraCapture: AVCaptureVideoDataOutputSampleBufferDelegate {
    nonisolated func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        guard let pixelBuffer = sampleBuffer.imageBuffer else { return }
        hub.cameraFrame(pixelBuffer)
    }
}
