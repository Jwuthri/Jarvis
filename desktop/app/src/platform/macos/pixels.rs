//! What the window capture and the camera share: CoreVideo frames read in place (the pixels are never
//! copied, written to disk or logged), the newest-frame slot, and the start-and-stop bookkeeping that
//! reports exactly one of Started or Failed, then Ended at most once.

use std::sync::{Arc, Mutex, MutexGuard, PoisonError, TryLockError};

use jarvis_core::vision::PixelFrame;
use objc2_core_foundation::CFRetained;
use objc2_core_media::CMSampleBuffer;
use objc2_core_video::{
    CVPixelBuffer, CVPixelBufferGetBaseAddress, CVPixelBufferGetBytesPerRow,
    CVPixelBufferGetHeight, CVPixelBufferGetPixelFormatType, CVPixelBufferGetWidth,
    CVPixelBufferIsPlanar, CVPixelBufferLockBaseAddress, CVPixelBufferLockFlags,
    CVPixelBufferUnlockBaseAddress, kCVPixelFormatType_32BGRA, kCVReturnSuccess,
};

use super::super::FrameSlot;

/// One captured image: a retained CoreVideo pixel buffer in 32-bit BGRA.
pub(super) struct CvFrame {
    buffer: CFRetained<CVPixelBuffer>,
    width: u32,
    height: u32,
}

// SAFETY: CVPixelBuffer is a CoreFoundation type whose retain and release are thread-safe. CvFrame never
// writes to it and reads its pixels only between a read-only lock and the matching unlock, which
// CoreVideo allows from several threads at once.
unsafe impl Send for CvFrame {}
// SAFETY: see Send; `&CvFrame` only allows those read-only, locked reads.
unsafe impl Sync for CvFrame {}

impl PixelFrame for CvFrame {
    fn size(&self) -> (u32, u32) {
        (self.width, self.height)
    }

    fn with_bgra(&self, read: &mut dyn FnMut(&[u8], usize)) -> Result<(), String> {
        let buffer: &CVPixelBuffer = &self.buffer;
        if CVPixelBufferIsPlanar(buffer)
            || CVPixelBufferGetPixelFormatType(buffer) != kCVPixelFormatType_32BGRA
        {
            return Err("the image is not in 32-bit BGRA format".into());
        }
        let _lock = ReadLock::new(buffer)?;
        let base = CVPixelBufferGetBaseAddress(buffer);
        let stride = CVPixelBufferGetBytesPerRow(buffer);
        let len = stride.checked_mul(self.height as usize);
        match len {
            Some(len) if !base.is_null() && stride >= self.width as usize * 4 => {
                // SAFETY: for a locked, non-planar buffer CoreVideo maps `height` rows of `bytes per row`
                // bytes from the base address; the lock is held until `_lock` drops, after `read` returns,
                // and the slice does not outlive this call.
                let bytes = unsafe { std::slice::from_raw_parts(base.cast::<u8>(), len) };
                read(bytes, stride);
                Ok(())
            }
            _ => Err("the image memory has an unexpected layout".into()),
        }
    }
}

/// A read-only lock of a pixel buffer's base address, unlocked when dropped (also on an early return).
struct ReadLock<'a>(&'a CVPixelBuffer);

impl<'a> ReadLock<'a> {
    fn new(buffer: &'a CVPixelBuffer) -> Result<ReadLock<'a>, String> {
        // SAFETY: `buffer` is a valid, retained pixel buffer.
        let status =
            unsafe { CVPixelBufferLockBaseAddress(buffer, CVPixelBufferLockFlags::ReadOnly) };
        if status == kCVReturnSuccess {
            Ok(ReadLock(buffer))
        } else {
            Err(format!(
                "the image could not be read (CoreVideo error {status})"
            ))
        }
    }
}

impl Drop for ReadLock<'_> {
    fn drop(&mut self) {
        // SAFETY: the buffer was locked in `new` with the same flags. A failed unlock leaves nothing to
        // undo, so its status is not used.
        let _ = unsafe { CVPixelBufferUnlockBaseAddress(self.0, CVPixelBufferLockFlags::ReadOnly) };
    }
}

/// The image of a sample buffer, retained without copying; None when the sample carries no image.
pub(super) fn frame_from_sample_buffer(sample: &CMSampleBuffer) -> Option<CvFrame> {
    // SAFETY: `sample` is a valid sample buffer for the duration of the call.
    let buffer = unsafe { sample.image_buffer() }?;
    let width = u32::try_from(CVPixelBufferGetWidth(&buffer)).ok()?;
    let height = u32::try_from(CVPixelBufferGetHeight(&buffer)).ok()?;
    Some(CvFrame {
        buffer,
        width,
        height,
    })
}

/// Make `frame` the newest frame of `slot`. Never blocks: when a reader holds the slot, this frame is
/// skipped and the next one, a moment later, takes its place.
pub(super) fn publish(slot: &FrameSlot, frame: CvFrame) {
    let frame: Arc<dyn PixelFrame> = Arc::new(frame);
    match slot.try_lock() {
        Ok(mut newest) => *newest = Some(frame),
        Err(TryLockError::Poisoned(poisoned)) => *poisoned.into_inner() = Some(frame),
        Err(TryLockError::WouldBlock) => {}
    }
}

/// Lock a mutex; a panic elsewhere while it was held does not make its plain data unusable.
pub(super) fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Where a capture is between its start and its end, shared by its callbacks and its handle.
pub(super) struct Lifecycle(Mutex<Phase>);

enum Phase {
    /// Starting; holds the reason when the capture stopped before it finished starting.
    Starting(Option<String>),
    Running,
    /// Failed, ended, or its handle was dropped: nothing more is reported.
    Closed,
}

impl Lifecycle {
    pub(super) fn new() -> Lifecycle {
        Lifecycle(Mutex::new(Phase::Starting(None)))
    }

    /// The capture finished starting. Err carries why it stopped meanwhile; report Failed then.
    pub(super) fn started(&self) -> Result<(), String> {
        let mut guard = lock(&self.0);
        let phase: &mut Phase = &mut guard;
        let outcome = match *phase {
            Phase::Starting(None) => Ok(()),
            Phase::Starting(Some(ref reason)) => Err(reason.clone()),
            Phase::Running | Phase::Closed => Err("it was stopped while starting".to_owned()),
        };
        *phase = if outcome.is_ok() {
            Phase::Running
        } else {
            Phase::Closed
        };
        outcome
    }

    /// The capture stopped by itself. True when the caller must report Ended; before the start
    /// finished, the reason is kept for the Failed report instead.
    pub(super) fn stopped(&self, reason: &str) -> bool {
        let mut guard = lock(&self.0);
        let phase: &mut Phase = &mut guard;
        match *phase {
            Phase::Starting(None) => {
                *phase = Phase::Starting(Some(reason.to_owned()));
                false
            }
            Phase::Running => {
                *phase = Phase::Closed;
                true
            }
            Phase::Starting(Some(_)) | Phase::Closed => false,
        }
    }

    /// Nothing more is reported (the start failed, or the handle was dropped). Returns the reason the
    /// capture stopped before it finished starting, if it did.
    pub(super) fn close(&self) -> Option<String> {
        match std::mem::replace(&mut *lock(&self.0), Phase::Closed) {
            Phase::Starting(reason) => reason,
            Phase::Running | Phase::Closed => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Lifecycle;

    #[test]
    fn ended_is_reported_once_and_only_after_the_start() {
        let lifecycle = Lifecycle::new();
        assert_eq!(lifecycle.started(), Ok(()));
        assert!(lifecycle.stopped("the window was closed"));
        assert!(!lifecycle.stopped("the window was closed"));
    }

    #[test]
    fn a_stop_while_starting_becomes_the_failure_reason() {
        let lifecycle = Lifecycle::new();
        assert!(!lifecycle.stopped("the camera was disconnected"));
        assert_eq!(
            lifecycle.started(),
            Err("the camera was disconnected".to_owned())
        );
        assert!(!lifecycle.stopped("again"));
    }

    #[test]
    fn nothing_is_reported_after_close() {
        let lifecycle = Lifecycle::new();
        assert_eq!(lifecycle.started(), Ok(()));
        assert_eq!(lifecycle.close(), None);
        assert!(!lifecycle.stopped("the stream stopped"));
    }
}
