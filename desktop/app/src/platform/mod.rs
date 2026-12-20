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

/// A microphone the user can pick. `id` is this run's Core Audio object; `uid` survives restarts.
#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
pub struct InputDevice {
    #[serde(skip)]
    pub id: u32,
    pub uid: String,
    pub name: String,
    pub is_default: bool,
}

/// The device saved as the user's choice, if it is still connected. None means the system default.
pub fn choose<'a>(devices: &'a [InputDevice], uid: Option<&str>) -> Option<&'a InputDevice> {
    let uid = uid?;
    devices.iter().find(|device| device.uid == uid)
}

/// Residual-echo guard. Apple's canceller leaves Jarvis's own voice in the microphone at about the
/// level of the voice itself with a USB webcam mic and the laptop speakers (measured with the
/// `echo_probe` test), and the provider's turn detection takes it for the user. While Jarvis plays,
/// the microphone passes only when it is louder than what is played; then it stays open for
/// ECHO_HOLD_FRAMES so a barge-in phrase is not chopped.
/// ponytail: fixed margin; tune ECHO_MARGIN with `echo_probe` if barge-in needs a shout or echo still leaks.
pub const ECHO_MARGIN: f32 = 1.0; // 0 dB: the mic must exceed the far-end envelope
pub const ECHO_HOLD_FRAMES: u32 = DEVICE_RATE / 4;
/// The far-end envelope falls 20 dB per this many frames: the echo arrives ~200 ms late and rings.
const ECHO_TAIL_FRAMES: f32 = DEVICE_RATE as f32;

/// The far-end envelope after a speaker buffer of `frames` samples with level `rms`.
pub fn far_envelope(prev: f32, rms: f32, frames: usize) -> f32 {
    let decayed = prev * 0.1f32.powf(frames as f32 / ECHO_TAIL_FRAMES);
    let env = rms.max(decayed);
    if env < 1e-6 { 0.0 } else { env }
}

#[derive(Default)]
pub struct EchoGuard {
    open_frames: u32,
}

impl EchoGuard {
    /// Whether a microphone buffer of `frames` samples with level `mic_rms` goes to the brain.
    pub fn pass(&mut self, mic_rms: f32, far_env: f32, frames: u32) -> bool {
        if mic_rms > far_env * ECHO_MARGIN {
            self.open_frames = ECHO_HOLD_FRAMES;
        } else {
            self.open_frames = self.open_frames.saturating_sub(frames);
        }
        self.open_frames > 0
    }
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

#[cfg(test)]
mod tests {
    use super::*;

    fn mic(id: u32, uid: &str) -> InputDevice {
        InputDevice {
            id,
            uid: uid.into(),
            name: uid.into(),
            is_default: id == 1,
        }
    }

    #[test]
    fn the_saved_microphone_is_found_by_uid_or_left_to_the_default() {
        let devices = [mic(1, "built-in"), mic(7, "emeet")];
        assert_eq!(choose(&devices, Some("emeet")).map(|d| d.id), Some(7));
        assert_eq!(
            choose(&devices, Some("unplugged")),
            None,
            "missing: system default"
        );
        assert_eq!(
            choose(&devices, None),
            None,
            "nothing saved: system default"
        );
        assert_eq!(choose(&[], Some("emeet")), None);
    }

    #[test]
    fn the_echo_guard_blocks_echo_but_lets_a_louder_voice_through_whole() {
        let mut guard = EchoGuard::default();
        // Jarvis silent: everything passes, even a quiet room.
        assert!(guard.pass(0.001, 0.0, 480));
        let mut guard = EchoGuard::default();
        // Jarvis playing at 0.1: an echo below that is muted.
        assert!(!guard.pass(0.05, 0.1, 480));
        // The user speaks over it, louder: passes, and stays open through a quieter syllable...
        assert!(guard.pass(0.2, 0.1, 480));
        assert!(guard.pass(0.05, 0.1, 480));
        // ...until the hold runs out.
        for _ in 0..(ECHO_HOLD_FRAMES / 480) {
            guard.pass(0.05, 0.1, 480);
        }
        assert!(!guard.pass(0.05, 0.1, 480));
    }

    #[test]
    fn the_far_end_envelope_follows_peaks_and_decays_20_db_per_tail() {
        assert_eq!(far_envelope(0.0, 0.1, 480), 0.1);
        assert_eq!(far_envelope(0.1, 0.3, 480), 0.3, "rises at once");
        let after_tail = far_envelope(0.1, 0.0, DEVICE_RATE as usize);
        assert!((after_tail - 0.01).abs() < 1e-4, "{after_tail}");
        assert_eq!(far_envelope(1e-7, 0.0, 480), 0.0, "settles to silence");
    }
}
