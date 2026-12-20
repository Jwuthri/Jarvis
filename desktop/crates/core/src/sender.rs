//! Audio-priority send scheduler, a port of web/sender.js. Every 20 ms tick, driven by the mic chunks,
//! sends the mic chunk first, then at most 2 queued image pieces, each only while less than 24 KB wait
//! to be written to the socket. Snapshot pieces go before frame pieces. A newer frame replaces a queued
//! frame of the same kind that has not started sending; a frame already partly sent is finished first,
//! so the brain never sees a frame without its LAST piece unless the caller drops frames on purpose.
//! Audio is never dropped or delayed by images. Seq is assigned at send time, so a replaced frame leaves
//! no gap that would look like loss.

use std::collections::VecDeque;

use jarvis_protocol::frame::{self, FLAG_FIRST, FLAG_LAST, HEADER_SIZE, Header, Kind, SeqCounter};

pub const MAX_PIECES_PER_TICK: usize = 2;
/// Whole binary message, header included.
pub const MAX_PIECE_BYTES: usize = 8192;
pub const MAX_QUEUED_BYTES: usize = 24 * 1024;
const MAX_PIECE_PAYLOAD: usize = MAX_PIECE_BYTES - HEADER_SIZE;

/// Where the sender writes frames: the brain link.
pub trait FrameOut {
    /// Bytes handed over and not yet written to the socket.
    fn queued_bytes(&self) -> usize;
    fn send_frame(&mut self, frame: Vec<u8>);
}

struct Job {
    kind: Kind,
    stream: u16,
    data: Vec<u8>,
    /// Offset of the next piece.
    next: usize,
}

impl Job {
    fn started(&self) -> bool {
        self.next > 0
    }

    fn done(&self) -> bool {
        self.next >= self.data.len()
    }
}

#[derive(Default)]
pub struct Sender {
    seq: SeqCounter,
    snapshots: VecDeque<Job>,
    frames: VecDeque<Job>,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Tick {
    pub audio: bool,
    pub pieces: usize,
}

impl Sender {
    /// Image pieces still queued.
    pub fn queued_pieces(&self) -> usize {
        self.snapshots
            .iter()
            .chain(&self.frames)
            .map(|job| (job.data.len() - job.next).div_ceil(MAX_PIECE_PAYLOAD))
            .sum()
    }

    /// Queue a screen or camera JPEG; it replaces a queued frame of the same kind that has not started.
    pub fn enqueue_frame(&mut self, kind: Kind, frame_id: u16, jpeg: Vec<u8>) {
        assert!(
            matches!(kind, Kind::Screen | Kind::Camera),
            "frame kind {kind:?} is not Screen or Camera"
        );
        assert!(!jpeg.is_empty(), "image is empty");
        let job = Job {
            kind,
            stream: frame_id,
            data: jpeg,
            next: 0,
        };
        match self
            .frames
            .iter()
            .position(|queued| queued.kind == kind && !queued.started())
        {
            Some(index) => self.frames[index] = job,
            None => self.frames.push_back(job),
        }
    }

    /// Forget every queued frame of this kind, including one partly sent: sharing stopped, STOP, or the
    /// socket they were meant for is gone. The brain discards an unfinished frame when a piece of
    /// another frame id arrives.
    pub fn drop_frames(&mut self, kind: Kind) {
        self.frames.retain(|queued| queued.kind != kind);
    }

    /// Queue a snapshot image; snapshots are never replaced and go before frames.
    pub fn enqueue_snapshot(&mut self, snapshot_id: u16, image: Vec<u8>) {
        assert!(!image.is_empty(), "image is empty");
        self.snapshots.push_back(Job {
            kind: Kind::Snapshot,
            stream: snapshot_id,
            data: image,
            next: 0,
        });
    }

    /// Forget the queued snapshot with this id, even if partly sent. Returns whether one was queued.
    pub fn drop_snapshot(&mut self, snapshot_id: u16) -> bool {
        let before = self.snapshots.len();
        self.snapshots.retain(|job| job.stream != snapshot_id);
        self.snapshots.len() != before
    }

    /// Forget every queued snapshot and return their ids, so the caller can send snapshot.failed.
    pub fn drop_snapshots(&mut self) -> Vec<u16> {
        self.snapshots.drain(..).map(|job| job.stream).collect()
    }

    /// One tick: the mic chunk (PCM16 LE) first when given, then image pieces.
    pub fn tick(&mut self, out: &mut dyn FrameOut, mic: Option<&[u8]>, t_us: u64) -> Tick {
        let mut tick = Tick::default();
        if let Some(pcm) = mic {
            let header = Header {
                kind: Kind::Mic,
                flags: 0,
                stream: 0,
                seq: self.seq.next(Kind::Mic),
                t_us,
            };
            out.send_frame(frame::encode(header, pcm).expect("valid mic header"));
            tick.audio = true;
        }
        while tick.pieces < MAX_PIECES_PER_TICK && out.queued_bytes() < MAX_QUEUED_BYTES {
            let queue = if self.snapshots.is_empty() {
                &mut self.frames
            } else {
                &mut self.snapshots
            };
            let Some(job) = queue.front_mut() else { break };
            let start = job.next;
            let end = (start + MAX_PIECE_PAYLOAD).min(job.data.len());
            let flags = (if start == 0 { FLAG_FIRST } else { 0 })
                | (if end == job.data.len() { FLAG_LAST } else { 0 });
            let header = Header {
                kind: job.kind,
                flags,
                stream: job.stream,
                seq: self.seq.next(job.kind),
                t_us,
            };
            let bytes = frame::encode(header, &job.data[start..end]).expect("valid piece header");
            job.next = end;
            if job.done() {
                queue.pop_front();
            }
            out.send_frame(bytes);
            tick.pieces += 1;
        }
        tick
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct Socket {
        sent: Vec<Vec<u8>>,
        queued: usize,
    }

    impl FrameOut for Socket {
        fn queued_bytes(&self) -> usize {
            self.queued
        }

        fn send_frame(&mut self, frame: Vec<u8>) {
            self.sent.push(frame);
        }
    }

    fn header(bytes: &[u8]) -> Header {
        frame::decode(bytes).unwrap().header
    }

    #[test]
    fn mic_first_then_two_pieces_per_tick() {
        let mut sender = Sender::default();
        let mut socket = Socket::default();
        sender.enqueue_frame(Kind::Screen, 7, vec![1; MAX_PIECE_PAYLOAD * 3]);
        let tick = sender.tick(&mut socket, Some(&[0, 0]), 5);
        assert_eq!(
            tick,
            Tick {
                audio: true,
                pieces: 2
            }
        );
        assert_eq!(header(&socket.sent[0]).kind, Kind::Mic);
        let first = header(&socket.sent[1]);
        assert_eq!(
            (first.kind, first.flags, first.stream, first.seq),
            (Kind::Screen, FLAG_FIRST, 7, 0)
        );
        assert_eq!(socket.sent[1].len(), MAX_PIECE_BYTES);
        sender.tick(&mut socket, None, 6);
        let last = header(socket.sent.last().unwrap());
        assert_eq!((last.flags, last.seq), (FLAG_LAST, 2));
        assert_eq!(sender.queued_pieces(), 0);
    }

    #[test]
    fn a_full_socket_holds_images_but_never_audio() {
        let mut sender = Sender::default();
        let mut socket = Socket {
            queued: MAX_QUEUED_BYTES,
            ..Socket::default()
        };
        sender.enqueue_frame(Kind::Camera, 1, vec![1; 10]);
        assert_eq!(
            sender.tick(&mut socket, Some(&[0, 0]), 0),
            Tick {
                audio: true,
                pieces: 0
            }
        );
        assert_eq!(sender.queued_pieces(), 1);
    }

    #[test]
    fn snapshots_go_before_frames_and_a_one_piece_image_has_both_flags() {
        let mut sender = Sender::default();
        let mut socket = Socket::default();
        sender.enqueue_frame(Kind::Screen, 1, vec![1; 10]);
        sender.enqueue_snapshot(9, vec![2; 10]);
        sender.tick(&mut socket, None, 0);
        let first = header(&socket.sent[0]);
        assert_eq!(
            (first.kind, first.flags, first.stream),
            (Kind::Snapshot, FLAG_FIRST | FLAG_LAST, 9)
        );
        assert_eq!(header(&socket.sent[1]).kind, Kind::Screen);
    }

    #[test]
    fn a_newer_frame_replaces_a_waiting_one_but_not_one_being_sent() {
        let mut sender = Sender::default();
        let mut socket = Socket::default();
        sender.enqueue_frame(Kind::Screen, 1, vec![1; MAX_PIECE_PAYLOAD * 3]);
        sender.tick(&mut socket, None, 0);
        sender.enqueue_frame(Kind::Screen, 2, vec![2; 10]);
        sender.enqueue_frame(Kind::Screen, 3, vec![3; 10]);
        for _ in 0..3 {
            sender.tick(&mut socket, None, 0);
        }
        let streams: Vec<u16> = socket.sent.iter().map(|f| header(f).stream).collect();
        assert_eq!(streams, vec![1, 1, 1, 3]);
        let seqs: Vec<u32> = socket.sent.iter().map(|f| header(f).seq).collect();
        assert_eq!(seqs, vec![0, 1, 2, 3], "no gap where frame 2 was replaced");
    }

    #[test]
    fn dropping_snapshots_returns_their_ids() {
        let mut sender = Sender::default();
        sender.enqueue_snapshot(4, vec![1]);
        sender.enqueue_snapshot(5, vec![1]);
        assert!(sender.drop_snapshot(4));
        assert!(!sender.drop_snapshot(4));
        assert_eq!(sender.drop_snapshots(), vec![5]);
        sender.enqueue_frame(Kind::Screen, 1, vec![1]);
        sender.enqueue_frame(Kind::Camera, 1, vec![1]);
        sender.drop_frames(Kind::Screen);
        assert_eq!(sender.queued_pieces(), 1);
    }
}
