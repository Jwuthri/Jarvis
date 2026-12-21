//! Linux: not built yet. Every part fails with one message that says so; nothing falls back to a
//! weaker version (voice without echo cancellation would make Jarvis hear itself).

pub mod audio {
    use crate::platform::{AudioPorts, InputDevice, PlatformError, VoiceOptions};

    pub fn input_devices() -> Result<Vec<InputDevice>, PlatformError> {
        Ok(Vec::new())
    }

    /// No voice device exists on Linux yet, so no value of this type can be made.
    pub enum VoiceDevice {}

    impl VoiceDevice {
        pub fn open(
            _ports: AudioPorts,
            _mic_uid: Option<&str>,
            _options: VoiceOptions,
        ) -> Result<VoiceDevice, PlatformError> {
            Err(PlatformError(
                "Voice is not built for Linux yet: it needs the system's echo cancellation (PipeWire echo-cancel or a WebRTC audio processor).".into(),
            ))
        }

        pub fn warnings(&self) -> &[String] {
            match *self {}
        }
    }
    pub fn echo_probe(_mic: Option<&str>) -> Result<String, PlatformError> {
        Err(PlatformError(
            "The echo probe measures the voice device, which is not built for Linux yet.".into(),
        ))
    }
}

pub mod overlay {
    use crate::platform::PlatformError;
    use jarvis_core::state::CursorDraw;

    /// Jarvis's own cursor is not drawn on Linux yet, so no value of this type can be made.
    pub enum Overlay {}

    impl Overlay {
        pub fn new() -> Result<Overlay, PlatformError> {
            Err(PlatformError(
                "Jarvis's own cursor is not drawn on Linux yet; the job panel lists each step."
                    .into(),
            ))
        }

        pub fn show(&self, _draw: &CursorDraw) {
            match *self {}
        }

        pub fn hide(&self) {
            match *self {}
        }
    }
}

pub mod capture {
    use crate::platform::{PlatformError, ShareEvent, Sink};

    pub fn pick_window(_sink: Sink<ShareEvent>) -> Result<(), PlatformError> {
        Err(PlatformError(
            "Window sharing is not built for Linux yet (it will use the desktop portal).".into(),
        ))
    }
}

pub mod camera {
    use crate::platform::{CameraEvent, PlatformError, Sink};

    pub fn open(_sink: Sink<CameraEvent>) -> Result<(), PlatformError> {
        Err(PlatformError(
            "The camera is not built for Linux yet.".into(),
        ))
    }
}

pub mod keys {
    use jarvis_core::keys::Provider;

    use crate::platform::PlatformError;

    /// Nothing is stored on Linux: keys come from the environment the app is started from.
    pub fn load(_provider: Provider) -> Result<Option<String>, PlatformError> {
        Ok(None)
    }

    pub fn save(provider: Provider, _key: &str) -> Result<(), PlatformError> {
        Err(not_built(provider))
    }

    pub fn remove(provider: Provider) -> Result<(), PlatformError> {
        Err(not_built(provider))
    }

    fn not_built(provider: Provider) -> PlatformError {
        PlatformError(format!(
            "Saving keys in the app is not built for Linux yet. Set {} in the environment you start Jarvis from.",
            provider.variable()
        ))
    }
}
