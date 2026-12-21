//! Voice playout with per-response accounting, at the output device's rate. A port of the
//! ResponsePlayer of web/dsp.js, without the resampling: the caller hands over samples already at the
//! device rate (see voice.rs), so the audio thread only copies samples.
//!
//! Each response is a segment of one ring. A response starts playing once it has `prebuffer` samples
//! or has ended. When the reader passes the last sample of an ended response, `render` records a Done
//! event. Running dry inside a response that has not ended counts one underrun per dry spell.

use std::collections::VecDeque;

use jarvis_protocol::response_newer;

/// The ring holds this much audio before it has to grow (3 MB at 48 kHz): replies come faster than
/// they play, and growing happens while the audio thread waits for the lock.
const RING_SECONDS: usize = 16;
/// Results kept for flushes of responses that already finished.
const RECORDS_KEPT: usize = 32;
/// Done events are drained every 20 ms; this many fit without the audio thread allocating.
const EVENTS_RESERVED: usize = 64;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PlayerEvent {
    /// The last sample of the response was read out.
    Done {
        response: u16,
        played_ms: u64,
        underruns: u64,
    },
}

/// What the player recorded for a response: the answer to a flush of it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Played {
    pub response: u16,
    pub played_ms: u64,
    pub underruns: u64,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PlayerError(pub String);

impl std::fmt::Display for PlayerError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for PlayerError {}

#[derive(Clone, Debug)]
struct Segment {
    response: u16,
    /// Ring write count at the segment's first sample.
    start: u64,
    written: u64,
    ended: bool,
    started: bool,
    underruns: u64,
    dry: bool,
}

/// Growable ring of samples with total read and write counters. Writes never drop samples.
#[derive(Clone, Debug)]
struct Ring {
    data: Vec<f32>,
    read: u64,
    write: u64,
}

impl Ring {
    fn available(&self) -> u64 {
        self.write - self.read
    }

    fn push(&mut self, samples: &[f32]) {
        let needed = self.available() as usize + samples.len();
        if needed > self.data.len() {
            self.grow(needed.max(2 * self.data.len()));
        }
        let cap = self.data.len();
        let start = (self.write % cap as u64) as usize;
        let first = samples.len().min(cap - start);
        self.data[start..start + first].copy_from_slice(&samples[..first]);
        self.data[..samples.len() - first].copy_from_slice(&samples[first..]);
        self.write += samples.len() as u64;
    }

    fn pop_into(&mut self, out: &mut [f32]) -> usize {
        let n = out.len().min(self.available() as usize);
        let cap = self.data.len();
        let start = (self.read % cap as u64) as usize;
        let first = n.min(cap - start);
        out[..first].copy_from_slice(&self.data[start..start + first]);
        out[first..n].copy_from_slice(&self.data[..n - first]);
        self.read += n as u64;
        n
    }

    fn discard(&mut self, count: u64) {
        self.read += count.min(self.available());
    }

    fn grow(&mut self, capacity: usize) {
        let mut data = vec![0.0; capacity];
        let len = self.available() as usize;
        let cap = self.data.len();
        let start = (self.read % cap as u64) as usize;
        let first = len.min(cap - start);
        let new_start = (self.read % capacity as u64) as usize;
        // The unread samples keep their absolute positions, so read and write counts stay valid.
        for (offset, &sample) in self.data[start..start + first]
            .iter()
            .chain(&self.data[..len - first])
            .enumerate()
        {
            let at = new_start + offset;
            data[if at >= capacity { at - capacity } else { at }] = sample;
        }
        self.data = data;
    }
}

#[derive(Clone, Debug)]
pub struct ResponsePlayer {
    rate: u32,
    prebuffer: u64,
    underruns: u64,
    ring: Ring,
    segments: VecDeque<Segment>,
    records: VecDeque<(u16, Played)>,
    events: Vec<PlayerEvent>,
}

impl ResponsePlayer {
    /// A player at the device `rate` that starts a response after `prebuffer_ms` of audio.
    pub fn new(rate: u32, prebuffer_ms: u32) -> ResponsePlayer {
        ResponsePlayer {
            rate,
            prebuffer: u64::from(rate) * u64::from(prebuffer_ms) / 1000,
            underruns: 0,
            ring: Ring {
                data: vec![0.0; rate as usize * RING_SECONDS],
                read: 0,
                write: 0,
            },
            segments: VecDeque::new(),
            records: VecDeque::with_capacity(RECORDS_KEPT + 1),
            events: Vec::with_capacity(EVENTS_RESERVED),
        }
    }

    pub fn rate(&self) -> u32 {
        self.rate
    }

    pub fn underruns(&self) -> u64 {
        self.underruns
    }

    pub fn buffered_ms(&self) -> u64 {
        self.ms(self.ring.available())
    }

    /// The response being played now and how much of it was read out, or None when nothing plays.
    pub fn position(&self) -> Option<Played> {
        let seg = self.segments.front().filter(|seg| seg.started)?;
        let played = self.ring.read.saturating_sub(seg.start).min(seg.written);
        Some(Played {
            response: seg.response,
            played_ms: self.ms(played),
            underruns: seg.underruns,
        })
    }

    /// Whether a response was handed over and has neither finished nor been flushed.
    pub fn is_open(&self, response: u16) -> bool {
        self.segments.iter().any(|seg| seg.response == response)
    }

    pub fn begin(&mut self, response: u16) -> Result<(), PlayerError> {
        if self.records.iter().any(|(r, _)| *r == response) {
            return Err(PlayerError(format!(
                "audio.begin for response {response}, which already finished"
            )));
        }
        if let Some(last) = self.segments.back() {
            if !last.ended {
                return Err(PlayerError(format!(
                    "audio.begin for response {response} before response {} ended",
                    last.response
                )));
            }
            if !response_newer(response, last.response) {
                return Err(PlayerError(format!(
                    "audio.begin for response {response} is not newer than response {}",
                    last.response
                )));
            }
        }
        self.segments.push_back(Segment {
            response,
            start: self.ring.write,
            written: 0,
            ended: false,
            started: false,
            underruns: 0,
            dry: false,
        });
        Ok(())
    }

    /// Append device-rate samples to the response that is streaming now.
    pub fn write(&mut self, response: u16, samples: &[f32]) -> Result<(), PlayerError> {
        self.streaming(response, "audio")?;
        self.ring.push(samples);
        if let Some(seg) = self.segments.back_mut() {
            seg.written += samples.len() as u64;
        }
        Ok(())
    }

    /// Mark the end of the streaming response; the caller has written its last samples.
    pub fn end(&mut self, response: u16) -> Result<(), PlayerError> {
        self.streaming(response, "audio.end")?;
        if let Some(seg) = self.segments.back_mut() {
            seg.ended = true;
        }
        Ok(())
    }

    /// Drop all queued audio of this response and of every older one. A response flushed twice, or one
    /// that already finished, gives the stored result; one never seen counts as 0 ms played.
    /// `latency_ms` is the output delay after the ring: audio read out within that time was not heard
    /// yet, so it does not count as played for the segments this call cuts.
    pub fn flush(&mut self, response: u16, latency_ms: u64) -> Played {
        let unheard = u64::from(self.rate) * latency_ms / 1000;
        while let Some(seg) = self.segments.front() {
            if response_newer(seg.response, response) {
                break;
            }
            let seg = self.segments.pop_front().expect("front exists");
            let read = self.ring.read.saturating_sub(seg.start).min(seg.written);
            self.ring
                .discard((seg.start + seg.written).saturating_sub(self.ring.read));
            let played = read.saturating_sub(unheard);
            self.remember(Played {
                response: seg.response,
                played_ms: self.ms(played),
                underruns: seg.underruns,
            });
        }
        match self.records.iter().find(|(r, _)| *r == response) {
            Some((_, record)) => *record,
            None => {
                let record = Played {
                    response,
                    played_ms: 0,
                    underruns: 0,
                };
                self.remember(record);
                record
            }
        }
    }

    /// Fill one output buffer; silence where nothing plays. Records a Done event for every response
    /// whose last sample was read in this call. Allocates nothing while fewer than 64 events wait.
    pub fn render(&mut self, out: &mut [f32]) {
        let n = out.len();
        let mut i = 0;
        while i < n {
            let Some(seg) = self.segments.front_mut() else {
                break;
            };
            let mut avail = (seg.start + seg.written).saturating_sub(self.ring.read);
            if !seg.started {
                if avail < self.prebuffer && !seg.ended {
                    break;
                }
                seg.started = true;
            }
            if avail > 0 {
                let want = (avail as usize).min(n - i);
                let k = self.ring.pop_into(&mut out[i..i + want]);
                i += k;
                avail -= k as u64;
                seg.dry = false;
            }
            if avail > 0 {
                continue;
            }
            if seg.ended {
                let seg = self.segments.pop_front().expect("front exists");
                let record = Played {
                    response: seg.response,
                    played_ms: self.ms(seg.written),
                    underruns: seg.underruns,
                };
                self.remember(record);
                self.events.push(PlayerEvent::Done {
                    response: record.response,
                    played_ms: record.played_ms,
                    underruns: record.underruns,
                });
                continue;
            }
            if i < n && !seg.dry {
                seg.dry = true;
                seg.underruns += 1;
                self.underruns += 1;
            }
            break;
        }
        out[i..].fill(0.0);
    }

    /// Move the recorded events into `into`.
    pub fn take_events(&mut self, into: &mut Vec<PlayerEvent>) {
        into.append(&mut self.events);
    }

    fn streaming(&self, response: u16, what: &str) -> Result<(), PlayerError> {
        match self.segments.back() {
            Some(seg) if seg.response == response && !seg.ended => Ok(()),
            _ => Err(PlayerError(format!(
                "{what} for response {response}, which is not the streaming response"
            ))),
        }
    }

    fn ms(&self, samples: u64) -> u64 {
        samples * 1000 / u64::from(self.rate)
    }

    fn remember(&mut self, record: Played) {
        self.records.retain(|(r, _)| *r != record.response);
        self.records.push_back((record.response, record));
        if self.records.len() > RECORDS_KEPT {
            self.records.pop_front();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const RATE: u32 = 48_000;

    fn player() -> ResponsePlayer {
        ResponsePlayer::new(RATE, 80)
    }

    fn render(p: &mut ResponsePlayer, n: usize) -> Vec<f32> {
        let mut out = vec![1.0; n];
        p.render(&mut out);
        out
    }

    fn events(p: &mut ResponsePlayer) -> Vec<PlayerEvent> {
        let mut out = Vec::new();
        p.take_events(&mut out);
        out
    }

    #[test]
    fn waits_for_the_prebuffer_then_plays_and_reports_done() {
        let mut p = player();
        p.begin(1).unwrap();
        p.write(1, &vec![0.5; 1_000]).unwrap();
        assert!(
            render(&mut p, 128).iter().all(|&s| s == 0.0),
            "under 80 ms: silent"
        );
        p.write(1, &vec![0.5; 3_000]).unwrap();
        assert!(render(&mut p, 128).iter().all(|&s| s == 0.5));
        p.end(1).unwrap();
        let mut total = 128;
        while !p.segments.is_empty() {
            render(&mut p, 128);
            total += 128;
        }
        assert!(total >= 4_000);
        assert_eq!(
            events(&mut p),
            vec![PlayerEvent::Done {
                response: 1,
                played_ms: 4_000 * 1000 / 48_000,
                underruns: 0
            }]
        );
    }

    #[test]
    fn an_ended_short_response_plays_without_the_prebuffer() {
        let mut p = player();
        p.begin(3).unwrap();
        p.write(3, &[0.25; 100]).unwrap();
        p.end(3).unwrap();
        let out = render(&mut p, 128);
        assert!(out[..100].iter().all(|&s| s == 0.25));
        assert!(out[100..].iter().all(|&s| s == 0.0));
        assert_eq!(events(&mut p).len(), 1);
    }

    #[test]
    fn running_dry_counts_one_underrun_per_spell() {
        let mut p = player();
        p.begin(1).unwrap();
        p.write(1, &vec![0.1; 4_000]).unwrap();
        render(&mut p, 4_000);
        render(&mut p, 128);
        render(&mut p, 128);
        assert_eq!(p.underruns(), 1);
        p.write(1, &vec![0.1; 200]).unwrap();
        render(&mut p, 128);
        render(&mut p, 128);
        assert_eq!(p.underruns(), 2);
    }

    #[test]
    fn flush_counts_only_what_was_read_minus_the_output_latency() {
        let mut p = player();
        p.begin(1).unwrap();
        p.write(1, &vec![0.1; 48_000]).unwrap();
        render(&mut p, 24_000);
        // 500 ms read, 100 ms of it still in the output pipeline.
        let played = p.flush(1, 100);
        assert_eq!(
            played,
            Played {
                response: 1,
                played_ms: 400,
                underruns: 0
            }
        );
        assert!(render(&mut p, 128).iter().all(|&s| s == 0.0));
        assert_eq!(
            p.flush(1, 0),
            played,
            "a second flush gives the stored result"
        );
    }

    #[test]
    fn flush_cuts_every_older_response_and_keeps_newer_ones() {
        let mut p = player();
        p.begin(1).unwrap();
        p.write(1, &vec![0.1; 4_800]).unwrap();
        p.end(1).unwrap();
        p.begin(2).unwrap();
        p.write(2, &vec![0.2; 4_800]).unwrap();
        p.end(2).unwrap();
        p.begin(3).unwrap();
        p.write(3, &vec![0.3; 4_800]).unwrap();
        render(&mut p, 2_400);
        let played = p.flush(2, 0);
        assert_eq!(played.played_ms, 0, "response 2 had not started");
        assert_eq!(p.flush(1, 0).played_ms, 50);
        assert!(!p.is_open(1) && !p.is_open(2) && p.is_open(3));
        let out = render(&mut p, 128);
        assert!(out.iter().all(|&s| s == 0.3));
    }

    #[test]
    fn a_flush_of_an_unknown_response_counts_zero() {
        let mut p = player();
        assert_eq!(
            p.flush(9, 0),
            Played {
                response: 9,
                played_ms: 0,
                underruns: 0
            }
        );
        assert!(p.begin(9).is_err(), "a flushed response cannot begin later");
    }

    #[test]
    fn begin_rules() {
        let mut p = player();
        p.begin(5).unwrap();
        assert!(p.begin(6).is_err(), "5 has not ended");
        p.end(5).unwrap();
        assert!(p.begin(4).is_err(), "not newer");
        p.begin(6).unwrap();
        assert!(p.write(5, &[0.0]).is_err(), "5 is not streaming");
    }

    #[test]
    fn the_ring_grows_without_losing_samples() {
        let mut p = player();
        p.begin(1).unwrap();
        let input: Vec<f32> = (0..1_000_000).map(|i| (i % 1000) as f32 / 1000.0).collect();
        p.write(1, &input).unwrap();
        p.end(1).unwrap();
        let mut out = Vec::new();
        while !p.segments.is_empty() {
            out.extend(render(&mut p, 512));
        }
        assert_eq!(&out[..input.len()], input.as_slice());
    }

    #[test]
    fn position_reports_the_playing_response() {
        let mut p = player();
        assert_eq!(p.position(), None);
        p.begin(7).unwrap();
        p.write(7, &vec![0.0; 9_600]).unwrap();
        render(&mut p, 4_800);
        assert_eq!(
            p.position(),
            Some(Played {
                response: 7,
                played_ms: 100,
                underruns: 0
            })
        );
    }
}
