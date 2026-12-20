//! The maths of the echo probe (`jarvis --echo-probe`): a known test sound, levels in dBFS, the echo
//! delay by normalised cross-correlation, and the table the probe prints. The probe itself plays the
//! sound through the voice unit and records the microphone; that part needs a real Mac.

use crate::dsp::{RateError, Resampler, rms};

/// The test sound's level: about as loud as Jarvis's voice.
pub const CLIP_DBFS: f32 = -20.0;
/// Below this match score the echo is not found in the recording (a headset, or a canceller that
/// removed it): its delay is not reported.
pub const MATCH_MIN: f32 = 0.1;
/// The delay search works at this rate: enough to place the echo within a fraction of a millisecond,
/// and three times cheaper than the device rate.
pub const SEARCH_RATE: u32 = 16_000;

/// RMS level in dBFS (0 dBFS is a full-scale square wave); silence is -180 dBFS.
pub fn dbfs(samples: &[f32]) -> f32 {
    20.0 * rms(samples).max(1e-9).log10()
}

/// White noise at CLIP_DBFS for `seconds` at `rate`, the same every time, with 10 ms fades so it starts
/// and stops without a click.
pub fn test_clip(rate: u32, seconds: f32) -> Vec<f32> {
    let len = (rate as f32 * seconds) as usize;
    // Uniform noise in [-1, 1] has an RMS of 1/sqrt(3).
    let scale = 10f32.powf(CLIP_DBFS / 20.0) * 3f32.sqrt();
    let mut state: u32 = 0x9E37_79B9;
    let mut clip: Vec<f32> = (0..len)
        .map(|_| {
            // xorshift32
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            (state as f32 / u32::MAX as f32 * 2.0 - 1.0) * scale
        })
        .collect();
    let fade = (rate / 100) as usize;
    for i in 0..fade.min(len / 2) {
        let gain = i as f32 / fade as f32;
        clip[i] *= gain;
        clip[len - 1 - i] *= gain;
    }
    clip
}

/// Where the reference is found in a recording.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Lag {
    /// Samples from the start of the recording to the start of the echo.
    pub samples: usize,
    /// Normalised cross-correlation at that lag, 0 to 1: 1 is the reference itself, scaled.
    pub score: f32,
}

/// The lag in 0..=max_lag where `reference` best matches `recorded`, by normalised cross-correlation
/// (an inverted echo counts as a match). None when the recording is shorter than the reference or
/// either is silent.
pub fn echo_delay(reference: &[f32], recorded: &[f32], max_lag: usize) -> Option<Lag> {
    let n = reference.len();
    if n == 0 || recorded.len() < n {
        return None;
    }
    let square = |x: &f32| f64::from(*x) * f64::from(*x);
    let reference_energy: f64 = reference.iter().map(square).sum();
    if reference_energy == 0.0 {
        return None;
    }
    let mut best: Option<Lag> = None;
    for lag in 0..=max_lag.min(recorded.len() - n) {
        let window = &recorded[lag..lag + n];
        let energy: f64 = window.iter().map(square).sum();
        if energy == 0.0 {
            continue;
        }
        let dot: f64 = reference
            .iter()
            .zip(window)
            .map(|(a, b)| f64::from(*a) * f64::from(*b))
            .sum();
        let score = (dot / (reference_energy * energy).sqrt()).abs() as f32;
        if best.is_none_or(|b| score > b.score) {
            best = Some(Lag {
                samples: lag,
                score,
            });
        }
    }
    best
}

/// `echo_delay` on copies of both signals taken down from `rate` to SEARCH_RATE; the lag is given back
/// in samples at `rate`. Both go through the same filter, so its delay cancels out.
pub fn echo_delay_at(
    reference: &[f32],
    recorded: &[f32],
    rate: u32,
    max_lag_ms: u32,
) -> Result<Option<Lag>, RateError> {
    let down = |signal: &[f32]| -> Result<Vec<f32>, RateError> {
        let mut resampler = Resampler::new(rate, SEARCH_RATE)?;
        let mut out = Vec::with_capacity(signal.len());
        resampler.process(signal, &mut out);
        resampler.drain(&mut out);
        Ok(out)
    };
    let max_lag = (SEARCH_RATE as u64 * u64::from(max_lag_ms) / 1000) as usize;
    let lag = echo_delay(&down(reference)?, &down(recorded)?, max_lag);
    Ok(lag.map(|lag| Lag {
        samples: (lag.samples as u64 * u64::from(rate) / u64::from(SEARCH_RATE)) as usize,
        score: lag.score,
    }))
}

/// The level of the echo: the recording over the test sound's length, from where the echo starts
/// (`path_lag`, from a recording with a clear match) or from the start when no echo path is known.
pub fn echo_level(recorded: &[f32], clip_len: usize, path_lag: Option<usize>) -> f32 {
    let start = path_lag.unwrap_or(0).min(recorded.len());
    let end = (start + clip_len).min(recorded.len());
    dbfs(&recorded[start..end])
}

/// One measurement: the voice unit's setting and what the microphone heard.
#[derive(Clone, Debug, PartialEq)]
pub struct ProbeRow {
    /// Voice processing (echo cancellation and noise suppression) on, or bypassed.
    pub processing: bool,
    pub agc: bool,
    /// The microphone with nothing playing.
    pub room_dbfs: f32,
    /// The microphone while the test sound plays and nobody talks.
    pub echo_dbfs: f32,
    pub lag: Option<Lag>,
}

/// The probe's result as a small table, rows in the order measured.
pub fn table(heading: &str, rows: &[ProbeRow], rate: u32) -> String {
    let mut out = format!(
        "{heading}\n\n{:<17}{:<6}{:>10}{:>11}{:>16}{:>11}{:>8}\n",
        "voice processing", "AGC", "room", "echo", "echo - room", "delay", "match"
    );
    for row in rows {
        let delay = match row.lag {
            Some(lag) if lag.score >= MATCH_MIN => {
                format!("{} ms", lag.samples as u64 * 1000 / u64::from(rate))
            }
            _ => "-".to_string(),
        };
        let score = row
            .lag
            .map_or_else(|| "-".to_string(), |lag| format!("{:.2}", lag.score));
        out.push_str(&format!(
            "{:<17}{:<6}{:>10}{:>11}{:>16}{:>11}{:>8}\n",
            if row.processing { "on" } else { "bypassed" },
            if row.agc { "on" } else { "off" },
            format!("{:.1} dB", row.room_dbfs),
            format!("{:.1} dB", row.echo_dbfs),
            format!("{:.1} dB", row.echo_dbfs - row.room_dbfs),
            delay,
            score,
        ));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn levels_are_in_dbfs() {
        let sine: Vec<f32> = (0..48_000)
            .map(|i| (i as f32 * 2.0 * std::f32::consts::PI * 440.0 / 48_000.0).sin())
            .collect();
        assert!((dbfs(&sine) + 3.01).abs() < 0.05, "{}", dbfs(&sine));
        assert!((dbfs(&[0.0; 10]) + 180.0).abs() < 0.01);
    }

    #[test]
    fn the_test_clip_is_repeatable_at_its_level_and_fades() {
        let clip = test_clip(48_000, 1.0);
        assert_eq!(clip.len(), 48_000);
        assert_eq!(clip, test_clip(48_000, 1.0));
        assert!((dbfs(&clip) - CLIP_DBFS).abs() < 0.3, "{}", dbfs(&clip));
        assert_eq!(clip[0], 0.0);
        assert!(clip.iter().all(|x| x.abs() <= 0.18));
    }

    /// `clip` delayed by `lag` samples, scaled by `gain`, over noise at `noise` RMS.
    fn echo_of(clip: &[f32], lag: usize, gain: f32, noise: f32, extra: usize) -> Vec<f32> {
        let mut state: u32 = 12_345;
        let mut out: Vec<f32> = (0..lag + clip.len() + extra)
            .map(|_| {
                state = state.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                (state as f32 / u32::MAX as f32 * 2.0 - 1.0) * noise * 3f32.sqrt()
            })
            .collect();
        for (i, x) in clip.iter().enumerate() {
            out[lag + i] += x * gain;
        }
        out
    }

    #[test]
    fn the_echo_delay_is_found_through_noise_and_attenuation() {
        let clip = test_clip(8_000, 0.5);
        let recorded = echo_of(&clip, 937, -0.1, 0.005, 1_000);
        let lag = echo_delay(&clip, &recorded, 1_500).unwrap();
        assert_eq!(lag.samples, 937);
        assert!(lag.score > 0.8, "{lag:?}");
    }

    #[test]
    fn no_echo_gives_a_low_score() {
        let clip = test_clip(8_000, 0.5);
        let recorded = echo_of(&clip, 300, 0.0, 0.01, 1_000);
        let lag = echo_delay(&clip, &recorded, 1_000).unwrap();
        assert!(lag.score < MATCH_MIN, "{lag:?}");
        assert_eq!(
            echo_delay(&clip, &recorded[..100], 1_000),
            None,
            "too short"
        );
        assert_eq!(echo_delay(&clip, &vec![0.0; 6_000], 1_000), None, "silent");
    }

    #[test]
    fn the_delay_survives_the_rate_change() {
        let clip = test_clip(48_000, 0.4);
        let recorded = echo_of(&clip, 7_200, 0.3, 0.002, 4_800);
        let lag = echo_delay_at(&clip, &recorded, 48_000, 200)
            .unwrap()
            .unwrap();
        // 150 ms, within one sample at the search rate (3 samples at 48 kHz).
        assert!(lag.samples.abs_diff(7_200) <= 3, "{lag:?}");
        assert!(lag.score > 0.8, "{lag:?}");
    }

    #[test]
    fn the_echo_level_is_measured_where_the_echo_is() {
        let clip = test_clip(8_000, 0.5);
        let recorded = echo_of(&clip, 800, 0.1, 0.0, 800);
        let level = echo_level(&recorded, clip.len(), Some(800));
        assert!((level - (CLIP_DBFS - 20.0)).abs() < 0.3, "{level}");
        assert!(
            echo_level(&recorded, clip.len(), None) < level,
            "silence before the echo counts"
        );
        assert!(echo_level(&recorded, clip.len(), Some(1_000_000)) < -179.0);
    }

    #[test]
    fn the_table_has_one_line_per_measurement() {
        let rows = [
            ProbeRow {
                processing: false,
                agc: false,
                room_dbfs: -62.04,
                echo_dbfs: -30.0,
                lag: Some(Lag {
                    samples: 6_864,
                    score: 0.91,
                }),
            },
            ProbeRow {
                processing: true,
                agc: true,
                room_dbfs: -70.0,
                echo_dbfs: -66.5,
                lag: Some(Lag {
                    samples: 100,
                    score: 0.04,
                }),
            },
        ];
        let text = table("Echo probe.", &rows, 48_000);
        let lines: Vec<&str> = text.lines().collect();
        assert_eq!(lines[0], "Echo probe.");
        assert!(lines[2].starts_with("voice processing AGC"));
        assert_eq!(
            lines[3].split_whitespace().collect::<Vec<_>>(),
            [
                "bypassed", "off", "-62.0", "dB", "-30.0", "dB", "32.0", "dB", "143", "ms", "0.91"
            ]
        );
        assert_eq!(
            lines[4].split_whitespace().collect::<Vec<_>>(),
            [
                "on", "on", "-70.0", "dB", "-66.5", "dB", "3.5", "dB", "-", "0.04"
            ]
        );
    }
}
