//! One shared window, never the whole screen, with ScreenCaptureKit (macOS 14 or later).
//!
//! The user chooses the window in the system content-sharing picker (`SCContentSharingPicker`), which
//! is limited to single windows and never offers this app: its bundle identifier and its current
//! windows are excluded. The chosen window is captured by one `SCStream` at no more than 5 frames per
//! second, long edge at most 4096 pixels, in 32-bit BGRA. The newest complete frame stays in memory in
//! the share's frame slot; pixels are never copied, written to disk or logged.
//!
//! Screen Recording permission: the ScreenCaptureKit headers say nothing about it for the picker (the
//! class comment only says client applications use `SCContentSharingPicker` to opt in to Control
//! Center's content picker). Whether macOS 14 and macOS 15 ask for the Screen Recording permission
//! when a window is chosen in the picker is to verify.
//!
//! Threads: `pick_window` may be called from any thread; picker calls run on the main queue, frames
//! arrive on a serial queue of their own, and the share's handle may be dropped on any thread.

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use block2::RcBlock;
use dispatch2::{DispatchQueue, DispatchRetained};
use jarvis_core::vision::scaled_size;
use objc2::rc::Retained;
use objc2::runtime::{NSObject, NSObjectProtocol, ProtocolObject};
use objc2::{AnyThread, DefinedClass, MainThreadMarker, available, define_class, msg_send, sel};
use objc2_app_kit::{NSWindow, NSWindowNumberListOptions};
use objc2_core_foundation::CFArray;
use objc2_core_media::{CMSampleBuffer, CMTime};
use objc2_core_video::kCVPixelFormatType_32BGRA;
use objc2_foundation::{NSArray, NSBundle, NSDictionary, NSError, NSNumber, NSString};
use objc2_screen_capture_kit::{
    SCCaptureResolutionType, SCContentFilter, SCContentSharingPicker,
    SCContentSharingPickerConfiguration, SCContentSharingPickerMode,
    SCContentSharingPickerObserver, SCFrameStatus, SCShareableContentStyle, SCStream,
    SCStreamConfiguration, SCStreamDelegate, SCStreamFrameInfoStatus, SCStreamOutput,
    SCStreamOutputType,
};

use super::super::{FrameSlot, PlatformError, Share, ShareEvent, Sink};
use super::pixels::{Lifecycle, frame_from_sample_buffer, lock, publish};

/// Long edge of captured frames. The app downscales again before sending; this bounds memory for very
/// large windows.
const MAX_LONG_EDGE: u32 = 4096;
/// At most 5 frames per second: the app samples the window 4 times per second.
const FRAMES_PER_SECOND: i32 = 5;
const QUEUE_DEPTH: isize = 5;
/// The label when the system does not name the shared window (before macOS 15.2).
const UNNAMED: &str = "window";

/// True from `pick_window` until the picker reports its result.
static PICKER_OPEN: AtomicBool = AtomicBool::new(false);
/// The observer of the open picker, kept alive until the picker reports its result. Main thread.
static OBSERVER: Mutex<Option<Retained<PickerObserver>>> = Mutex::new(None);
/// How many picks and shares use the picker. Changed on the main thread only.
static PICKER_USERS: AtomicUsize = AtomicUsize::new(0);

/// Show the system window picker. Returns at once; later exactly one of Started, Cancelled or Failed
/// reaches `sink`, and after Started, Ended at most once.
pub fn pick_window(sink: Sink<ShareEvent>) -> Result<(), PlatformError> {
    if !available!(macos = 14.0) {
        return Err(PlatformError(
            "Sharing a window needs macOS 14 or later.".into(),
        ));
    }
    if PICKER_OPEN.swap(true, Ordering::AcqRel) {
        return Err(PlatformError("The window picker is already open.".into()));
    }
    DispatchQueue::main().exec_async(move || present(sink));
    Ok(())
}

/// Configure and show the picker. Main queue.
fn present(sink: Sink<ShareEvent>) {
    // SAFETY: this runs on the main queue, which runs on the main thread.
    let mtm = unsafe { MainThreadMarker::new_unchecked() };
    // SAFETY: the picker classes exist from macOS 14 (checked in `pick_window`); these calls run on the
    // main thread and only set plain values.
    let (picker, config) = unsafe {
        let picker = SCContentSharingPicker::sharedPicker();
        let config: Retained<SCContentSharingPickerConfiguration> =
            SCContentSharingPickerConfiguration::new();
        config.setAllowedPickerModes(SCContentSharingPickerMode::SingleWindow);
        config.setAllowsChangingSelectedContent(false);
        (picker, config)
    };
    if let Some(own_bundle) = NSBundle::mainBundle().bundleIdentifier() {
        // SAFETY: as above.
        unsafe { config.setExcludedBundleIDs(&NSArray::from_retained_slice(&[own_bundle])) };
    }
    if let Some(own_windows) =
        NSWindow::windowNumbersWithOptions(NSWindowNumberListOptions::AllSpaces, mtm)
    {
        // SAFETY: as above; window numbers are the CGWindowIDs the picker expects.
        unsafe { config.setExcludedWindowIDs(&own_windows) };
    }
    let active = PickerActive::acquire(&picker);
    let observer = PickerObserver::new(sink, active);
    // SAFETY: main thread; the configuration is copied by the picker, and the observer stays alive in
    // OBSERVER until it is removed in `finish_pick`.
    unsafe {
        picker.setDefaultConfiguration(&config);
        picker.addObserver(ProtocolObject::from_ref(&*observer));
    }
    *lock(&OBSERVER) = Some(observer);
    // SAFETY: main thread, picker active and observed.
    unsafe { picker.present() };
}

/// Remove the picker's observer once it has reported. Callable from any thread.
fn finish_pick() {
    DispatchQueue::main().exec_async(|| {
        let observer = lock(&OBSERVER).take();
        if let Some(observer) = observer {
            // SAFETY: main thread; the observer was added in `present`.
            unsafe {
                SCContentSharingPicker::sharedPicker()
                    .removeObserver(ProtocolObject::from_ref(&*observer))
            };
        }
        PICKER_OPEN.store(false, Ordering::Release);
    });
}

/// Keeps the picker active while a pick is open or a share runs; the last one to go makes it inactive.
struct PickerActive;

impl PickerActive {
    /// Main thread.
    fn acquire(picker: &SCContentSharingPicker) -> PickerActive {
        PICKER_USERS.fetch_add(1, Ordering::Relaxed);
        // SAFETY: main thread; marking the picker active is required for it to appear.
        unsafe { picker.setActive(true) };
        PickerActive
    }
}

impl Drop for PickerActive {
    fn drop(&mut self) {
        DispatchQueue::main().exec_async(|| {
            if PICKER_USERS.fetch_sub(1, Ordering::Relaxed) == 1 {
                // SAFETY: main thread; no pick or share uses the picker any more.
                unsafe { SCContentSharingPicker::sharedPicker().setActive(false) };
            }
        });
    }
}

/// What the open picker reports to, taken by the first result so that exactly one is reported.
struct Pending {
    sink: Sink<ShareEvent>,
    active: PickerActive,
}

struct PickerIvars {
    pending: Mutex<Option<Pending>>,
}

define_class!(
    // SAFETY: NSObject has no subclassing requirements, and PickerObserver does not implement Drop.
    #[unsafe(super(NSObject))]
    #[ivars = PickerIvars]
    struct PickerObserver;

    unsafe impl NSObjectProtocol for PickerObserver {}

    unsafe impl SCContentSharingPickerObserver for PickerObserver {
        #[unsafe(method(contentSharingPicker:didCancelForStream:))]
        fn did_cancel(&self, _picker: &SCContentSharingPicker, _stream: Option<&SCStream>) {
            if let Some(pending) = self.take_pending() {
                finish_pick();
                (pending.sink)(ShareEvent::Cancelled);
            }
        }

        #[unsafe(method(contentSharingPicker:didUpdateWithFilter:forStream:))]
        fn did_choose(
            &self,
            _picker: &SCContentSharingPicker,
            filter: &SCContentFilter,
            _stream: Option<&SCStream>,
        ) {
            if let Some(pending) = self.take_pending() {
                finish_pick();
                start_stream(filter, pending.sink, pending.active);
            }
        }

        #[unsafe(method(contentSharingPickerStartDidFailWithError:))]
        fn did_fail(&self, error: &NSError) {
            if let Some(pending) = self.take_pending() {
                finish_pick();
                (pending.sink)(ShareEvent::Failed(format!(
                    "The window picker did not open: {}",
                    error.localizedDescription()
                )));
            }
        }
    }
);

impl PickerObserver {
    fn new(sink: Sink<ShareEvent>, active: PickerActive) -> Retained<PickerObserver> {
        let this = Self::alloc().set_ivars(PickerIvars {
            pending: Mutex::new(Some(Pending { sink, active })),
        });
        // SAFETY: NSObject's init has no requirements, and the ivars are set.
        unsafe { msg_send![super(this), init] }
    }

    fn take_pending(&self) -> Option<Pending> {
        lock(&self.ivars().pending).take()
    }
}

/// Start capturing the chosen window. Any thread.
fn start_stream(filter: &SCContentFilter, sink: Sink<ShareEvent>, active: PickerActive) {
    // The picker runs in single-window mode; the filter's style confirms that a window was chosen.
    // SAFETY: `style`, `contentRect` and `pointPixelScale` exist from macOS 14, like the picker.
    let (style, rect, scale) = unsafe {
        (
            filter.style(),
            filter.contentRect(),
            filter.pointPixelScale(),
        )
    };
    if style != SCShareableContentStyle::Window {
        sink(ShareEvent::Failed(
            "Only a window can be shared. Nothing was shared.".into(),
        ));
        return;
    }
    let Some((width, height)) = pixel_size(rect.size.width, rect.size.height, f64::from(scale))
    else {
        sink(ShareEvent::Failed(
            "Window sharing did not start: the window has no visible size.".into(),
        ));
        return;
    };
    let (out_width, out_height) = scaled_size(width, height, MAX_LONG_EDGE);
    let label = window_label(filter);

    // SAFETY: a new configuration, filled with plain values before any stream uses it.
    let config = unsafe {
        let config = SCStreamConfiguration::new();
        config.setWidth(out_width as usize);
        config.setHeight(out_height as usize);
        config.setPixelFormat(kCVPixelFormatType_32BGRA);
        config.setMinimumFrameInterval(CMTime::new(1, FRAMES_PER_SECOND));
        config.setQueueDepth(QUEUE_DEPTH);
        config.setShowsCursor(false);
        // macOS 14 options for one window: no shadow margin, no darkened translucent areas, and the
        // window's full pixel resolution, which look_closely needs.
        config.setIgnoreShadowsSingleWindow(true);
        config.setShouldBeOpaque(true);
        config.setCaptureResolution(SCCaptureResolutionType::Best);
        config
    };
    let frames: FrameSlot = Arc::new(Mutex::new(None));
    let lifecycle = Arc::new(Lifecycle::new());
    let output = StreamOutput::new(frames.clone());
    let delegate = StreamDelegate::new(sink.clone(), lifecycle.clone());
    let queue = DispatchQueue::new("app.jarvis.window-frames", None);
    // SAFETY: the filter comes from the picker and the configuration is complete; the stream keeps a
    // weak delegate, which StreamParts keeps alive.
    let stream = unsafe {
        SCStream::initWithFilter_configuration_delegate(
            SCStream::alloc(),
            filter,
            &config,
            Some(ProtocolObject::from_ref(&*delegate)),
        )
    };
    // SAFETY: a serial queue of our own; the output is kept alive by StreamParts until it is removed.
    let added = unsafe {
        stream.addStreamOutput_type_sampleHandlerQueue_error(
            ProtocolObject::from_ref(&*output),
            SCStreamOutputType::Screen,
            Some(&*queue),
        )
    };
    if let Err(error) = added {
        sink(ShareEvent::Failed(format!(
            "Window sharing did not start: {}",
            error.localizedDescription()
        )));
        return;
    }

    let parts = StreamParts {
        stream: stream.clone(),
        output,
        _delegate: delegate,
        _queue: queue,
        _active: active,
    };
    // The completion block owns the parts until the start finishes: then they go into the share's
    // handle, or are released when the start failed.
    let pending = Mutex::new(Some(parts));
    let started = RcBlock::new(move |error: *mut NSError| {
        let Some(parts) = lock(&pending).take() else {
            return;
        };
        // SAFETY: the error is null or a valid NSError for the duration of the call.
        if let Some(error) = unsafe { error.as_ref() } {
            lifecycle.close();
            sink(ShareEvent::Failed(format!(
                "Window sharing did not start: {}",
                error.localizedDescription()
            )));
            return;
        }
        match lifecycle.started() {
            Ok(()) => sink(ShareEvent::Started(Share {
                label: label.clone(),
                width,
                height,
                frames: frames.clone(),
                handle: Box::new(ShareHandle {
                    parts: Some(parts),
                    lifecycle: lifecycle.clone(),
                }),
            })),
            Err(reason) => {
                parts.stop();
                sink(ShareEvent::Failed(format!(
                    "Window sharing did not start: {reason}"
                )));
            }
        }
    });
    // SAFETY: the stream is configured and has its output; the block is retained by the stream until
    // it is called.
    unsafe { stream.startCaptureWithCompletionHandler(Some(&*started)) };
}

/// The window's size in pixels from its size in points; None when it is empty or absurdly large.
fn pixel_size(width_points: f64, height_points: f64, scale: f64) -> Option<(u32, u32)> {
    let to_pixels = |points: f64| {
        let pixels = (points * scale).round();
        (pixels >= 1.0 && pixels <= f64::from(u32::MAX)).then_some(pixels as u32)
    };
    Some((to_pixels(width_points)?, to_pixels(height_points)?))
}

/// The window's title, else its application's name. The filter names its window from macOS 15.2
/// (`includedWindows`); before that the label is UNNAMED.
fn window_label(filter: &SCContentFilter) -> String {
    if !filter.respondsToSelector(sel!(includedWindows)) {
        return UNNAMED.into();
    }
    // SAFETY: the selector exists, checked just above.
    let windows = unsafe { filter.includedWindows() };
    let Some(window) = windows.firstObject() else {
        return UNNAMED.into();
    };
    // SAFETY: plain property reads of a window and an application the system returned.
    let (title, app_name) = unsafe {
        (
            window.title(),
            window.owningApplication().map(|app| app.applicationName()),
        )
    };
    [title, app_name]
        .into_iter()
        .flatten()
        .map(|name| name.to_string())
        .find(|name| !name.trim().is_empty())
        .unwrap_or_else(|| UNNAMED.into())
}

/// The status ScreenCaptureKit attaches to a frame; None when it is missing.
fn frame_status(sample: &CMSampleBuffer) -> Option<SCFrameStatus> {
    // SAFETY: `sample` is a valid sample buffer for the duration of the call.
    let attachments = unsafe { sample.sample_attachments_array(false) }?;
    // SAFETY: CFArray is toll-free bridged with NSArray, and the reference does not outlive `attachments`.
    let attachments: &NSArray = unsafe { &*(&*attachments as *const CFArray).cast::<NSArray>() };
    let info = attachments.firstObject()?.downcast::<NSDictionary>().ok()?;
    // SAFETY: reading an immutable framework constant.
    let key: &NSString = unsafe { SCStreamFrameInfoStatus };
    let status = info.objectForKey(key)?.downcast::<NSNumber>().ok()?;
    Some(SCFrameStatus(status.integerValue()))
}

struct OutputIvars {
    frames: FrameSlot,
}

define_class!(
    // SAFETY: NSObject has no subclassing requirements, and StreamOutput does not implement Drop.
    #[unsafe(super(NSObject))]
    #[ivars = OutputIvars]
    struct StreamOutput;

    unsafe impl NSObjectProtocol for StreamOutput {}

    unsafe impl SCStreamOutput for StreamOutput {
        #[unsafe(method(stream:didOutputSampleBuffer:ofType:))]
        fn did_output(
            &self,
            _stream: &SCStream,
            sample: &CMSampleBuffer,
            kind: SCStreamOutputType,
        ) {
            // Idle and blank frames carry no new image.
            if kind != SCStreamOutputType::Screen
                || frame_status(sample) != Some(SCFrameStatus::Complete)
            {
                return;
            }
            if let Some(frame) = frame_from_sample_buffer(sample) {
                publish(&self.ivars().frames, frame);
            }
        }
    }
);

impl StreamOutput {
    fn new(frames: FrameSlot) -> Retained<StreamOutput> {
        let this = Self::alloc().set_ivars(OutputIvars { frames });
        // SAFETY: NSObject's init has no requirements, and the ivars are set.
        unsafe { msg_send![super(this), init] }
    }
}

struct DelegateIvars {
    sink: Sink<ShareEvent>,
    lifecycle: Arc<Lifecycle>,
}

define_class!(
    // SAFETY: NSObject has no subclassing requirements, and StreamDelegate does not implement Drop.
    #[unsafe(super(NSObject))]
    #[ivars = DelegateIvars]
    struct StreamDelegate;

    unsafe impl NSObjectProtocol for StreamDelegate {}

    unsafe impl SCStreamDelegate for StreamDelegate {
        #[unsafe(method(stream:didStopWithError:))]
        fn did_stop(&self, _stream: &SCStream, error: &NSError) {
            self.stopped(&error.localizedDescription().to_string());
        }

        #[unsafe(method(streamDidBecomeInactive:))]
        fn did_become_inactive(&self, _stream: &SCStream) {
            self.stopped("the shared window was closed");
        }
    }
);

impl StreamDelegate {
    fn new(sink: Sink<ShareEvent>, lifecycle: Arc<Lifecycle>) -> Retained<StreamDelegate> {
        let this = Self::alloc().set_ivars(DelegateIvars { sink, lifecycle });
        // SAFETY: NSObject's init has no requirements, and the ivars are set.
        unsafe { msg_send![super(this), init] }
    }

    fn stopped(&self, reason: &str) {
        let ivars = self.ivars();
        if ivars.lifecycle.stopped(reason) {
            (ivars.sink)(ShareEvent::Ended(format!(
                "Window sharing stopped: {reason}"
            )));
        }
    }
}

/// Everything a running stream needs kept alive.
struct StreamParts {
    stream: Retained<SCStream>,
    output: Retained<StreamOutput>,
    /// The stream holds its delegate weakly.
    _delegate: Retained<StreamDelegate>,
    _queue: DispatchRetained<DispatchQueue>,
    _active: PickerActive,
}

// SAFETY: ScreenCaptureKit drives SCStream from queues of its own choosing (its callbacks and
// completion handlers arrive on arbitrary queues), so stopping it from any thread is supported; the
// other fields are thread-safe. The parts are only moved to the thread that drops the handle, where
// `stop` runs once.
unsafe impl Send for StreamParts {}

impl StreamParts {
    /// Remove the output and stop the stream; the parts are released when the stop has finished.
    fn stop(self) {
        // SAFETY: the output was added to this stream in `start_stream`.
        let removed = unsafe {
            self.stream.removeStreamOutput_type_error(
                ProtocolObject::from_ref(&*self.output),
                SCStreamOutputType::Screen,
            )
        };
        // A failed removal leaves nothing to undo: the stream stops below either way.
        drop(removed);
        let stream = self.stream.clone();
        let keep = Mutex::new(Some(self));
        // The stop's outcome is not reported: the share is over either way.
        let stopped = RcBlock::new(move |_error: *mut NSError| drop(lock(&keep).take()));
        // SAFETY: the block is retained by the stream until it is called.
        unsafe { stream.stopCaptureWithCompletionHandler(Some(&*stopped)) };
    }
}

/// Dropping it stops the capture; nothing is reported after that.
struct ShareHandle {
    parts: Option<StreamParts>,
    lifecycle: Arc<Lifecycle>,
}

impl Drop for ShareHandle {
    fn drop(&mut self) {
        self.lifecycle.close();
        if let Some(parts) = self.parts.take() {
            parts.stop();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::pixel_size;

    #[test]
    fn pixel_size_scales_points_and_refuses_empty_windows() {
        assert_eq!(pixel_size(800.0, 600.0, 2.0), Some((1600, 1200)));
        assert_eq!(pixel_size(100.4, 50.6, 1.0), Some((100, 51)));
        assert_eq!(pixel_size(0.0, 600.0, 2.0), None);
        assert_eq!(pixel_size(800.0, 0.2, 1.0), None);
    }
}
