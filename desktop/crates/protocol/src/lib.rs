//! The Jarvis client-brain protocol v1: JSON messages and binary media frames.
//! `protocol/jarvis.v1.json` at the repository root is the source of truth; the tests check these
//! types against its examples and against the frame fixtures the brain's own tests use.

pub mod frame;
pub mod messages;

pub use frame::{
    FLAG_FIRST, FLAG_LAST, FrameError, FrameRef, HEADER_SIZE, Header, Kind, SeqCounter,
    response_newer,
};
pub use messages::*;

/// WebSocket close codes the brain uses (brain/jarvis/wire.py, CloseCode).
pub mod close {
    pub const PROTOCOL_VERSION: u16 = 4400;
    pub const BAD_TOKEN: u16 = 4401;
    pub const BAD_ORIGIN: u16 = 4403;
    pub const TAKEN_OVER: u16 = 4409;
}
