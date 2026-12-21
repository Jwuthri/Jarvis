//! The voice path between the brain and the audio device, without the device itself.
//!
//! `VoiceRouter` routes the brain's audio.begin / kind-4 frames / audio.end / audio.flush into a
//! `ResponsePlayer` and writes the playback reports the brain needs to know what the user really heard
//! (the logic of the voice section of web/app.js). `MicPipeline` turns device-rate microphone samples
//! into the 20 ms PCM16 chunks of welcome.audio.in_rate.

use std::sync::{Mutex, MutexGuard, PoisonError};

use jarvis_protocol::{ClientMessage, PlaybackState, response_newer};

use crate::dsp::{Chunker, RateError, Resampler, chunk_samples, f32_to_pcm16le, pcm16le_to_f32};
use crate::player::{Played, PlayerEvent, ResponsePlayer};

/// Audio is buffered this long before a response starts, against network jitter.
pub const PREBUFFER_MS: u32 = 80;
/// The mic sends one frame per this many milliseconds.
pub const MIC_CHUNK_MS: u32 = 20;
/// The largest output delay a playback report may carry (protocol: playback.latency_ms).
pub const REPORT_LATENCY_MAX_MS: u64 = 1_000;

/// Something worth a line in the transcript or the log; the router itself never logs.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum VoiceNote {
    /// audio.end disagrees with the audio received.
    Mismatch {
        response: u16,
        received: u64,
        total_samples: u64,
    },
    /// A message out of order or for a response that is not streaming; it was dropped.
    Dropped(String),
}

struct Stream {
    response: u16,
    resampler: Resampler,
    received: u64,
}

pub struct VoiceRouter {
    device_rate: u32,
    out_rate: Option<u32>,
    latest_begun: Option<u16>,
    flushed: Option<u16>,
    /// Responses handed to the player that it has neither finished nor flushed, oldest first.
    unfinished: Vec<u16>,
    stream: Option<Stream>,
    pcm: Vec<f32>,
    resampled: Vec<f32>,
}

impl VoiceRouter {
    pub fn new(device_rate: u32) -> VoiceRouter {
        VoiceRouter {
            device_rate,
            out_rate: None,
            latest_begun: None,
            flushed: None,
            unfinished: Vec::new(),
            stream: None,
            pcm: Vec::new(),
            resampled: Vec::new(),
        }
    }

    /// The brain's voice rate (welcome.audio.out_rate).
    pub fn configure(&mut self, out_rate: u32) {
        self.out_rate = Some(out_rate);
    }

    /// A new brain session numbers its responses from 1 again: forget every response. The caller also
    /// replaces the player.
    pub fn reset(&mut self) {
        self.latest_begun = None;
        self.flushed = None;
        self.unfinished.clear();
        self.stream = None;
    }

    /// The audio device is gone (End session, or a device that could not be reopened): every response
    /// handed to the player and not finished is dropped. Returns one unasked flushed report per response,
    /// oldest first, with what was heard of it, so the brain cuts each one there and its echo guard
    /// knows the voice stopped. The caller then replaces the player.
    pub fn stop(
        &mut self,
        player: Option<&Mutex<ResponsePlayer>>,
        latency_ms: u64,
    ) -> Vec<ClientMessage> {
        let dropped = std::mem::take(&mut self.unfinished);
        let reports = dropped
            .iter()
            .map(|&response| {
                let played = match player {
                    Some(player) => lock(player).flush(response, latency_ms),
                    None => Played {
                        response,
                        played_ms: 0,
                        underruns: 0,
                    },
                };
                // Nothing sounds after this, so the report carries no output delay.
                playback(played, PlaybackState::Flushed, None)
            })
            .collect();
        if let Some(&newest) = dropped.last() {
            self.mark_flushed(newest);
        }
        self.latest_begun = None;
        self.stream = None;
        reports
    }

    fn is_flushed(&self, response: u16) -> bool {
        self.flushed
            .is_some_and(|flushed| !response_newer(response, flushed))
    }

    fn accepts(&self, response: u16, halted: bool) -> bool {
        !halted && !self.is_flushed(response)
    }

    /// audio.begin. `player` is None while audio is not started: the voice is then dropped.
    pub fn begin(
        &mut self,
        player: Option<&Mutex<ResponsePlayer>>,
        response: u16,
        halted: bool,
    ) -> Result<(), VoiceNote> {
        if !self.accepts(response, halted) {
            return Ok(());
        }
        let Some(player) = player else {
            return Err(VoiceNote::Dropped(format!(
                "audio.begin for response {response}: audio is not started"
            )));
        };
        let out_rate = self
            .out_rate
            .ok_or_else(|| VoiceNote::Dropped("audio.begin before welcome".into()))?;
        let resampler = Resampler::new(out_rate, self.device_rate)
            .map_err(|RateError(e)| VoiceNote::Dropped(e))?;
        lock(player)
            .begin(response)
            .map_err(|e| VoiceNote::Dropped(e.0))?;
        self.stream = Some(Stream {
            response,
            resampler,
            received: 0,
        });
        self.latest_begun = Some(response);
        self.unfinished.push(response);
        Ok(())
    }

    /// One kind-4 frame: PCM16 LE at the brain's voice rate.
    pub fn voice(
        &mut self,
        player: Option<&Mutex<ResponsePlayer>>,
        response: u16,
        payload: &[u8],
        halted: bool,
    ) -> Result<(), VoiceNote> {
        if !self.accepts(response, halted) {
            return Ok(());
        }
        let Some(player) = player else {
            return Err(VoiceNote::Dropped(format!(
                "voice audio for response {response}: audio is not started"
            )));
        };
        let Some(stream) = self.stream.as_mut().filter(|s| s.response == response) else {
            return Err(VoiceNote::Dropped(format!(
                "voice audio for response {response} without audio.begin"
            )));
        };
        self.pcm.clear();
        pcm16le_to_f32(payload, &mut self.pcm).ok_or_else(|| {
            VoiceNote::Dropped(format!(
                "voice audio for response {response} has an odd length"
            ))
        })?;
        stream.received += self.pcm.len() as u64;
        self.resampled.clear();
        stream.resampler.process(&self.pcm, &mut self.resampled);
        // Decoding and resampling happen before the lock: the audio thread only ever waits for a copy.
        lock(player)
            .write(response, &self.resampled)
            .map_err(|e| VoiceNote::Dropped(e.0))
    }

    /// audio.end: the rest of the resampler goes to the player, and the response may end.
    pub fn end(
        &mut self,
        player: Option<&Mutex<ResponsePlayer>>,
        response: u16,
        total_samples: u64,
        halted: bool,
    ) -> Result<(), VoiceNote> {
        if !self.accepts(response, halted) {
            return Ok(());
        }
        let Some(player) = player else {
            return Err(VoiceNote::Dropped(format!(
                "audio.end for response {response}: audio is not started"
            )));
        };
        let Some(mut stream) = self.stream.take_if(|s| s.response == response) else {
            return Err(VoiceNote::Dropped(format!(
                "audio.end for response {response}, which is not streaming"
            )));
        };
        self.resampled.clear();
        stream.resampler.drain(&mut self.resampled);
        {
            let mut player = lock(player);
            player
                .write(response, &self.resampled)
                .map_err(|e| VoiceNote::Dropped(e.0))?;
            player.end(response).map_err(|e| VoiceNote::Dropped(e.0))?;
        }
        if stream.received != total_samples {
            return Err(VoiceNote::Mismatch {
                response,
                received: stream.received,
                total_samples,
            });
        }
        Ok(())
    }

    /// audio.flush: empty the player for this response and every older one, drop later frames for them,
    /// and answer with what was heard and, while audio plays, the output delay.
    pub fn flush(
        &mut self,
        player: Option<&Mutex<ResponsePlayer>>,
        response: u16,
        latency_ms: u64,
    ) -> ClientMessage {
        self.mark_flushed(response);
        let played = match player {
            Some(player) => lock(player).flush(response, latency_ms),
            None => Played {
                response,
                played_ms: 0,
                underruns: 0,
            },
        };
        playback(
            played,
            PlaybackState::Flushed,
            player.map(|_| report_latency(latency_ms)),
        )
    }

    /// Silence the player now without telling the brain: on STOP and on a lost socket. The player keeps
    /// what it recorded, so a later audio.flush of a resumed session gets the right played_ms.
    pub fn flush_locally(&mut self, player: Option<&Mutex<ResponsePlayer>>, latency_ms: u64) {
        let (Some(player), Some(latest)) = (player, self.latest_begun) else {
            return;
        };
        self.mark_flushed(latest);
        lock(player).flush(latest, latency_ms);
    }

    /// A player event: the report the brain waits for, with the output delay: the response was read
    /// out of the player, and it sounds for `latency_ms` more.
    pub fn on_event(&mut self, event: PlayerEvent, latency_ms: u64) -> ClientMessage {
        match event {
            PlayerEvent::Done {
                response,
                played_ms,
                underruns,
            } => {
                self.unfinished.retain(|r| *r != response);
                ClientMessage::Playback {
                    response,
                    played_ms,
                    state: PlaybackState::Done,
                    underruns,
                    latency_ms: Some(report_latency(latency_ms)),
                }
            }
        }
    }

    fn mark_flushed(&mut self, response: u16) {
        if self
            .flushed
            .is_none_or(|flushed| response_newer(response, flushed))
        {
            self.flushed = Some(response);
        }
        let flushed = self.flushed;
        self.unfinished
            .retain(|r| !flushed.is_some_and(|f| !response_newer(*r, f)));
        if self
            .stream
            .as_ref()
            .is_some_and(|s| self.is_flushed(s.response))
        {
            self.stream = None;
        }
    }

    /// Responses handed to the player and not finished or flushed, oldest first.
    pub fn unfinished(&self) -> &[u16] {
        &self.unfinished
    }
}

fn playback(played: Played, state: PlaybackState, latency_ms: Option<u32>) -> ClientMessage {
    ClientMessage::Playback {
        response: played.response,
        played_ms: played.played_ms,
        state,
        underruns: played.underruns,
        latency_ms,
    }
}

/// The output delay as a playback report carries it: whole milliseconds, at most one second.
fn report_latency(latency_ms: u64) -> u32 {
    latency_ms.min(REPORT_LATENCY_MAX_MS) as u32
}

/// Device-rate microphone samples to 20 ms PCM16 LE chunks at the brain's mic rate.
pub struct MicPipeline {
    resampler: Resampler,
    chunker: Chunker,
    resampled: Vec<f32>,
}

impl MicPipeline {
    pub fn new(device_rate: u32, in_rate: u32) -> Result<MicPipeline, RateError> {
        let size = chunk_samples(in_rate, MIC_CHUNK_MS).ok_or_else(|| {
            RateError(format!(
                "{MIC_CHUNK_MS} ms at {in_rate} Hz is not a whole number of samples"
            ))
        })?;
        Ok(MicPipeline {
            resampler: Resampler::new(device_rate, in_rate)?,
            chunker: Chunker::new(size),
            resampled: Vec::new(),
        })
    }

    pub fn in_rate(&self) -> u32 {
        self.resampler.out_rate()
    }

    /// Feed device samples; `emit` gets each completed chunk as PCM16 LE bytes.
    pub fn push(&mut self, samples: &[f32], mut emit: impl FnMut(Vec<u8>)) {
        self.resampled.clear();
        self.resampler.process(samples, &mut self.resampled);
        self.chunker.push(&self.resampled, |chunk| {
            let mut bytes = Vec::with_capacity(chunk.len() * 2);
            f32_to_pcm16le(chunk, &mut bytes);
            emit(bytes);
        });
    }
}

/// The player behind its lock. The lock is only held for short copies, and a panic while holding it
/// leaves the player usable, so a poisoned lock is taken as it is.
fn lock(player: &Mutex<ResponsePlayer>) -> MutexGuard<'_, ResponsePlayer> {
    player.lock().unwrap_or_else(PoisonError::into_inner)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    const DEVICE: u32 = 48_000;

    fn router() -> VoiceRouter {
        let mut r = VoiceRouter::new(DEVICE);
        r.configure(24_000);
        r
    }

    fn pcm(samples: usize) -> Vec<u8> {
        let mut out = Vec::new();
        f32_to_pcm16le(&vec![0.25; samples], &mut out);
        out
    }

    fn play_out(p: &Mutex<ResponsePlayer>, r: &mut VoiceRouter) -> Vec<ClientMessage> {
        let mut out = vec![0.0; 480];
        let mut events = Vec::new();
        for _ in 0..1_000 {
            p.lock().unwrap().render(&mut out);
            p.lock().unwrap().take_events(&mut events);
        }
        events.into_iter().map(|e| r.on_event(e, 45)).collect()
    }

    #[test]
    fn a_whole_response_plays_and_reports_done() {
        let (mut r, p) = (
            router(),
            Mutex::new(ResponsePlayer::new(DEVICE, PREBUFFER_MS)),
        );
        r.begin(Some(&p), 1, false).unwrap();
        r.voice(Some(&p), 1, &pcm(2_400), false).unwrap();
        r.voice(Some(&p), 1, &pcm(2_400), false).unwrap();
        r.end(Some(&p), 1, 4_800, false).unwrap();
        let reports = play_out(&p, &mut r);
        assert_eq!(reports.len(), 1);
        let ClientMessage::Playback {
            response: 1,
            played_ms,
            state: PlaybackState::Done,
            underruns: 0,
            latency_ms: Some(45),
        } = reports[0]
        else {
            panic!("{:?}", reports[0]);
        };
        assert!(
            (199..=201).contains(&played_ms),
            "200 ms of 24 kHz audio played as {played_ms} ms"
        );
        assert!(r.unfinished().is_empty());
    }

    #[test]
    fn audio_end_with_another_total_is_reported() {
        let (mut r, p) = (
            router(),
            Mutex::new(ResponsePlayer::new(DEVICE, PREBUFFER_MS)),
        );
        r.begin(Some(&p), 2, false).unwrap();
        r.voice(Some(&p), 2, &pcm(100), false).unwrap();
        assert_eq!(
            r.end(Some(&p), 2, 120, false),
            Err(VoiceNote::Mismatch {
                response: 2,
                received: 100,
                total_samples: 120
            })
        );
    }

    #[test]
    fn flush_answers_and_later_frames_of_that_response_are_dropped() {
        let (mut r, p) = (
            router(),
            Mutex::new(ResponsePlayer::new(DEVICE, PREBUFFER_MS)),
        );
        r.begin(Some(&p), 3, false).unwrap();
        r.voice(Some(&p), 3, &pcm(24_000), false).unwrap();
        let mut out = vec![0.0; 24_000];
        p.lock().unwrap().render(&mut out);
        let answer = r.flush(Some(&p), 3, 0);
        assert_eq!(
            answer,
            ClientMessage::Playback {
                response: 3,
                played_ms: 500,
                state: PlaybackState::Flushed,
                underruns: 0,
                latency_ms: Some(0),
            }
        );
        assert_eq!(
            r.voice(Some(&p), 3, &pcm(10), false),
            Ok(()),
            "dropped silently: flushed"
        );
        assert!(!p.lock().unwrap().is_open(3));
        // A newer response plays again.
        r.begin(Some(&p), 4, false).unwrap();
        assert!(p.lock().unwrap().is_open(4));
    }

    #[test]
    fn flush_without_audio_counts_zero() {
        let mut r = router();
        assert_eq!(
            r.flush(None, 9, 0),
            ClientMessage::Playback {
                response: 9,
                played_ms: 0,
                state: PlaybackState::Flushed,
                underruns: 0,
                latency_ms: None,
            },
            "no audio, so no output delay to report"
        );
    }

    #[test]
    fn halted_drops_voice_and_no_audio_is_a_note() {
        let (mut r, p) = (
            router(),
            Mutex::new(ResponsePlayer::new(DEVICE, PREBUFFER_MS)),
        );
        assert_eq!(r.begin(Some(&p), 1, true), Ok(()));
        assert!(!p.lock().unwrap().is_open(1));
        assert!(matches!(
            r.begin(None, 1, false),
            Err(VoiceNote::Dropped(_))
        ));
    }

    #[test]
    fn voice_needs_a_begin() {
        let (mut r, p) = (
            router(),
            Mutex::new(ResponsePlayer::new(DEVICE, PREBUFFER_MS)),
        );
        assert!(matches!(
            r.voice(Some(&p), 5, &pcm(10), false),
            Err(VoiceNote::Dropped(_))
        ));
    }

    #[test]
    fn flush_locally_silences_and_keeps_the_record() {
        let (mut r, p) = (
            router(),
            Mutex::new(ResponsePlayer::new(DEVICE, PREBUFFER_MS)),
        );
        r.begin(Some(&p), 6, false).unwrap();
        r.voice(Some(&p), 6, &pcm(24_000), false).unwrap();
        let mut out = vec![0.0; 9_600];
        p.lock().unwrap().render(&mut out);
        r.flush_locally(Some(&p), 0);
        assert!(!p.lock().unwrap().is_open(6));
        // The resumed session's audio.flush for it gets what was heard.
        assert_eq!(
            r.flush(Some(&p), 6, 5_000),
            ClientMessage::Playback {
                response: 6,
                played_ms: 200,
                state: PlaybackState::Flushed,
                underruns: 0,
                latency_ms: Some(1_000),
            },
            "the delay is capped at one second"
        );
    }

    #[test]
    fn stopping_the_device_reports_every_unfinished_response_oldest_first() {
        let (mut r, p) = (
            router(),
            Mutex::new(ResponsePlayer::new(DEVICE, PREBUFFER_MS)),
        );
        // Response 7 plays, 8 waits behind it (a tool answer behind its spoken preamble).
        r.begin(Some(&p), 7, false).unwrap();
        r.voice(Some(&p), 7, &pcm(24_000), false).unwrap();
        r.end(Some(&p), 7, 24_000, false).unwrap();
        r.begin(Some(&p), 8, false).unwrap();
        r.voice(Some(&p), 8, &pcm(2_400), false).unwrap();
        let mut out = vec![0.0; 14_400];
        p.lock().unwrap().render(&mut out);
        let reports = r.stop(Some(&p), 0);
        let summary: Vec<(u16, u64, Option<u32>)> = reports
            .iter()
            .map(|m| match m {
                ClientMessage::Playback {
                    response,
                    played_ms,
                    state: PlaybackState::Flushed,
                    latency_ms,
                    ..
                } => (*response, *played_ms, *latency_ms),
                other => panic!("{other:?}"),
            })
            .collect();
        assert_eq!(summary, vec![(7, 300, None), (8, 0, None)]);
        assert!(r.unfinished().is_empty());
        assert_eq!(
            r.voice(Some(&p), 8, &pcm(10), false),
            Ok(()),
            "late frames of a dropped response are dropped silently"
        );
        assert!(r.stop(Some(&p), 0).is_empty(), "nothing left to report");
    }

    #[test]
    fn reset_accepts_low_response_numbers_again() {
        let (mut r, p) = (
            router(),
            Mutex::new(ResponsePlayer::new(DEVICE, PREBUFFER_MS)),
        );
        r.flush(Some(&p), 40, 0);
        r.reset();
        let p = Mutex::new(ResponsePlayer::new(DEVICE, PREBUFFER_MS));
        r.begin(Some(&p), 1, false).unwrap();
        assert!(p.lock().unwrap().is_open(1));
    }

    #[test]
    fn mic_pipeline_makes_20_ms_chunks_at_the_brain_rate() {
        let mut mic = MicPipeline::new(DEVICE, 24_000).unwrap();
        let mut chunks = Vec::new();
        for _ in 0..10 {
            mic.push(&[0.1; 480], |c| chunks.push(c));
        }
        // 100 ms of input, minus the resampler's look-ahead: at least 4 whole chunks of 480 samples.
        assert!(chunks.len() >= 4, "{} chunks", chunks.len());
        assert!(chunks.iter().all(|c| c.len() == 960));
        assert!(MicPipeline::new(DEVICE, 11_025).is_err());
    }
}
