//! Pure audio helpers: a band-limited resampler, PCM16 conversion and fixed-size chunking.
//! A port of web/dsp.js with the same filter, so both clients send and play the same signal.

use std::sync::OnceLock;

pub const MIN_RATE: u32 = 8_000;
pub const MAX_RATE: u32 = 192_000;

// Kaiser-windowed sinc, tabulated per zero crossing and linearly interpolated. 16 zero crossings per
// side with beta 8 give about 80 dB of stopband attenuation. The cutoff sits at 0.42 of the lower rate,
// so the transition band ends before its Nyquist frequency.
const ZERO_CROSSINGS: usize = 16;
const TABLE_STEPS: usize = 512;
const KAISER_BETA: f64 = 8.0;
const CUTOFF_FRACTION: f64 = 0.42;
const TABLE_END: usize = ZERO_CROSSINGS * TABLE_STEPS;

fn bessel_i0(x: f64) -> f64 {
    let q = x * x / 4.0;
    let mut sum = 1.0;
    let mut term = 1.0;
    for k in 1..64 {
        let k = k as f64;
        term *= q / (k * k);
        sum += term;
        if term < sum * 1e-15 {
            break;
        }
    }
    sum
}

fn kernel_table() -> &'static [f64] {
    static TABLE: OnceLock<Vec<f64>> = OnceLock::new();
    TABLE.get_or_init(|| {
        // Two extra zero entries let the interpolation read table[i + 1] at the last index.
        let mut table = vec![0.0; TABLE_END + 2];
        let norm = bessel_i0(KAISER_BETA);
        for (i, entry) in table.iter_mut().enumerate().take(TABLE_END) {
            let u = i as f64 / TABLE_STEPS as f64;
            let x = u / ZERO_CROSSINGS as f64;
            let window = bessel_i0(KAISER_BETA * (1.0 - x * x).sqrt()) / norm;
            let sinc = if i == 0 {
                1.0
            } else {
                (std::f64::consts::PI * u).sin() / (std::f64::consts::PI * u)
            };
            *entry = sinc * window;
        }
        table
    })
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RateError(pub String);

impl std::fmt::Display for RateError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for RateError {}

pub fn check_rate(name: &str, rate: u32) -> Result<(), RateError> {
    if (MIN_RATE..=MAX_RATE).contains(&rate) {
        Ok(())
    } else {
        Err(RateError(format!(
            "{name}={rate} must be between {MIN_RATE} and {MAX_RATE} Hz"
        )))
    }
}

/// Streaming band-limited resampler between two integer rates. Output sample n is centred on input
/// time n * in_rate / out_rate, tracked in integers so long streams do not drift. `drain` flushes the
/// tail at the end of a stream; the resampler cannot be used after it.
#[derive(Clone, Debug)]
pub struct Resampler {
    in_rate: u32,
    out_rate: u32,
    table_per_sample: f64,
    reach: usize,
    hist: Vec<f32>,
    hist_len: usize,
    /// Centre of the next output in history samples, times out_rate.
    pos: u64,
    drained: bool,
}

impl Resampler {
    pub fn new(in_rate: u32, out_rate: u32) -> Result<Resampler, RateError> {
        check_rate("in_rate", in_rate)?;
        check_rate("out_rate", out_rate)?;
        let cutoff = CUTOFF_FRACTION * f64::from(in_rate.min(out_rate)) / f64::from(in_rate);
        let reach = (ZERO_CROSSINGS as f64 / (2.0 * cutoff)).ceil() as usize;
        // The history starts with reach + 1 zeros so the first output can be centred on input sample 0.
        let pad = reach + 1;
        Ok(Resampler {
            in_rate,
            out_rate,
            table_per_sample: 2.0 * cutoff * TABLE_STEPS as f64,
            reach,
            hist: vec![0.0; 2048.max(4 * pad)],
            hist_len: pad,
            pos: pad as u64 * u64::from(out_rate),
            drained: false,
        })
    }

    pub fn in_rate(&self) -> u32 {
        self.in_rate
    }

    pub fn out_rate(&self) -> u32 {
        self.out_rate
    }

    /// Resample the next block of input, appending the output to `out`.
    pub fn process(&mut self, input: &[f32], out: &mut Vec<f32>) {
        assert!(!self.drained, "Resampler::process after drain");
        self.append(Some(input), input.len());
        self.run(f64::INFINITY, out);
    }

    /// Append the remaining output for all input given so far, padding with silence. The stream then ends.
    pub fn drain(&mut self, out: &mut Vec<f32>) {
        assert!(!self.drained, "Resampler::drain called twice");
        let end = self.hist_len as f64;
        self.append(None, self.reach + 1);
        self.run(end, out);
        self.drained = true;
    }

    fn append(&mut self, samples: Option<&[f32]>, count: usize) {
        let needed = self.hist_len + count;
        if needed > self.hist.len() {
            self.hist.resize(needed.max(2 * self.hist.len()), 0.0);
        }
        match samples {
            Some(samples) => self.hist[self.hist_len..needed].copy_from_slice(samples),
            None => self.hist[self.hist_len..needed].fill(0.0),
        }
        self.hist_len = needed;
    }

    fn run(&mut self, limit: f64, out: &mut Vec<f32>) {
        let table = kernel_table();
        let in_rate = u64::from(self.in_rate);
        let out_rate = u64::from(self.out_rate);
        let len = self.hist_len;
        let reach = self.reach;
        loop {
            let base = (self.pos / out_rate) as usize;
            let centre = base as f64 + (self.pos % out_rate) as f64 / out_rate as f64;
            if base + reach >= len || centre >= limit {
                break;
            }
            let mut acc = 0.0f64;
            let mut weights = 0.0f64;
            for k in (base + 1 - reach)..=(base + reach) {
                let u = (centre - k as f64).abs() * self.table_per_sample;
                if u >= TABLE_END as f64 {
                    continue;
                }
                let i = u as usize;
                let w = table[i] + (u - i as f64) * (table[i + 1] - table[i]);
                acc += f64::from(self.hist[k]) * w;
                weights += w;
            }
            // Dividing by the sum of the weights gives exactly unity gain at DC for every phase.
            out.push((acc / weights) as f32);
            self.pos += in_rate;
        }
        let first_needed = (self.pos / out_rate) as usize;
        if first_needed > reach {
            let drop = first_needed - reach;
            self.hist.copy_within(drop..len, 0);
            self.hist_len = len - drop;
            self.pos -= drop as u64 * out_rate;
        }
    }
}

/// Float samples to PCM16 little-endian bytes, appended to `out`. Scales by 32768 and clips.
pub fn f32_to_pcm16le(samples: &[f32], out: &mut Vec<u8>) {
    out.reserve(samples.len() * 2);
    for &sample in samples {
        let value = (f64::from(sample) * 32768.0)
            .round()
            .clamp(-32768.0, 32767.0) as i16;
        out.extend_from_slice(&value.to_le_bytes());
    }
}

/// PCM16 little-endian bytes to float samples in [-1, 1), appended to `out`. None for an odd length.
pub fn pcm16le_to_f32(bytes: &[u8], out: &mut Vec<f32>) -> Option<()> {
    if !bytes.len().is_multiple_of(2) {
        return None;
    }
    out.reserve(bytes.len() / 2);
    out.extend(
        bytes
            .as_chunks::<2>()
            .0
            .iter()
            .map(|pair| f32::from(i16::from_le_bytes(*pair)) / 32768.0),
    );
    Some(())
}

/// Number of samples in `ms` milliseconds at `rate`, when that is a whole number.
pub fn chunk_samples(rate: u32, ms: u32) -> Option<usize> {
    let product = u64::from(rate) * u64::from(ms);
    (product % 1000 == 0 && product > 0).then_some((product / 1000) as usize)
}

/// Cuts a stream of samples into fixed-size chunks.
#[derive(Clone, Debug)]
pub struct Chunker {
    size: usize,
    buf: Vec<f32>,
}

impl Chunker {
    pub fn new(size: usize) -> Chunker {
        assert!(size > 0, "chunk size must be positive");
        Chunker {
            size,
            buf: Vec::with_capacity(size),
        }
    }

    pub fn size(&self) -> usize {
        self.size
    }

    /// Calls `emit` with every chunk these samples complete.
    pub fn push(&mut self, mut samples: &[f32], mut emit: impl FnMut(&[f32])) {
        while !samples.is_empty() {
            let take = (self.size - self.buf.len()).min(samples.len());
            self.buf.extend_from_slice(&samples[..take]);
            samples = &samples[take..];
            if self.buf.len() == self.size {
                emit(&self.buf);
                self.buf.clear();
            }
        }
    }
}

/// Root mean square level of samples, 0 for none.
pub fn rms(samples: &[f32]) -> f32 {
    if samples.is_empty() {
        return 0.0;
    }
    let sum: f64 = samples.iter().map(|&s| f64::from(s) * f64::from(s)).sum();
    (sum / samples.len() as f64).sqrt() as f32
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sine(rate: u32, freq: f64, n: usize) -> Vec<f32> {
        (0..n)
            .map(|i| {
                (2.0 * std::f64::consts::PI * freq * i as f64 / f64::from(rate)).sin() as f32 * 0.5
            })
            .collect()
    }

    fn resample_all(input: &[f32], from: u32, to: u32, block: usize) -> Vec<f32> {
        let mut r = Resampler::new(from, to).unwrap();
        let mut out = Vec::new();
        for chunk in input.chunks(block) {
            r.process(chunk, &mut out);
        }
        r.drain(&mut out);
        out
    }

    #[test]
    fn rates_are_checked() {
        assert!(Resampler::new(7_999, 48_000).is_err());
        assert!(Resampler::new(48_000, 192_001).is_err());
        assert!(Resampler::new(48_000, 24_000).is_ok());
    }

    #[test]
    fn output_length_matches_the_rate_ratio() {
        for (from, to) in [
            (48_000, 24_000),
            (24_000, 48_000),
            (44_100, 16_000),
            (48_000, 48_000),
        ] {
            let input = sine(from, 440.0, from as usize);
            let out = resample_all(&input, from, to, 128);
            let expected = to as i64;
            assert!(
                (out.len() as i64 - expected).abs() <= 1,
                "{from}->{to}: {} samples",
                out.len()
            );
        }
    }

    #[test]
    fn block_size_does_not_change_the_output() {
        let input = sine(48_000, 1000.0, 9_600);
        let a = resample_all(&input, 48_000, 24_000, 128);
        let b = resample_all(&input, 48_000, 24_000, 7);
        assert_eq!(a.len(), b.len());
        for (x, y) in a.iter().zip(&b) {
            assert!((x - y).abs() < 1e-6);
        }
    }

    #[test]
    fn dc_has_unity_gain() {
        let input = vec![0.25f32; 4_800];
        let out = resample_all(&input, 48_000, 16_000, 480);
        for &s in &out[200..out.len() - 200] {
            assert!((s - 0.25).abs() < 1e-5, "{s}");
        }
    }

    #[test]
    fn a_passband_tone_keeps_its_level_and_a_tone_above_nyquist_is_removed() {
        let pass = resample_all(&sine(48_000, 1000.0, 48_000), 48_000, 24_000, 480);
        let level = rms(&pass[2_000..pass.len() - 2_000]);
        assert!(
            (level - 0.5 / 2f32.sqrt()).abs() < 0.01,
            "passband rms {level}"
        );
        // 15 kHz is above the 12 kHz Nyquist frequency of 24 kHz: it must not alias into the output.
        let stop = resample_all(&sine(48_000, 15_000.0, 48_000), 48_000, 24_000, 480);
        let leak = rms(&stop[2_000..stop.len() - 2_000]);
        assert!(leak < 0.5 / 2f32.sqrt() * 1e-3, "stopband rms {leak}");
    }

    #[test]
    fn pcm16_round_trip_and_clipping() {
        let mut bytes = Vec::new();
        f32_to_pcm16le(&[0.0, 0.5, -0.5, 1.5, -1.5, -1.0], &mut bytes);
        assert_eq!(bytes.len(), 12);
        let mut back = Vec::new();
        pcm16le_to_f32(&bytes, &mut back).unwrap();
        assert_eq!(back, vec![0.0, 0.5, -0.5, 32767.0 / 32768.0, -1.0, -1.0]);
        assert!(pcm16le_to_f32(&[1, 2, 3], &mut back).is_none());
    }

    #[test]
    fn chunk_sizes() {
        assert_eq!(chunk_samples(24_000, 20), Some(480));
        assert_eq!(chunk_samples(16_000, 20), Some(320));
        assert_eq!(chunk_samples(44_100, 20), Some(882));
        assert_eq!(chunk_samples(22_050, 20), Some(441));
        assert_eq!(chunk_samples(11_025, 20), None);
    }

    #[test]
    fn chunker_emits_whole_chunks_only() {
        let mut chunker = Chunker::new(4);
        let mut seen = Vec::new();
        chunker.push(&[1.0, 2.0, 3.0], |c| seen.push(c.to_vec()));
        assert!(seen.is_empty());
        chunker.push(&[4.0, 5.0, 6.0, 7.0, 8.0, 9.0], |c| seen.push(c.to_vec()));
        assert_eq!(
            seen,
            vec![vec![1.0, 2.0, 3.0, 4.0], vec![5.0, 6.0, 7.0, 8.0]]
        );
    }
}
