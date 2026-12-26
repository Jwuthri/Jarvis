//! Binary media frames (protocol/jarvis.v1.json, "x-binary"): a 16-byte big-endian header
//! `>BBHIQ` (kind u8, flags u8, stream u16, seq u32, t_us u64), then the payload.

use std::fmt;

pub const HEADER_SIZE: usize = 16;
pub const FLAG_FIRST: u8 = 1;
pub const FLAG_LAST: u8 = 2;
const KNOWN_FLAGS: u8 = FLAG_FIRST | FLAG_LAST;

/// Frame kinds. The direction is fixed per kind.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
#[repr(u8)]
pub enum Kind {
    /// Client to brain: PCM16 LE mono at welcome.audio.in_rate, stream 0.
    Mic = 1,
    /// Client to brain: piece of a screen JPEG, stream = frame id.
    Screen = 2,
    /// Client to brain: piece of a camera JPEG, stream = frame id.
    Camera = 3,
    /// Brain to client: PCM16 LE mono at welcome.audio.out_rate, stream = response number mod 2**16.
    Voice = 4,
    /// Client to brain: piece of a snapshot image, stream = snapshot id.
    Snapshot = 5,
    /// Client to brain: PCM16 LE mono played by the speakers at welcome.audio.out_rate, stream 0.
    Played = 6,
}

impl Kind {
    pub const ALL: [Kind; 6] = [
        Kind::Mic,
        Kind::Screen,
        Kind::Camera,
        Kind::Voice,
        Kind::Snapshot,
        Kind::Played,
    ];

    pub fn from_u8(value: u8) -> Option<Kind> {
        Kind::ALL.into_iter().find(|kind| *kind as u8 == value)
    }

    fn index(self) -> usize {
        self as usize - 1
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum FrameError {
    Short(usize),
    UnknownKind(u8),
    ReservedFlags(u8),
}

impl fmt::Display for FrameError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            FrameError::Short(len) => write!(
                f,
                "frame of {len} bytes is shorter than the {HEADER_SIZE}-byte header"
            ),
            FrameError::UnknownKind(kind) => write!(f, "unknown frame kind {kind}"),
            FrameError::ReservedFlags(flags) => {
                write!(f, "flags={flags:#04x} sets bits other than FIRST and LAST")
            }
        }
    }
}

impl std::error::Error for FrameError {}

/// The header fields of one frame.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Header {
    pub kind: Kind,
    pub flags: u8,
    pub stream: u16,
    pub seq: u32,
    pub t_us: u64,
}

/// One decoded frame; the payload borrows the input.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FrameRef<'a> {
    pub header: Header,
    pub payload: &'a [u8],
}

/// Build one frame. Senders keep the reserved flag bits 0, so a flag outside FIRST | LAST is an error.
pub fn encode(header: Header, payload: &[u8]) -> Result<Vec<u8>, FrameError> {
    if header.flags & !KNOWN_FLAGS != 0 {
        return Err(FrameError::ReservedFlags(header.flags));
    }
    let mut out = Vec::with_capacity(HEADER_SIZE + payload.len());
    out.push(header.kind as u8);
    out.push(header.flags);
    out.extend_from_slice(&header.stream.to_be_bytes());
    out.extend_from_slice(&header.seq.to_be_bytes());
    out.extend_from_slice(&header.t_us.to_be_bytes());
    out.extend_from_slice(payload);
    Ok(out)
}

/// Parse one frame. Reserved flag bits are kept as received, so a later minor version can add flags.
pub fn decode(data: &[u8]) -> Result<FrameRef<'_>, FrameError> {
    if data.len() < HEADER_SIZE {
        return Err(FrameError::Short(data.len()));
    }
    let kind = Kind::from_u8(data[0]).ok_or(FrameError::UnknownKind(data[0]))?;
    let header = Header {
        kind,
        flags: data[1],
        stream: u16::from_be_bytes([data[2], data[3]]),
        seq: u32::from_be_bytes([data[4], data[5], data[6], data[7]]),
        t_us: u64::from_be_bytes([
            data[8], data[9], data[10], data[11], data[12], data[13], data[14], data[15],
        ]),
    };
    Ok(FrameRef {
        header,
        payload: &data[HEADER_SIZE..],
    })
}

/// Per-kind sequence numbers for one sender: 0, 1, 2, ... wrapping from 2**32 - 1 back to 0.
#[derive(Clone, Debug, Default)]
pub struct SeqCounter {
    next: [u32; Kind::ALL.len()],
}

impl SeqCounter {
    pub fn next(&mut self, kind: Kind) -> u32 {
        let slot = &mut self.next[kind.index()];
        let seq = *slot;
        *slot = seq.wrapping_add(1);
        seq
    }
}

/// True if u16 response number `a` is newer than `b` under modular (serial number) order. Equal is not newer.
pub fn response_newer(a: u16, b: u16) -> bool {
    let d = a.wrapping_sub(b);
    d > 0 && d < 0x8000
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn seq_counts_per_kind_and_wraps() {
        let mut seq = SeqCounter::default();
        assert_eq!(seq.next(Kind::Mic), 0);
        assert_eq!(seq.next(Kind::Mic), 1);
        assert_eq!(seq.next(Kind::Screen), 0);
        assert_eq!(seq.next(Kind::Played), 0);
        assert_eq!(seq.next(Kind::Played), 1);
        seq.next[Kind::Mic.index()] = u32::MAX;
        assert_eq!(seq.next(Kind::Mic), u32::MAX);
        assert_eq!(seq.next(Kind::Mic), 0);
        assert_eq!(seq.next(Kind::Screen), 1);
    }
}
