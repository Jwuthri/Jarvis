//! Voice input and output through Apple's voice-processing I/O unit (kAudioUnitSubType_VoiceProcessingIO).
//!
//! Why this unit and not a WebRTC echo canceller: it is the system's own echo canceller, with noise
//! suppression and gain control, and the assistant's voice is played through the same unit. The canceller
//! therefore gets the exact samples sent to the speaker as its reference, on the device's own clock. A
//! separate library would need a copy of the playback and an estimate of the speaker-to-microphone
//! delay, and both drift whenever the device or its buffer size changes.
//!
//! Both sides run at DEVICE_RATE, mono, 32-bit float; the unit converts to and from the hardware rate.
//!
//! Known limits:
//! - The unit plays to the default output. It records from the microphone the user picked (by UID), or
//!   from the default input chosen when it starts when none is picked or the picked one is gone.
//!   Apple does not document what it does when the user picks another default device while it runs, so
//!   the app should close and reopen the device after such a change.
//! - While the unit runs, macOS lowers ("ducks") the sound of other apps. On macOS 14 and later this
//!   module asks for the lightest ducking; earlier versions keep the stronger default, reported through
//!   [`VoiceDevice::warnings`].
//! - The canceller's reference is what this unit plays. Sound from other apps is not part of it.
//! - Automatic gain control is off unless [`VoiceOptions::agc`] turns it on: it raises what is left of
//!   the echo with a quiet voice and makes its level wander. Both it and the bypass are set before the
//!   unit is prepared and read back afterwards.
//! - Without microphone access the unit delivers silence instead of failing, so [`VoiceDevice::open`]
//!   checks the permission first and fails with a clear message.
//! - Recording from a Bluetooth headset switches it to its lower-quality call profile, as it does for
//!   any app that uses the headset's microphone.

use std::ffi::c_void;
use std::mem::{ManuallyDrop, size_of};
use std::ptr::{self, NonNull};
use std::sync::atomic::{AtomicU32, AtomicU64, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use block2::RcBlock;
use coreaudio::audio_unit::audio_format::LinearPcmFlags;
use coreaudio::audio_unit::render_callback::Args;
use coreaudio::audio_unit::render_callback::data::NonInterleaved;
use coreaudio::audio_unit::{AudioUnit, Element, IOType, SampleFormat, Scope, StreamFormat};
use jarvis_core::echo_probe::{self, ProbeRow};
use jarvis_core::player::ResponsePlayer;
use objc2::rc::Retained;
use objc2::runtime::Bool;
use objc2_audio_toolbox::{
    AURenderCallbackStruct, AUVoiceIOOtherAudioDuckingConfiguration,
    AUVoiceIOOtherAudioDuckingLevel, AudioUnit as RawAudioUnit, AudioUnitRender,
    AudioUnitRenderActionFlags, kAUVoiceIOProperty_BypassVoiceProcessing,
    kAUVoiceIOProperty_OtherAudioDuckingConfiguration, kAUVoiceIOProperty_VoiceProcessingEnableAGC,
    kAudioOutputUnitProperty_CurrentDevice, kAudioOutputUnitProperty_EnableIO,
    kAudioOutputUnitProperty_SetInputCallback,
};
use objc2_av_foundation::{AVAuthorizationStatus, AVCaptureDevice, AVMediaType, AVMediaTypeAudio};
use objc2_core_audio::{
    AudioConvertHostTimeToNanos, AudioGetCurrentHostTime, AudioObjectGetPropertyData,
    AudioObjectGetPropertyDataSize, AudioObjectID, AudioObjectPropertyAddress,
    AudioObjectPropertyScope, AudioObjectPropertySelector, kAudioDevicePropertyDeviceUID,
    kAudioDevicePropertyLatency, kAudioDevicePropertyNominalSampleRate,
    kAudioDevicePropertySafetyOffset, kAudioDevicePropertyStreams,
    kAudioHardwarePropertyDefaultInputDevice, kAudioHardwarePropertyDefaultOutputDevice,
    kAudioHardwarePropertyDevices, kAudioObjectPropertyElementMain, kAudioObjectPropertyName,
    kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyScopeInput,
    kAudioObjectPropertyScopeOutput, kAudioObjectSystemObject, kAudioStreamPropertyLatency,
};
use objc2_core_audio_types::{AudioBuffer, AudioBufferList, AudioTimeStamp, AudioTimeStampFlags};
use objc2_foundation::NSString;

use super::super::{AudioPorts, DEVICE_RATE, InputDevice, PlatformError, VoiceOptions, choose};

/// Largest microphone buffer the capture callback takes in one call. Larger buffers are dropped and
/// counted in `mic_dropped`. Device buffers on macOS are a few hundred to a few thousand frames, so
/// this leaves room for rate conversion from slow devices.
const CAPTURE_FRAMES_MAX: usize = 16_384;
/// Upper bound for the reported output latency.
const MAX_LATENCY_US: u64 = 500_000;
/// How long `open` waits for the user to answer the microphone request.
const PERMISSION_WAIT: Duration = Duration::from_secs(120);

const MIC_DENIED: &str = "Microphone access is off for Jarvis. Turn it on in System Settings > Privacy & Security > Microphone, then press Start again.";

/// The default microphone and speaker, open through the voice-processing unit and running.
pub struct VoiceDevice {
    /// Dropped by hand in `Drop`, before the capture state it calls into is freed.
    unit: ManuallyDrop<AudioUnit>,
    /// Owned by this struct; only the unit's capture callback touches it while the unit exists.
    capture: NonNull<CaptureState>,
    warnings: Vec<String>,
}

// SAFETY: `capture` is used only by the unit's capture callback on the audio thread and freed in `Drop`
// after the unit is disposed; the owning thread never touches it otherwise. `AudioUnit` is Send.
unsafe impl Send for VoiceDevice {}

/// What the capture callback needs: the unit to pull the processed microphone audio from, a buffer
/// allocated up front, and the ring to the app.
struct CaptureState {
    unit: RawAudioUnit,
    samples: Vec<f32>,
    mic: rtrb::Producer<f32>,
    mic_dropped: Arc<AtomicU64>,
}

impl VoiceDevice {
    /// Opens the picked microphone (`mic_uid`; the default input when None or gone) and the default
    /// output through the voice-processing unit, set up with `options`, and starts it.
    /// Blocks while macOS asks the user for microphone access the first time (the caller runs it on a
    /// blocking thread).
    pub fn open(
        ports: AudioPorts,
        mic_uid: Option<&str>,
        options: VoiceOptions,
    ) -> Result<VoiceDevice, PlatformError> {
        ensure_microphone_access()?;
        let AudioPorts {
            mic,
            mic_dropped,
            player,
            render_missed,
            output_latency_us,
        } = ports;
        let mut warnings = Vec::new();

        let mut unit = AudioUnit::new_uninitialized(IOType::VoiceProcessingIO)
            .map_err(|err| unit_error("The voice unit could not be created", err))?;
        let enable = 1u32;
        unit.set_property(
            kAudioOutputUnitProperty_EnableIO,
            Scope::Input,
            Element::Input,
            Some(&enable),
        )
        .map_err(|err| unit_error("The voice unit could not turn on the microphone", err))?;
        unit.set_property(
            kAudioOutputUnitProperty_EnableIO,
            Scope::Output,
            Element::Output,
            Some(&enable),
        )
        .map_err(|err| unit_error("The voice unit could not turn on the speaker", err))?;

        // The picked microphone, set on the input element before the unit is prepared. Anything that
        // goes wrong leaves the unit on the default input, and the user is told.
        if let Some(uid) = mic_uid {
            let devices = input_devices().unwrap_or_default();
            let note = match choose(&devices, Some(uid)) {
                None => Some(
                    "The picked microphone is not connected, so Jarvis listens to the system default."
                        .to_string(),
                ),
                Some(device) => unit
                    .set_property(
                        kAudioOutputUnitProperty_CurrentDevice,
                        Scope::Global,
                        Element::Input,
                        Some(&device.id),
                    )
                    .err()
                    .map(|err| {
                        format!(
                            "macOS refused the microphone {} ({}), so Jarvis listens to the system default.",
                            device.name,
                            os_code(err)
                        )
                    }),
            };
            if let Some(note) = note {
                eprintln!("{note}");
                warnings.push(note);
            }
        }

        // Both sides at the same rate and format: what the microphone delivers to the app (output scope
        // of the input element) and what the app renders (input scope of the output element).
        let format = StreamFormat {
            sample_rate: f64::from(DEVICE_RATE),
            sample_format: SampleFormat::F32,
            flags: LinearPcmFlags::IS_FLOAT
                | LinearPcmFlags::IS_PACKED
                | LinearPcmFlags::IS_NON_INTERLEAVED,
            channels: 1,
        };
        unit.set_stream_format(format, Scope::Output, Element::Input)
            .map_err(|err| unit_error("The voice unit refused the microphone format", err))?;
        unit.set_stream_format(format, Scope::Input, Element::Output)
            .map_err(|err| unit_error("The voice unit refused the speaker format", err))?;

        let ducking = AUVoiceIOOtherAudioDuckingConfiguration {
            mEnableAdvancedDucking: 0,
            mDuckingLevel: AUVoiceIOOtherAudioDuckingLevel::Min,
        };
        if let Err(err) = unit.set_property(
            kAUVoiceIOProperty_OtherAudioDuckingConfiguration,
            Scope::Global,
            Element::Output,
            Some(&ducking),
        ) {
            warnings.push(format!(
                "Other apps' sound is turned down more than needed while Jarvis runs: macOS refused the lighter setting ({}). It needs macOS 14 or later.",
                os_code(err)
            ));
        }

        // Gain control and bypass, before the unit is prepared.
        for (property, value, what) in [
            (
                kAUVoiceIOProperty_VoiceProcessingEnableAGC,
                options.agc,
                "automatic gain control",
            ),
            (
                kAUVoiceIOProperty_BypassVoiceProcessing,
                options.bypass,
                "voice processing bypass",
            ),
        ] {
            unit.set_property(
                property,
                Scope::Global,
                Element::Input,
                Some(&u32::from(value)),
            )
            .map_err(|err| {
                unit_error(&format!("The voice unit refused the {what} setting"), err)
            })?;
        }

        let raw_unit: RawAudioUnit = *AsRef::<RawAudioUnit>::as_ref(&unit);
        let capture = Box::new(CaptureState {
            unit: raw_unit,
            samples: vec![0.0; CAPTURE_FRAMES_MAX],
            mic,
            mic_dropped,
        });
        // From here on `device` owns the unit and the capture state, so every early return cleans up.
        let mut device = VoiceDevice {
            unit: ManuallyDrop::new(unit),
            capture: NonNull::from(Box::leak(capture)),
            warnings,
        };

        let input_callback = AURenderCallbackStruct {
            inputProc: Some(capture_callback),
            inputProcRefCon: device.capture.as_ptr().cast(),
        };
        device
            .unit
            .set_property(
                kAudioOutputUnitProperty_SetInputCallback,
                Scope::Global,
                Element::Output,
                Some(&input_callback),
            )
            .map_err(|err| {
                unit_error(
                    "The voice unit could not attach the microphone callback",
                    err,
                )
            })?;

        let path_delay_us = Arc::new(AtomicU32::new(0));
        let render = speaker_callback(
            player,
            render_missed,
            Arc::clone(&output_latency_us),
            Arc::clone(&path_delay_us),
        );
        device.unit.set_render_callback(render).map_err(|err| {
            unit_error("The voice unit could not attach the speaker callback", err)
        })?;

        device
            .unit
            .initialize()
            .map_err(|err| unit_error("The voice unit could not be prepared", err))?;
        // The unit may change a client format while it prepares; the resampling rates assume these.
        for (scope, element, side) in [
            (Scope::Output, Element::Input, "microphone"),
            (Scope::Input, Element::Output, "speaker"),
        ] {
            let format = device
                .unit
                .stream_format(scope, element)
                .map_err(|err| unit_error("The voice unit's format could not be read", err))?;
            if format.sample_rate != f64::from(DEVICE_RATE)
                || format.channels != 1
                || format.sample_format != SampleFormat::F32
            {
                return Err(PlatformError(format!(
                    "The voice unit runs the {side} at {} Hz with {} channels instead of {DEVICE_RATE} Hz mono, so voice would sound wrong. Please report it with your audio devices.",
                    format.sample_rate, format.channels
                )));
            }
        }
        match output_path_delay_us() {
            Ok(us) => {
                path_delay_us.store(us, Ordering::Relaxed);
                output_latency_us.store(us, Ordering::Relaxed);
            }
            Err(what) => device.warnings.push(format!(
                "The speaker's own delay could not be read ({what}), so the playback position may run slightly ahead of what was heard."
            )),
        }

        device
            .unit
            .start()
            .map_err(|err| unit_error("The voice unit could not start", err))?;
        // Preparing or starting the unit may reset a setting; then the user is told what it runs with.
        for (property, wanted, what) in [
            (
                kAUVoiceIOProperty_VoiceProcessingEnableAGC,
                options.agc,
                "Automatic gain control",
            ),
            (
                kAUVoiceIOProperty_BypassVoiceProcessing,
                options.bypass,
                "Voice processing bypass",
            ),
        ] {
            match device
                .unit
                .get_property::<u32>(property, Scope::Global, Element::Input)
            {
                Ok(value) if (value != 0) == wanted => {}
                Ok(value) => device.warnings.push(format!(
                    "{what} is {} although Jarvis set it {}: macOS changed it.",
                    on_off(value != 0),
                    on_off(wanted)
                )),
                Err(err) => device
                    .warnings
                    .push(format!("{what} could not be read back ({}).", os_code(err))),
            }
        }

        Ok(device)
    }

    /// Problems that did not stop the device but change how it behaves, written for the user.
    pub fn warnings(&self) -> &[String] {
        &self.warnings
    }
}

impl Drop for VoiceDevice {
    fn drop(&mut self) {
        // Errors cannot be reported from here; the unit's own drop stops it again, uninitializes it,
        // frees the render callback and disposes of it.
        let _ = self.unit.stop();
        // SAFETY: the unit is dropped exactly once, here, and never used afterwards.
        unsafe { ManuallyDrop::drop(&mut self.unit) };
        // SAFETY: `capture` came from `Box::leak` in `open`, and the unit that called into it is disposed.
        drop(unsafe { Box::from_raw(self.capture.as_ptr()) });
    }
}

/// The speaker callback: plays the response player's samples and keeps `output_latency_us` current.
/// Allocates nothing, never blocks (the lock is only tried) and never panics.
fn speaker_callback(
    player: Arc<Mutex<ResponsePlayer>>,
    render_missed: Arc<AtomicU64>,
    output_latency_us: Arc<AtomicU32>,
    path_delay_us: Arc<AtomicU32>,
) -> impl FnMut(Args<NonInterleaved<f32>>) -> Result<(), ()> + 'static {
    move |args: Args<NonInterleaved<f32>>| {
        let Args {
            mut data,
            time_stamp,
            ..
        } = args;
        if let Some(out) = data.channels_mut().next() {
            match player.try_lock() {
                Ok(mut player) => player.render(out),
                Err(_) => {
                    out.fill(0.0);
                    render_missed.fetch_add(1, Ordering::Relaxed);
                }
            }
        }
        if (time_stamp.mFlags.0 & AudioTimeStampFlags::HostTimeValid.0) != 0 {
            // The timestamp says when this buffer reaches the hardware; the device and its stream add
            // their own delay after that.
            // SAFETY: reads the host clock; no preconditions.
            let now = unsafe { AudioGetCurrentHostTime() };
            // SAFETY: converts a host-time interval to nanoseconds; no preconditions.
            let ahead_ns =
                unsafe { AudioConvertHostTimeToNanos(time_stamp.mHostTime.saturating_sub(now)) };
            let total_us = ahead_ns / 1_000 + u64::from(path_delay_us.load(Ordering::Relaxed));
            output_latency_us.store(total_us.min(MAX_LATENCY_US) as u32, Ordering::Relaxed);
        }
        Ok(())
    }
}

/// The microphone callback: pulls the echo-cancelled samples from the unit into the preallocated buffer
/// and pushes them to the app. Allocates nothing, never blocks and never panics; samples it cannot
/// deliver are counted in `mic_dropped`.
///
/// # Safety
///
/// Called only by the voice unit, with `ref_con` pointing to the `CaptureState` registered in `open`,
/// which outlives the unit.
unsafe extern "C-unwind" fn capture_callback(
    ref_con: NonNull<c_void>,
    action_flags: NonNull<AudioUnitRenderActionFlags>,
    time_stamp: NonNull<AudioTimeStamp>,
    bus: u32,
    frames: u32,
    _data: *mut AudioBufferList,
) -> i32 {
    // SAFETY: `ref_con` is the CaptureState registered with this callback; it lives until the unit is
    // disposed and nothing else accesses it while the unit runs.
    let state = unsafe { ref_con.cast::<CaptureState>().as_mut() };
    let count = frames as usize;
    if count > state.samples.len() {
        state
            .mic_dropped
            .fetch_add(u64::from(frames), Ordering::Relaxed);
        return 0;
    }
    let mut list = AudioBufferList {
        mNumberBuffers: 1,
        mBuffers: [AudioBuffer {
            mNumberChannels: 1,
            mDataByteSize: (count * size_of::<f32>()) as u32,
            mData: state.samples.as_mut_ptr().cast(),
        }],
    };
    // SAFETY: the unit, flags and timestamp come from this callback's caller, and `list` points to a
    // buffer with room for `frames` mono float samples, the format set on the input element.
    let status = unsafe {
        AudioUnitRender(
            state.unit,
            action_flags.as_ptr(),
            time_stamp,
            bus,
            frames,
            NonNull::from(&mut list),
        )
    };
    if status != 0 {
        state
            .mic_dropped
            .fetch_add(u64::from(frames), Ordering::Relaxed);
        return 0;
    }
    let (_, rest) = state.mic.push_partial_slice(&state.samples[..count]);
    if !rest.is_empty() {
        state
            .mic_dropped
            .fetch_add(rest.len() as u64, Ordering::Relaxed);
    }
    0
}

/// Checks microphone access and asks the user when they have not decided yet. Waits for the answer.
fn ensure_microphone_access() -> Result<(), PlatformError> {
    // SAFETY: AVMediaTypeAudio is an immutable constant of AVFoundation.
    let media = unsafe { AVMediaTypeAudio }.ok_or_else(|| {
        PlatformError(
            "macOS did not provide the audio media type, so microphone access cannot be checked."
                .into(),
        )
    })?;
    // SAFETY: `media` is AVMediaTypeAudio, one of the two media types this method accepts.
    let status = unsafe { AVCaptureDevice::authorizationStatusForMediaType(media) };
    match status {
        AVAuthorizationStatus::Authorized => Ok(()),
        AVAuthorizationStatus::NotDetermined => request_microphone_access(media),
        AVAuthorizationStatus::Denied | AVAuthorizationStatus::Restricted => {
            Err(PlatformError(MIC_DENIED.into()))
        }
        other => Err(PlatformError(format!(
            "macOS reported an unknown microphone permission state ({}). Check System Settings > Privacy & Security > Microphone, then press Start again.",
            other.0
        ))),
    }
}

fn request_microphone_access(media: &AVMediaType) -> Result<(), PlatformError> {
    let (answer_tx, answer_rx) = mpsc::channel::<bool>();
    let handler: RcBlock<dyn Fn(Bool)> = RcBlock::new(move |granted: Bool| {
        // The receiver is gone only after the wait below timed out, and then nobody needs the answer.
        let _ = answer_tx.send(granted.as_bool());
    });
    // SAFETY: `media` is AVMediaTypeAudio, and the handler is a heap block that AVFoundation retains
    // until it calls it on a queue of its own.
    unsafe { AVCaptureDevice::requestAccessForMediaType_completionHandler(media, &handler) };
    match answer_rx.recv_timeout(PERMISSION_WAIT) {
        Ok(true) => Ok(()),
        Ok(false) => Err(PlatformError(MIC_DENIED.into())),
        Err(RecvTimeoutError::Timeout) => Err(PlatformError(
            "The microphone request was not answered within two minutes. Press Start again to answer it.".into(),
        )),
        Err(RecvTimeoutError::Disconnected) => Err(PlatformError(
            "macOS closed the microphone request without an answer. Press Start again.".into(),
        )),
    }
}

/// The delay of the default output device and its output stream, which comes after the time in the
/// render callback's timestamp. Read once at open; the error names what could not be read.
fn output_path_delay_us() -> Result<u32, String> {
    let device: AudioObjectID = object_value(
        kAudioObjectSystemObject as AudioObjectID,
        kAudioHardwarePropertyDefaultOutputDevice,
        kAudioObjectPropertyScopeGlobal,
    )
    .map_err(|status| format!("default speaker, code {status}"))?;
    let rate: f64 = object_value(
        device,
        kAudioDevicePropertyNominalSampleRate,
        kAudioObjectPropertyScopeGlobal,
    )
    .map_err(|status| format!("speaker sample rate, code {status}"))?;
    if rate.is_nan() || rate <= 0.0 {
        return Err("speaker sample rate, none reported".into());
    }
    let device_frames: u32 = object_value(
        device,
        kAudioDevicePropertyLatency,
        kAudioObjectPropertyScopeOutput,
    )
    .map_err(|status| format!("speaker latency, code {status}"))?;
    let safety_frames: u32 = object_value(
        device,
        kAudioDevicePropertySafetyOffset,
        kAudioObjectPropertyScopeOutput,
    )
    .map_err(|status| format!("speaker safety offset, code {status}"))?;
    let streams = object_ids(
        device,
        kAudioDevicePropertyStreams,
        kAudioObjectPropertyScopeOutput,
    )
    .map_err(|status| format!("speaker streams, code {status}"))?;
    let stream_frames: u32 = match streams.first() {
        Some(&stream) => object_value(
            stream,
            kAudioStreamPropertyLatency,
            kAudioObjectPropertyScopeGlobal,
        )
        .map_err(|status| format!("speaker stream latency, code {status}"))?,
        None => 0,
    };
    let frames = u64::from(device_frames) + u64::from(safety_frames) + u64::from(stream_frames);
    let us = (frames as f64 * 1_000_000.0 / rate).round();
    Ok(us.min(MAX_LATENCY_US as f64) as u32)
}

/// The devices with an input stream, with their names and which one is the default input.
pub fn input_devices() -> Result<Vec<InputDevice>, PlatformError> {
    let system = kAudioObjectSystemObject as AudioObjectID;
    let ids = object_ids(
        system,
        kAudioHardwarePropertyDevices,
        kAudioObjectPropertyScopeGlobal,
    )
    .map_err(|status| {
        PlatformError(format!(
            "The audio devices could not be listed (code {status})."
        ))
    })?;
    let default: AudioObjectID = object_value(
        system,
        kAudioHardwarePropertyDefaultInputDevice,
        kAudioObjectPropertyScopeGlobal,
    )
    .unwrap_or(0);
    Ok(ids
        .into_iter()
        .filter(|&id| {
            object_ids(
                id,
                kAudioDevicePropertyStreams,
                kAudioObjectPropertyScopeInput,
            )
            .is_ok_and(|streams| !streams.is_empty())
        })
        .filter_map(|id| {
            Some(InputDevice {
                id,
                uid: object_string(id, kAudioDevicePropertyDeviceUID)?,
                name: object_string(id, kAudioObjectPropertyName)?,
                is_default: id == default,
            })
        })
        .collect())
}

/// A string property of a Core Audio object (a CFString the caller owns).
fn object_string(object: AudioObjectID, selector: AudioObjectPropertySelector) -> Option<String> {
    let address = property_address(selector, kAudioObjectPropertyScopeGlobal);
    let mut value: *mut NSString = ptr::null_mut();
    let mut size = size_of::<*mut NSString>() as u32;
    // SAFETY: every pointer is valid for the call, and `value` has room for one CFStringRef.
    let status = unsafe {
        AudioObjectGetPropertyData(
            object,
            NonNull::from(&address),
            0,
            ptr::null(),
            NonNull::from(&mut size),
            NonNull::from(&mut value).cast(),
        )
    };
    if status != 0 {
        return None;
    }
    // SAFETY: Core Audio returns these strings retained (+1); CFString is toll-free bridged with
    // NSString, and `from_raw` takes over that reference.
    let string = unsafe { Retained::from_raw(value) }?;
    Some(string.to_string())
}

/// One fixed-size value of a Core Audio object property. Used only with u32 and f64, for which any
/// bytes are a valid value.
fn object_value<T: Copy + Default>(
    object: AudioObjectID,
    selector: AudioObjectPropertySelector,
    scope: AudioObjectPropertyScope,
) -> Result<T, i32> {
    let address = property_address(selector, scope);
    let mut value = T::default();
    let mut size = size_of::<T>() as u32;
    // SAFETY: every pointer is valid for the call, and `value` has room for `size` bytes of a plain number.
    let status = unsafe {
        AudioObjectGetPropertyData(
            object,
            NonNull::from(&address),
            0,
            ptr::null(),
            NonNull::from(&mut size),
            NonNull::from(&mut value).cast(),
        )
    };
    if status == 0 { Ok(value) } else { Err(status) }
}

/// A list of Core Audio objects held by a property (a device's streams, the system's devices).
fn object_ids(
    device: AudioObjectID,
    selector: AudioObjectPropertySelector,
    scope: AudioObjectPropertyScope,
) -> Result<Vec<AudioObjectID>, i32> {
    let address = property_address(selector, scope);
    let mut size = 0u32;
    // SAFETY: every pointer is valid for the call.
    let status = unsafe {
        AudioObjectGetPropertyDataSize(
            device,
            NonNull::from(&address),
            0,
            ptr::null(),
            NonNull::from(&mut size),
        )
    };
    if status != 0 {
        return Err(status);
    }
    let mut streams: Vec<AudioObjectID> = vec![0; size as usize / size_of::<AudioObjectID>()];
    if streams.is_empty() {
        return Ok(streams);
    }
    let mut size = (streams.len() * size_of::<AudioObjectID>()) as u32;
    // SAFETY: every pointer is valid for the call, and `streams` has room for `size` bytes of object IDs.
    let status = unsafe {
        AudioObjectGetPropertyData(
            device,
            NonNull::from(&address),
            0,
            ptr::null(),
            NonNull::from(&mut size),
            NonNull::from(streams.as_mut_slice()).cast(),
        )
    };
    if status != 0 {
        return Err(status);
    }
    streams.truncate(size as usize / size_of::<AudioObjectID>());
    Ok(streams)
}

fn property_address(
    selector: AudioObjectPropertySelector,
    scope: AudioObjectPropertyScope,
) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress {
        mSelector: selector,
        mScope: scope,
        mElement: kAudioObjectPropertyElementMain,
    }
}

fn on_off(on: bool) -> &'static str {
    if on { "on" } else { "off" }
}

/// "What failed (code N)." for a Core Audio failure.
fn unit_error(what: &str, err: coreaudio::Error) -> PlatformError {
    PlatformError(format!("{what} ({}).", os_code(err)))
}

/// The OSStatus behind a Core Audio error as "code N", or the error's text when it has no status.
fn os_code(err: coreaudio::Error) -> String {
    match err {
        coreaudio::Error::Unknown(status) => format!("code {status}"),
        coreaudio::Error::AudioFormat(inner) => format!("code {}", inner.as_os_status()),
        coreaudio::Error::Audio(_)
        | coreaudio::Error::AudioCodec(_)
        | coreaudio::Error::AudioUnit(_) => {
            format!("code {}", err.as_os_status())
        }
        other => other.to_string(),
    }
}

// ---- the echo probe (`jarvis --echo-probe`) ----

/// Length of the test sound.
const PROBE_CLIP_S: f32 = 3.0;
/// The voice unit settles this long after it starts before anything is measured.
const PROBE_SETTLE: Duration = Duration::from_millis(1_500);
const PROBE_ROOM: Duration = Duration::from_millis(1_000);
/// Recording goes on this long after the test sound, so a late echo is inside the recording.
const PROBE_TAIL_MS: u32 = 600;
/// The echo delay is searched up to this lag.
const PROBE_MAX_LAG_MS: u32 = 500;

/// Plays a test sound through the voice unit and measures what the microphone hears while nobody talks,
/// with voice processing bypassed and on, each with automatic gain control off and on. Audible; needs
/// microphone access. `mic` picks a microphone by a part of its name; None is the system default.
/// Returns the table to print.
pub fn echo_probe(mic: Option<&str>) -> Result<String, PlatformError> {
    let devices = input_devices()?;
    let picked = match mic {
        None => None,
        Some(part) => {
            let part_lower = part.to_lowercase();
            let device = devices
                .iter()
                .find(|device| device.name.to_lowercase().contains(&part_lower))
                .ok_or_else(|| {
                    let names: Vec<&str> = devices.iter().map(|d| d.name.as_str()).collect();
                    PlatformError(format!(
                        "No microphone's name contains \"{part}\". Connected: {}.",
                        names.join(", ")
                    ))
                })?;
            Some(device)
        }
    };
    let mic_name = match picked {
        Some(device) => device.name.clone(),
        None => devices.iter().find(|device| device.is_default).map_or_else(
            || "the system default".to_string(),
            |d| format!("{} (system default)", d.name),
        ),
    };
    let clip = echo_probe::test_clip(DEVICE_RATE, PROBE_CLIP_S);
    // The bypassed runs first: their clear echo gives the delay where the echo level is measured.
    let mut path_lag: Option<usize> = None;
    let mut rows = Vec::new();
    let mut notes = Vec::new();
    for (processing, agc) in [(false, false), (false, true), (true, false), (true, true)] {
        let options = VoiceOptions {
            agc,
            bypass: !processing,
        };
        let ProbeRun {
            room,
            recorded,
            warnings,
        } = probe_once(&clip, picked.map(|d| d.uid.as_str()), options)?;
        notes.extend(warnings);
        let lag = echo_probe::echo_delay_at(&clip, &recorded, DEVICE_RATE, PROBE_MAX_LAG_MS)
            .map_err(|err| PlatformError(err.to_string()))?;
        if !processing
            && let Some(lag) = lag.filter(|lag| lag.score >= echo_probe::MATCH_MIN)
            && path_lag.is_none()
        {
            path_lag = Some(lag.samples);
        }
        rows.push(ProbeRow {
            processing,
            agc,
            room_dbfs: echo_probe::dbfs(&room),
            echo_dbfs: echo_probe::echo_level(&recorded, clip.len(), path_lag),
            lag,
        });
    }
    let heading = format!(
        "Echo probe. Microphone: {mic_name}. Speaker: the system default output. Test sound: noise at {:.0} dBFS for {PROBE_CLIP_S:.0} s.",
        echo_probe::CLIP_DBFS
    );
    let mut text = echo_probe::table(&heading, &rows, DEVICE_RATE);
    notes.sort();
    notes.dedup();
    for note in notes {
        text.push_str(&format!("note: {note}\n"));
    }
    Ok(text)
}

/// What one probe run heard.
struct ProbeRun {
    /// The microphone with nothing playing.
    room: Vec<f32>,
    /// The microphone from the moment the test sound was handed to the player.
    recorded: Vec<f32>,
    warnings: Vec<String>,
}

/// One run: open the unit with `options`, let it settle, record the room, then play `clip` and record
/// until PROBE_TAIL_MS after it.
fn probe_once(
    clip: &[f32],
    mic_uid: Option<&str>,
    options: VoiceOptions,
) -> Result<ProbeRun, PlatformError> {
    let (producer, mut consumer) = rtrb::RingBuffer::new(DEVICE_RATE as usize * 10);
    let player = Arc::new(Mutex::new(ResponsePlayer::new(DEVICE_RATE, 0)));
    let ports = AudioPorts {
        mic: producer,
        mic_dropped: Arc::default(),
        player: Arc::clone(&player),
        render_missed: Arc::default(),
        output_latency_us: Arc::default(),
    };
    let device = VoiceDevice::open(ports, mic_uid, options)?;
    let mut take = |wait: Duration| -> Vec<f32> {
        std::thread::sleep(wait);
        let mut samples = Vec::new();
        if let Ok(chunk) = consumer.read_chunk(consumer.slots()) {
            let (first, second) = chunk.as_slices();
            samples.extend_from_slice(first);
            samples.extend_from_slice(second);
            chunk.commit_all();
        }
        samples
    };
    take(PROBE_SETTLE);
    let room = take(PROBE_ROOM);
    {
        let mut player = player
            .lock()
            .map_err(|_| PlatformError("the player lock broke".into()))?;
        let fail = |err: jarvis_core::player::PlayerError| PlatformError(err.0);
        player.begin(1).map_err(fail)?;
        player.write(1, clip).map_err(fail)?;
        player.end(1).map_err(fail)?;
    }
    let clip_ms = (clip.len() as u64 * 1000 / u64::from(DEVICE_RATE)) as u32;
    let recorded = take(Duration::from_millis(u64::from(clip_ms + PROBE_TAIL_MS)));
    let warnings = device.warnings().to_vec();
    drop(device);
    std::thread::sleep(Duration::from_millis(500));
    Ok(ProbeRun {
        room,
        recorded,
        warnings,
    })
}
