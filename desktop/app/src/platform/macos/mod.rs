//! macOS: the voice-processing audio unit (echo cancellation), ScreenCaptureKit with the system window
//! picker, AVFoundation for the camera, the Keychain for API keys, and
//! non-activating panels for Jarvis's own cursor.

pub mod audio;
pub mod camera;
pub mod capture;
pub mod keys;
pub mod overlay;
mod pixels;
