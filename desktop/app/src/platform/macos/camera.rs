//! The camera, with AVFoundation: the default video device at 1280 x 720 when it offers that size,
//! frames in 32-bit BGRA. The newest frame stays in memory in the feed's frame slot; pixels are never
//! copied, written to disk or logged.
//!
//! Threads: `open` may be called from any thread. The session is configured, started and stopped on a
//! serial queue of its own (starting blocks), frames arrive on a second serial queue, and the feed's
//! handle may be dropped on any thread. The feed ends when the session reports a runtime error or the
//! camera is disconnected.

use std::ptr::NonNull;
use std::sync::{Arc, Mutex};

use block2::RcBlock;
use dispatch2::{DispatchQueue, DispatchRetained};
use objc2::rc::Retained;
use objc2::runtime::{AnyObject, Bool, NSObject, NSObjectProtocol, ProtocolObject};
use objc2::{AnyThread, DefinedClass, define_class, msg_send};
use objc2_av_foundation::{
    AVAuthorizationStatus, AVCaptureConnection, AVCaptureDevice, AVCaptureDeviceInput,
    AVCaptureDeviceWasDisconnectedNotification, AVCaptureOutput, AVCaptureSession,
    AVCaptureSessionErrorKey, AVCaptureSessionPreset1280x720,
    AVCaptureSessionRuntimeErrorNotification, AVCaptureVideoDataOutput,
    AVCaptureVideoDataOutputSampleBufferDelegate, AVMediaTypeVideo,
};
use objc2_core_media::CMSampleBuffer;
use objc2_core_video::{kCVPixelBufferPixelFormatTypeKey, kCVPixelFormatType_32BGRA};
use objc2_foundation::{
    NSDictionary, NSError, NSNotification, NSNotificationCenter, NSNotificationName, NSNumber,
    NSString,
};

use super::super::{CameraEvent, CameraFeed, FrameSlot, PlatformError, Sink};
use super::pixels::{Lifecycle, frame_from_sample_buffer, publish};

const ACCESS_OFF: &str = "Camera access is off for Jarvis. Turn it on in System Settings > Privacy & Security > Camera, then try again.";
const NOT_AVAILABLE: &str = "The camera is not available on this Mac.";

/// Open the default camera. Returns at once; later Started or Failed reaches `sink`, and after
/// Started, Ended at most once.
pub fn open(sink: Sink<CameraEvent>) -> Result<(), PlatformError> {
    // SAFETY: reading an immutable framework constant.
    if unsafe { AVMediaTypeVideo }.is_none() {
        return Err(PlatformError(NOT_AVAILABLE.into()));
    }
    let queue = DispatchQueue::new("app.jarvis.camera-session", None);
    let session_queue = queue.clone();
    queue.exec_async(move || check_access(sink, session_queue));
    Ok(())
}

/// Ask for camera access when the user has not answered yet, then start. Session queue.
fn check_access(sink: Sink<CameraEvent>, queue: DispatchRetained<DispatchQueue>) {
    // SAFETY: reading an immutable framework constant.
    let Some(video) = (unsafe { AVMediaTypeVideo }) else {
        sink(CameraEvent::Failed(NOT_AVAILABLE.into()));
        return;
    };
    // SAFETY: `video` is AVMediaTypeVideo, one of the two media types this call accepts.
    match unsafe { AVCaptureDevice::authorizationStatusForMediaType(video) } {
        AVAuthorizationStatus::Authorized => start(sink, queue),
        AVAuthorizationStatus::NotDetermined => {
            let reply = RcBlock::new(move |granted: Bool| {
                if granted.as_bool() {
                    let (sink, session_queue) = (sink.clone(), queue.clone());
                    queue.exec_async(move || start(sink, session_queue));
                } else {
                    sink(CameraEvent::Failed(ACCESS_OFF.into()));
                }
            });
            // SAFETY: as above; the reply only uses thread-safe values, as it runs on any queue.
            unsafe { AVCaptureDevice::requestAccessForMediaType_completionHandler(video, &reply) };
        }
        AVAuthorizationStatus::Denied | AVAuthorizationStatus::Restricted => {
            sink(CameraEvent::Failed(ACCESS_OFF.into()));
        }
        other => sink(CameraEvent::Failed(format!(
            "Camera access could not be checked (status {}).",
            other.0
        ))),
    }
}

/// Configure and start the session. Session queue: `startRunning` blocks until the camera runs.
fn start(sink: Sink<CameraEvent>, queue: DispatchRetained<DispatchQueue>) {
    let lifecycle = Arc::new(Lifecycle::new());
    let (parts, label, frames) = match configure(&sink, &lifecycle) {
        Ok(configured) => configured,
        Err(message) => {
            sink(CameraEvent::Failed(message));
            return;
        }
    };
    // SAFETY: the session is fully configured, and this is its serial queue.
    let running = unsafe {
        parts.session.startRunning();
        parts.session.isRunning()
    };
    let outcome = if running {
        lifecycle.started()
    } else {
        Err(lifecycle
            .close()
            .unwrap_or_else(|| "the system did not say why".to_owned()))
    };
    match outcome {
        Ok(()) => sink(CameraEvent::Started(CameraFeed {
            label,
            frames,
            handle: Box::new(CameraHandle {
                parts: Some(parts),
                queue,
                lifecycle,
            }),
        })),
        Err(reason) => {
            parts.stop();
            sink(CameraEvent::Failed(format!(
                "The camera did not start: {reason}"
            )));
        }
    }
}

/// The session with the default camera, BGRA output and end-of-feed observers; the camera's name; the
/// frame slot. Err is the sentence to report.
fn configure(
    sink: &Sink<CameraEvent>,
    lifecycle: &Arc<Lifecycle>,
) -> Result<(CameraParts, String, FrameSlot), String> {
    // SAFETY: reading an immutable framework constant.
    let video = unsafe { AVMediaTypeVideo }.ok_or_else(|| NOT_AVAILABLE.to_owned())?;
    // SAFETY: `video` is a valid media type.
    let device = unsafe { AVCaptureDevice::defaultDeviceWithMediaType(video) }
        .ok_or_else(|| "No camera was found.".to_owned())?;
    // SAFETY: plain property read of a device the system returned.
    let label = unsafe { device.localizedName() }.to_string();
    // SAFETY: `device` is a video device the system returned.
    let input = unsafe { AVCaptureDeviceInput::deviceInputWithDevice_error(&device) }
        .map_err(|error| format!("The camera did not start: {}", error.localizedDescription()))?;

    let frames: FrameSlot = Arc::new(Mutex::new(None));
    let delegate = CameraFrames::new(frames.clone());
    let frames_queue = DispatchQueue::new("app.jarvis.camera-frames", None);
    let settings = bgra_settings();
    // SAFETY: a new session and output, configured before the session runs; the output retains its
    // callback queue, and CameraParts keeps the delegate alive.
    let (session, output) = unsafe {
        let session = AVCaptureSession::new();
        let preset = AVCaptureSessionPreset1280x720;
        if session.canSetSessionPreset(preset) {
            session.setSessionPreset(preset);
        }
        if !session.canAddInput(&input) {
            return Err(
                "The camera did not start: this Mac does not let the app use it right now.".into(),
            );
        }
        session.addInput(&input);
        let output = AVCaptureVideoDataOutput::new();
        output.setVideoSettings(Some(&*settings));
        output.setAlwaysDiscardsLateVideoFrames(true);
        output.setSampleBufferDelegate_queue(
            Some(ProtocolObject::from_ref(&*delegate)),
            Some(&*frames_queue),
        );
        if !session.canAddOutput(&output) {
            return Err(
                "The camera did not start: its pictures cannot be read in the needed format."
                    .into(),
            );
        }
        session.addOutput(&output);
        (session, output)
    };

    let session_object: &AnyObject = &session;
    let device_object: &AnyObject = &device;
    let observers = vec![
        // SAFETY: reading immutable framework constants.
        observe(
            unsafe { AVCaptureSessionRuntimeErrorNotification },
            session_object,
            sink,
            lifecycle,
            runtime_error,
        ),
        observe(
            unsafe { AVCaptureDeviceWasDisconnectedNotification },
            device_object,
            sink,
            lifecycle,
            |_| "it was disconnected".to_owned(),
        ),
    ];
    Ok((
        CameraParts {
            session,
            output,
            _delegate: delegate,
            observers,
        },
        label,
        frames,
    ))
}

/// Video settings asking for 32-bit BGRA pixel buffers.
fn bgra_settings() -> Retained<NSDictionary<NSString, AnyObject>> {
    // SAFETY: reading an immutable framework constant; CFString is toll-free bridged with NSString.
    let key: &NSString = AsRef::<NSString>::as_ref(unsafe { kCVPixelBufferPixelFormatTypeKey });
    let format = NSNumber::new_u32(kCVPixelFormatType_32BGRA);
    let value: &AnyObject = &format;
    NSDictionary::from_slices(&[key], &[value])
}

/// Report Ended (or keep the reason for Failed while starting) when `name` is posted for `object`.
fn observe(
    name: &NSNotificationName,
    object: &AnyObject,
    sink: &Sink<CameraEvent>,
    lifecycle: &Arc<Lifecycle>,
    reason: fn(&NSNotification) -> String,
) -> Retained<ProtocolObject<dyn NSObjectProtocol>> {
    let (sink, lifecycle) = (sink.clone(), lifecycle.clone());
    let block = RcBlock::new(move |notification: NonNull<NSNotification>| {
        // SAFETY: the notification is valid for the duration of the call.
        let reason = reason(unsafe { notification.as_ref() });
        if lifecycle.stopped(&reason) {
            sink(CameraEvent::Ended(format!("The camera stopped: {reason}")));
        }
    });
    // SAFETY: the block only uses thread-safe values, as notifications may be posted on any thread; the
    // object is the session or device the observer is removed for in `CameraParts::stop`.
    unsafe {
        NSNotificationCenter::defaultCenter().addObserverForName_object_queue_usingBlock(
            Some(name),
            Some(object),
            None,
            &block,
        )
    }
}

/// The error text of a session runtime-error notification.
fn runtime_error(notification: &NSNotification) -> String {
    // SAFETY: reading an immutable framework constant.
    let key: &NSString = unsafe { AVCaptureSessionErrorKey };
    notification
        .userInfo()
        .and_then(|info| info.objectForKey(key))
        .and_then(|error| error.downcast::<NSError>().ok())
        .map_or_else(
            || "the system reported an error without details".to_owned(),
            |error| error.localizedDescription().to_string(),
        )
}

struct FramesIvars {
    frames: FrameSlot,
}

define_class!(
    // SAFETY: NSObject has no subclassing requirements, and CameraFrames does not implement Drop.
    #[unsafe(super(NSObject))]
    #[ivars = FramesIvars]
    struct CameraFrames;

    unsafe impl NSObjectProtocol for CameraFrames {}

    unsafe impl AVCaptureVideoDataOutputSampleBufferDelegate for CameraFrames {
        #[unsafe(method(captureOutput:didOutputSampleBuffer:fromConnection:))]
        fn did_output(
            &self,
            _output: &AVCaptureOutput,
            sample: &CMSampleBuffer,
            _connection: &AVCaptureConnection,
        ) {
            if let Some(frame) = frame_from_sample_buffer(sample) {
                publish(&self.ivars().frames, frame);
            }
        }
    }
);

impl CameraFrames {
    fn new(frames: FrameSlot) -> Retained<CameraFrames> {
        let this = Self::alloc().set_ivars(FramesIvars { frames });
        // SAFETY: NSObject's init has no requirements, and the ivars are set.
        unsafe { msg_send![super(this), init] }
    }
}

/// Everything a running session needs kept alive.
struct CameraParts {
    session: Retained<AVCaptureSession>,
    output: Retained<AVCaptureVideoDataOutput>,
    /// Kept alive while the output may call it.
    _delegate: Retained<CameraFrames>,
    observers: Vec<Retained<ProtocolObject<dyn NSObjectProtocol>>>,
}

// SAFETY: the parts are created on the session queue and only used again on that same serial queue
// (`stop` runs there), as AVFoundation expects a capture session to be driven from one serial queue.
// Moving them into the handle, which may live on another thread, does not touch them.
unsafe impl Send for CameraParts {}

impl CameraParts {
    /// Stop observing, stop the session and release the delegate. Session queue.
    fn stop(self) {
        let center = NSNotificationCenter::defaultCenter();
        for observer in &self.observers {
            // SAFETY: each observer was added to the default center in `observe`.
            unsafe { center.removeObserver(AsRef::<AnyObject>::as_ref(&**observer)) };
        }
        // SAFETY: this is the session's serial queue; `stopRunning` blocks until the camera is off.
        unsafe {
            self.session.stopRunning();
            self.output.setSampleBufferDelegate_queue(None, None);
        }
    }
}

/// Dropping it stops the camera; nothing is reported after that.
struct CameraHandle {
    parts: Option<CameraParts>,
    queue: DispatchRetained<DispatchQueue>,
    lifecycle: Arc<Lifecycle>,
}

impl Drop for CameraHandle {
    fn drop(&mut self) {
        self.lifecycle.close();
        if let Some(parts) = self.parts.take() {
            self.queue.exec_async(move || parts.stop());
        }
    }
}
