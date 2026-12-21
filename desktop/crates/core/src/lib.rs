//! The logic of the Jarvis desktop app that needs no microphone, screen or window, so it is tested on
//! every operating system: the brain as a child process, the WebSocket link to it, the voice path and the
//! echo probe's maths, the send scheduler, image pacing and encoding, API key rules, and the app's state model.

pub mod brain;
pub mod dsp;
pub mod echo_probe;
pub mod keys;
pub mod link;
pub mod player;
pub mod screen;
pub mod sender;
pub mod state;
pub mod vision;
pub mod voice;
