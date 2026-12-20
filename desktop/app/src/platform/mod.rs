//! Operating-system parts behind one interface: voice input and output with echo cancellation, one
//! shared window, the camera, and the store for API keys. One module per operating system. A part an
//! operating system does not have yet fails with one clear message; nothing falls back silently.

use std::sync::atomic::{AtomicU32, AtomicU64};
use std::sync::{Arc, Mutex};

use jarvis_core::player::ResponsePlayer;
use jarvis_core::vision::PixelFrame;

#[cfg(target_os = "macos")]
mod macos;
#[cfg(target_os = "macos")]
pub use macos::{audio, camera, capture, keys};

#[cfg(target_os = "windows")]
mod windows;
#[cfg(target_os = "windows")]
pub use windows::{audio, camera, capture, keys};

#[cfg(target_os = "linux")]
mod linux;
#[cfg(target_os = "linux")]
pub use linux::{audio, camera, capture, keys};

/// Why an operating-system part failed or is missing, written for the user.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PlatformError(pub String);

impl std::fmt::Display for PlatformError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for PlatformError {}

/// Sample rate of the voice device on every operating system, for the microphone and the speaker.
/// The app resamples to and from the brain's rates (welcome.audio).
pub const DEVICE_RATE: u32 = 48_000;

/// What the real-time audio callbacks share with the rest of the app.
pub struct AudioPorts {
    /// Microphone samples after echo cancellation, mono, at DEVICE_RATE. The capture callback pushes;
    /// when the ring is full it drops the samples and adds their count to `mic_dropped`.
    pub mic: rtrb::Producer<f32>,
    pub mic_dropped: Arc<AtomicU64>,
    /// The voice to play, at DEVICE_RATE. The render callback calls `try_lock` and then `render`; when
    /// the lock is busy it plays silence and adds 1 to `render_missed`.
    pub player: Arc<Mutex<ResponsePlayer>>,
    pub render_missed: Arc<AtomicU64>,
    /// Time from the render callback to the speaker in microseconds, kept current by the render callback.
    pub output_latency_us: Arc<AtomicU32>,
}

/// The newest frame of a source: the capture callback replaces it, the app reads it.
pub type FrameSlot = Arc<Mutex<Option<Arc<dyn PixelFrame>>>>;

/// Where an operating-system part reports events. Called from any thread; must not block.
pub type Sink<T> = Arc<dyn Fn(T) + Send + Sync>;

/// A window the user picked and that is being captured.
pub struct Share {
    /// The window's title or its application's name, for the "sharing" chip.
    pub label: String,
    /// The window's size in pixels, for media.state.
    pub width: u32,
    pub height: u32,
    pub frames: FrameSlot,
    /// Dropping it stops the capture and releases everything it holds.
    pub handle: Box<dyn Send>,
}

pub enum ShareEvent {
    Started(Share),
    /// The user closed the picker without choosing.
    Cancelled,
    /// Sharing could not start; the text says why.
    Failed(String),
    /// Sharing stopped by itself (the window closed, the system stopped the capture).
    Ended(String),
}

/// The camera, capturing.
pub struct CameraFeed {
    pub label: String,
    pub frames: FrameSlot,
    /// Dropping it stops the camera and releases everything it holds.
    pub handle: Box<dyn Send>,
}

pub enum CameraEvent {
    Started(CameraFeed),
    Failed(String),
    Ended(String),
}
