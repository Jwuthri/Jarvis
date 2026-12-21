//! Window and camera images: the change gate, the pacers, downscaling and encoding. The same rules
//! as web/capture.js and web/camera.js. Everything here is pure: the clock is passed in, and the
//! pixels come from a `PixelFrame` the operating-system capture code provides. Image bytes stay in
//! memory and are never logged.

use jarvis_protocol::Pace;

pub const GATE_INTERVAL_MS: u64 = 250;
pub const THUMB_WIDTH: usize = 32;
pub const THUMB_HEIGHT: usize = 18;
/// Mean absolute luma difference from the last sent frame, as a fraction of full scale, above which
/// the window counts as changed.
pub const CHANGE_THRESHOLD: f32 = 0.015;
/// Long edge of screen and camera frames. Every image costs the provider the same tokens whatever its
/// size, and 1024 px is the smallest long edge at which 14-16 px interface text is read reliably.
pub const LONG_EDGE: u32 = 1024;
pub const JPEG_QUALITY: u8 = 60;
/// The brain measures the gap between frames when the last piece arrives; 10 % above the minimum gap
/// absorbs queueing and network jitter.
pub const PACE_MARGIN: f64 = 1.1;
/// Snapshots keep the native resolution up to this long edge, as PNG, or JPEG when the PNG is too big.
pub const SNAPSHOT_LONG_EDGE: u32 = 3072;
pub const SNAPSHOT_PNG_MAX_BYTES: usize = 4 * 1024 * 1024;
pub const SNAPSHOT_JPEG_QUALITY: u8 = 90;
/// What the sender can upload within the brain's transfer window (x-binary kind 5) with room to spare.
pub const SNAPSHOT_MAX_BYTES: usize = 5_000_000;

/// One captured image in memory, BGRA with 8 bits per channel, from the operating system.
pub trait PixelFrame: Send + Sync {
    /// Width and height in pixels.
    fn size(&self) -> (u32, u32);
    /// Calls `read` once with the pixel rows and the number of bytes per row (at least 4 * width).
    fn with_bgra(&self, read: &mut dyn FnMut(&[u8], usize)) -> Result<(), String>;
}

/// Output size for a source: long edge at most `long_edge`, aspect kept, never upscaled.
pub fn scaled_size(width: u32, height: u32, long_edge: u32) -> (u32, u32) {
    assert!(width > 0 && height > 0, "source size must be positive");
    let scale = (f64::from(long_edge) / f64::from(width.max(height))).min(1.0);
    let w = (f64::from(width) * scale).round().max(1.0) as u32;
    let h = (f64::from(height) * scale).round().max(1.0) as u32;
    (w, h)
}

pub type Thumbnail = [f32; THUMB_WIDTH * THUMB_HEIGHT];

/// Rec. 601 luma (0..255) of a 32 x 18 thumbnail of BGRA pixels. Each cell is the mean of up to 8 x 8
/// samples spread over its area, so a 6K window costs a few thousand reads, not millions.
pub fn thumbnail_luma(bgra: &[u8], width: usize, height: usize, stride: usize) -> Thumbnail {
    assert!(
        width > 0
            && height > 0
            && stride >= width * 4
            && bgra.len() >= stride * (height - 1) + width * 4
    );
    let mut thumb = [0.0f32; THUMB_WIDTH * THUMB_HEIGHT];
    for ty in 0..THUMB_HEIGHT {
        let y0 = ty * height / THUMB_HEIGHT;
        let y1 = ((ty + 1) * height / THUMB_HEIGHT).max(y0 + 1);
        let ys = (y1 - y0).min(8);
        for tx in 0..THUMB_WIDTH {
            let x0 = tx * width / THUMB_WIDTH;
            let x1 = ((tx + 1) * width / THUMB_WIDTH).max(x0 + 1);
            let xs = (x1 - x0).min(8);
            let mut sum = 0.0f32;
            for sy in 0..ys {
                let y = y0 + (2 * sy + 1) * (y1 - y0) / (2 * ys);
                let row = &bgra[y * stride..];
                for sx in 0..xs {
                    let x = x0 + (2 * sx + 1) * (x1 - x0) / (2 * xs);
                    let p = &row[x * 4..x * 4 + 3];
                    sum +=
                        0.114 * f32::from(p[0]) + 0.587 * f32::from(p[1]) + 0.299 * f32::from(p[2]);
                }
            }
            thumb[ty * THUMB_WIDTH + tx] = sum / (ys * xs) as f32;
        }
    }
    thumb
}

/// Mean absolute difference of two thumbnails as a fraction of full scale (0..1).
pub fn luma_difference(a: &Thumbnail, b: &Thumbnail) -> f32 {
    let sum: f32 = a.iter().zip(b).map(|(x, y)| (x - y).abs()).sum();
    sum / (a.len() as f32 * 255.0)
}

/// Why a screen frame is sent.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SendReason {
    Start,
    Change,
    Heartbeat,
}

/// When to send a screen frame. Use: if `wants_thumbnail(now)`, make a thumbnail and ask
/// `reason(now, thumb)`; if a reason comes back, encode and queue the frame, then call `mark_sent`
/// with the time it was queued and the same thumbnail.
#[derive(Clone, Debug)]
pub struct FrameGate {
    fps: f64,
    heartbeat_ms: f64,
    last_sent_at: Option<u64>,
    last_thumb: Option<Box<Thumbnail>>,
    last_check_at: Option<u64>,
    forced: bool,
}

impl Default for FrameGate {
    fn default() -> FrameGate {
        // One forced frame when sharing starts.
        FrameGate {
            fps: 0.0,
            heartbeat_ms: f64::INFINITY,
            last_sent_at: None,
            last_thumb: None,
            last_check_at: None,
            forced: true,
        }
    }
}

impl FrameGate {
    /// Apply a pace. When frames resume after a pause, the next one is forced: the model may have
    /// missed what happened on screen meanwhile.
    pub fn set_pace(&mut self, pace: &Pace) {
        if self.fps == 0.0 && pace.screen_fps > 0.0 {
            self.forced = true;
        }
        self.fps = pace.screen_fps.max(0.0);
        self.heartbeat_ms = pace.heartbeat_s * 1000.0;
    }

    pub fn force(&mut self) {
        self.forced = true;
    }

    /// True when a thumbnail check is due: the pace allows a frame now and GATE_INTERVAL_MS passed since
    /// the last check. A true answer counts as a check.
    pub fn wants_thumbnail(&mut self, now_ms: u64) -> bool {
        if self.fps <= 0.0 {
            return false;
        }
        if let Some(sent) = self.last_sent_at
            && ((now_ms.saturating_sub(sent)) as f64) < PACE_MARGIN * 1000.0 / self.fps
        {
            return false;
        }
        if let Some(checked) = self.last_check_at
            && now_ms.saturating_sub(checked) < GATE_INTERVAL_MS
        {
            return false;
        }
        self.last_check_at = Some(now_ms);
        true
    }

    pub fn reason(&self, now_ms: u64, thumb: &Thumbnail) -> Option<SendReason> {
        if self.forced {
            return Some(SendReason::Start);
        }
        let last = self.last_thumb.as_deref()?;
        if luma_difference(thumb, last) > CHANGE_THRESHOLD {
            return Some(SendReason::Change);
        }
        let sent = self.last_sent_at?;
        (now_ms.saturating_sub(sent) as f64 >= self.heartbeat_ms).then_some(SendReason::Heartbeat)
    }

    pub fn mark_sent(&mut self, now_ms: u64, thumb: Thumbnail) {
        self.last_sent_at = Some(now_ms);
        self.last_thumb = Some(Box::new(thumb));
        self.forced = false;
    }
}

/// When to send a camera frame: at most one per 1/camera_fps (with the margin), none at 0. A camera
/// image changes with every frame (noise, light), so there is no change gate.
#[derive(Clone, Debug, Default)]
pub struct CameraPacer {
    fps: f64,
    last_sent_at: Option<u64>,
}

impl CameraPacer {
    pub fn set_pace(&mut self, pace: &Pace) {
        self.fps = pace.camera_fps.max(0.0);
    }

    pub fn due(&self, now_ms: u64) -> bool {
        if self.fps <= 0.0 {
            return false;
        }
        match self.last_sent_at {
            None => true,
            Some(sent) => now_ms.saturating_sub(sent) as f64 >= PACE_MARGIN * 1000.0 / self.fps,
        }
    }

    pub fn mark_sent(&mut self, now_ms: u64) {
        self.last_sent_at = Some(now_ms);
    }
}

/// The frame id after `id`: a u16 that wraps.
pub fn next_frame_id(id: u16) -> u16 {
    id.wrapping_add(1)
}

/// Scale BGRA pixels to `out_w` x `out_h` by averaging each output pixel's source area (a box filter,
/// which does not alias text the way point sampling does). Returns tightly packed BGRA.
pub fn downscale_bgra(
    src: &[u8],
    width: usize,
    height: usize,
    stride: usize,
    out_w: usize,
    out_h: usize,
) -> Vec<u8> {
    assert!(out_w > 0 && out_h > 0 && out_w <= width && out_h <= height && stride >= width * 4);
    let mut out = vec![0u8; out_w * out_h * 4];
    if out_w == width && out_h == height {
        for y in 0..height {
            out[y * width * 4..(y + 1) * width * 4]
                .copy_from_slice(&src[y * stride..y * stride + width * 4]);
        }
        return out;
    }
    let mut sums = vec![0u32; out_w * 4];
    for oy in 0..out_h {
        let y0 = oy * height / out_h;
        let y1 = ((oy + 1) * height / out_h).max(y0 + 1);
        sums.fill(0);
        let mut counts_x = 0usize;
        for y in y0..y1 {
            let row = &src[y * stride..y * stride + width * 4];
            for ox in 0..out_w {
                let x0 = ox * width / out_w;
                let x1 = ((ox + 1) * width / out_w).max(x0 + 1);
                let cell = &mut sums[ox * 4..ox * 4 + 4];
                for px in row[x0 * 4..x1 * 4].as_chunks::<4>().0 {
                    cell[0] += u32::from(px[0]);
                    cell[1] += u32::from(px[1]);
                    cell[2] += u32::from(px[2]);
                }
            }
            counts_x += 1;
        }
        let row_out = &mut out[oy * out_w * 4..(oy + 1) * out_w * 4];
        for ox in 0..out_w {
            let x0 = ox * width / out_w;
            let x1 = ((ox + 1) * width / out_w).max(x0 + 1);
            let n = ((x1 - x0) * counts_x) as u32;
            for c in 0..3 {
                row_out[ox * 4 + c] = ((sums[ox * 4 + c] + n / 2) / n) as u8;
            }
            row_out[ox * 4 + 3] = 255;
        }
    }
    out
}

/// JPEG of tightly packed BGRA pixels.
pub fn encode_jpeg(bgra: &[u8], width: u32, height: u32, quality: u8) -> Result<Vec<u8>, String> {
    let (w, h) = (
        u16::try_from(width).map_err(|_| "image too wide for JPEG")?,
        u16::try_from(height).map_err(|_| "image too tall for JPEG")?,
    );
    let mut out = Vec::new();
    jpeg_encoder::Encoder::new(&mut out, quality)
        .encode(bgra, w, h, jpeg_encoder::ColorType::Bgra)
        .map_err(|err| format!("JPEG encoding failed: {err}"))?;
    Ok(out)
}

/// PNG (RGB, 8 bits) of tightly packed BGRA pixels.
pub fn encode_png(bgra: &[u8], width: u32, height: u32) -> Result<Vec<u8>, String> {
    let rgb: Vec<u8> = bgra
        .as_chunks::<4>()
        .0
        .iter()
        .flat_map(|p| [p[2], p[1], p[0]])
        .collect();
    let mut out = Vec::new();
    let mut encoder = png::Encoder::new(&mut out, width, height);
    encoder.set_color(png::ColorType::Rgb);
    encoder.set_depth(png::BitDepth::Eight);
    encoder.set_compression(png::Compression::Fast);
    let mut writer = encoder
        .write_header()
        .map_err(|err| format!("PNG encoding failed: {err}"))?;
    writer
        .write_image_data(&rgb)
        .map_err(|err| format!("PNG encoding failed: {err}"))?;
    writer
        .finish()
        .map_err(|err| format!("PNG encoding failed: {err}"))?;
    Ok(out)
}

/// A frame for the brain: long edge at most LONG_EDGE, JPEG.
pub fn frame_jpeg(frame: &dyn PixelFrame) -> Result<Vec<u8>, String> {
    let (width, height) = frame.size();
    if width == 0 || height == 0 {
        return Err("the frame is empty".into());
    }
    let (w, h) = scaled_size(width, height, LONG_EDGE);
    let mut result = Err("the frame had no pixels".to_string());
    frame.with_bgra(&mut |bytes, stride| {
        let small = downscale_bgra(
            bytes,
            width as usize,
            height as usize,
            stride,
            w as usize,
            h as usize,
        );
        result = encode_jpeg(&small, w, h, JPEG_QUALITY);
    })?;
    result
}

/// The thumbnail of a frame, for the change gate.
pub fn frame_thumbnail(frame: &dyn PixelFrame) -> Result<Thumbnail, String> {
    let (width, height) = frame.size();
    if width == 0 || height == 0 {
        return Err("the frame is empty".into());
    }
    let mut thumb = None;
    frame.with_bgra(&mut |bytes, stride| {
        thumb = Some(thumbnail_luma(
            bytes,
            width as usize,
            height as usize,
            stride,
        ))
    })?;
    thumb.ok_or_else(|| "the frame had no pixels".into())
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ImageType {
    Png,
    Jpeg,
}

/// The image type from the leading magic bytes.
pub fn image_type(bytes: &[u8]) -> Option<ImageType> {
    if bytes.starts_with(&[0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]) {
        Some(ImageType::Png)
    } else if bytes.starts_with(&[0xff, 0xd8, 0xff]) {
        Some(ImageType::Jpeg)
    } else {
        None
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Snapshot {
    pub kind: ImageType,
    pub bytes: Vec<u8>,
    pub width: u32,
    pub height: u32,
}

/// A snapshot for look_closely: native resolution up to SNAPSHOT_LONG_EDGE, PNG first, JPEG at
/// SNAPSHOT_JPEG_QUALITY when the PNG is over SNAPSHOT_PNG_MAX_BYTES. The error text is short and plain,
/// because the voice model may say it.
pub fn snapshot(frame: &dyn PixelFrame) -> Result<Snapshot, String> {
    let (width, height) = frame.size();
    if width == 0 || height == 0 {
        return Err("the shared window has not sent a picture yet".into());
    }
    let (w, h) = scaled_size(width, height, SNAPSHOT_LONG_EDGE);
    let mut pixels = None;
    frame.with_bgra(&mut |bytes, stride| {
        pixels = Some(downscale_bgra(
            bytes,
            width as usize,
            height as usize,
            stride,
            w as usize,
            h as usize,
        ));
    })?;
    let pixels = pixels.ok_or("the shared window had no pixels")?;
    encode_snapshot(&pixels, w, h, encode_png, encode_jpeg)
}

/// The encoding policy of `snapshot`, with the encoders passed in so it can be tested.
pub fn encode_snapshot(
    pixels: &[u8],
    width: u32,
    height: u32,
    png: impl Fn(&[u8], u32, u32) -> Result<Vec<u8>, String>,
    jpeg: impl Fn(&[u8], u32, u32, u8) -> Result<Vec<u8>, String>,
) -> Result<Snapshot, String> {
    let mut kind = ImageType::Png;
    let mut bytes = png(pixels, width, height)?;
    if bytes.len() > SNAPSHOT_PNG_MAX_BYTES {
        kind = ImageType::Jpeg;
        bytes = jpeg(pixels, width, height, SNAPSHOT_JPEG_QUALITY)?;
    }
    if bytes.len() > SNAPSHOT_MAX_BYTES {
        return Err(format!(
            "the snapshot is too large to send ({} bytes)",
            bytes.len()
        ));
    }
    Ok(Snapshot {
        kind,
        bytes,
        width,
        height,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Solid {
        width: u32,
        height: u32,
        stride: usize,
        pixels: Vec<u8>,
    }

    impl Solid {
        fn new(width: u32, height: u32, bgra: [u8; 4]) -> Solid {
            let stride = width as usize * 4 + 16; // rows padded, as CoreVideo buffers often are
            let mut pixels = vec![0u8; stride * height as usize];
            for y in 0..height as usize {
                for x in 0..width as usize {
                    pixels[y * stride + x * 4..y * stride + x * 4 + 4].copy_from_slice(&bgra);
                }
            }
            Solid {
                width,
                height,
                stride,
                pixels,
            }
        }
    }

    impl PixelFrame for Solid {
        fn size(&self) -> (u32, u32) {
            (self.width, self.height)
        }

        fn with_bgra(&self, read: &mut dyn FnMut(&[u8], usize)) -> Result<(), String> {
            read(&self.pixels, self.stride);
            Ok(())
        }
    }

    fn pace(screen: f64, camera: f64) -> Pace {
        Pace {
            screen_fps: screen,
            camera_fps: camera,
            heartbeat_s: 30.0,
        }
    }

    #[test]
    fn scaled_size_keeps_aspect_and_never_upscales() {
        assert_eq!(scaled_size(3024, 1964, LONG_EDGE), (1024, 665));
        assert_eq!(scaled_size(1964, 3024, LONG_EDGE), (665, 1024));
        assert_eq!(scaled_size(800, 600, LONG_EDGE), (800, 600));
        assert_eq!(scaled_size(10_000, 1, LONG_EDGE), (1024, 1));
    }

    #[test]
    fn thumbnail_of_a_solid_frame_is_its_luma() {
        let frame = Solid::new(640, 360, [255, 0, 0, 255]); // pure blue in BGRA
        let thumb = frame_thumbnail(&frame).unwrap();
        assert!(thumb.iter().all(|&l| (l - 0.114 * 255.0).abs() < 0.01));
    }

    #[test]
    fn thumbnail_works_for_frames_smaller_than_the_grid() {
        let frame = Solid::new(5, 3, [0, 0, 255, 255]);
        let thumb = frame_thumbnail(&frame).unwrap();
        assert!(thumb.iter().all(|&l| (l - 0.299 * 255.0).abs() < 0.01));
    }

    #[test]
    fn luma_difference_is_a_fraction_of_full_scale() {
        let black = [0.0f32; THUMB_WIDTH * THUMB_HEIGHT];
        let white = [255.0f32; THUMB_WIDTH * THUMB_HEIGHT];
        assert_eq!(luma_difference(&black, &black), 0.0);
        assert!((luma_difference(&black, &white) - 1.0).abs() < 1e-6);
    }

    #[test]
    fn gate_forces_the_first_frame_then_sends_on_change_and_heartbeat() {
        let mut gate = FrameGate::default();
        let still = [100.0f32; THUMB_WIDTH * THUMB_HEIGHT];
        assert!(!gate.wants_thumbnail(0), "no frames at fps 0");
        gate.set_pace(&pace(1.0, 0.0));
        assert!(gate.wants_thumbnail(0));
        assert_eq!(gate.reason(0, &still), Some(SendReason::Start));
        gate.mark_sent(0, still);
        assert!(
            !gate.wants_thumbnail(1_000),
            "within 1.1 s of the last frame"
        );
        assert!(gate.wants_thumbnail(1_100));
        assert_eq!(gate.reason(1_100, &still), None);
        assert!(
            !gate.wants_thumbnail(1_200),
            "within 250 ms of the last check"
        );
        let mut changed = still;
        changed[..60].fill(255.0);
        assert!(gate.wants_thumbnail(1_350));
        assert_eq!(gate.reason(1_350, &changed), Some(SendReason::Change));
        gate.mark_sent(1_350, changed);
        assert!(gate.wants_thumbnail(31_350));
        assert_eq!(gate.reason(31_350, &changed), Some(SendReason::Heartbeat));
    }

    #[test]
    fn gate_forces_a_frame_when_the_pace_resumes() {
        let mut gate = FrameGate::default();
        let still = [0.0f32; THUMB_WIDTH * THUMB_HEIGHT];
        gate.set_pace(&pace(1.0, 0.0));
        gate.mark_sent(0, still);
        gate.set_pace(&pace(0.0, 0.0));
        assert!(!gate.wants_thumbnail(5_000));
        gate.set_pace(&pace(0.5, 0.0));
        assert!(gate.wants_thumbnail(5_000));
        assert_eq!(gate.reason(5_000, &still), Some(SendReason::Start));
    }

    #[test]
    fn camera_pacer_respects_the_rate_with_margin() {
        let mut pacer = CameraPacer::default();
        assert!(!pacer.due(0));
        pacer.set_pace(&pace(0.67, 0.5));
        assert!(pacer.due(0));
        pacer.mark_sent(0);
        assert!(!pacer.due(2_100));
        assert!(pacer.due(2_200));
    }

    #[test]
    fn downscale_averages_areas_and_skips_row_padding() {
        // 4 x 2 source: left half black, right half white; to 2 x 1.
        let stride = 4 * 4 + 8;
        let mut src = vec![7u8; stride * 2];
        for y in 0..2 {
            for x in 0..4 {
                let v = if x < 2 { 0 } else { 255 };
                src[y * stride + x * 4..y * stride + x * 4 + 4].copy_from_slice(&[v, v, v, 255]);
            }
        }
        let out = downscale_bgra(&src, 4, 2, stride, 2, 1);
        assert_eq!(out, vec![0, 0, 0, 255, 255, 255, 255, 255]);
        let same = downscale_bgra(&src, 4, 2, stride, 4, 2);
        assert_eq!(same.len(), 32);
        assert_eq!(&same[12..16], &[255, 255, 255, 255]);
    }

    #[test]
    fn frames_are_jpeg_at_the_long_edge() {
        let frame = Solid::new(2048, 1024, [10, 20, 30, 255]);
        let jpeg = frame_jpeg(&frame).unwrap();
        assert_eq!(image_type(&jpeg), Some(ImageType::Jpeg));
    }

    #[test]
    fn snapshots_are_png_when_small_enough() {
        let frame = Solid::new(1200, 800, [10, 20, 30, 255]);
        let shot = snapshot(&frame).unwrap();
        assert_eq!(shot.kind, ImageType::Png);
        assert_eq!((shot.width, shot.height), (1200, 800));
        assert_eq!(image_type(&shot.bytes), Some(ImageType::Png));
    }

    #[test]
    fn snapshot_policy_falls_back_to_jpeg_then_refuses() {
        let big = |_: &[u8], _: u32, _: u32| Ok(vec![0u8; SNAPSHOT_PNG_MAX_BYTES + 1]);
        let small_jpeg = |_: &[u8], _: u32, _: u32, q: u8| {
            assert_eq!(q, SNAPSHOT_JPEG_QUALITY);
            Ok(vec![0xff, 0xd8, 0xff])
        };
        let shot = encode_snapshot(&[], 1, 1, big, small_jpeg).unwrap();
        assert_eq!(shot.kind, ImageType::Jpeg);
        let huge_jpeg = |_: &[u8], _: u32, _: u32, _: u8| Ok(vec![0u8; SNAPSHOT_MAX_BYTES + 1]);
        assert!(
            encode_snapshot(&[], 1, 1, big, huge_jpeg)
                .unwrap_err()
                .contains("too large")
        );
    }

    #[test]
    fn image_type_reads_magic_bytes() {
        assert_eq!(
            image_type(&[0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0]),
            Some(ImageType::Png)
        );
        assert_eq!(image_type(&[0xff, 0xd8, 0xff, 0xe0]), Some(ImageType::Jpeg));
        assert_eq!(image_type(&[0xff, 0xd8]), None);
    }
}
