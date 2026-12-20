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
pub use macos::{audio, camera, capture, keys, overlay};

#[cfg(target_os = "windows")]
mod windows;
#[cfg(target_os = "windows")]
pub use windows::{audio, camera, capture, keys, overlay};

#[cfg(target_os = "linux")]
mod linux;
#[cfg(target_os = "linux")]
pub use linux::{audio, camera, capture, keys, overlay};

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

/// How the voice unit is set up. Both are set before the unit is prepared: Apple does not promise that
/// a change on a running unit takes effect.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct VoiceOptions {
    /// Automatic gain control. Off by default: it raises what is left of the echo along with a quiet
    /// voice, and its level wanders, which makes the echo harder for the brain to tell from the user.
    pub agc: bool,
    /// Turn echo cancellation and noise suppression off. Only the echo probe does, to measure the raw
    /// echo.
    pub bypass: bool,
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

}
