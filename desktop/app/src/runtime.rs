//! The core task: it owns the brain process, the link, the voice device, the shared window and the
//! camera, feeds every event into the state model, carries out the model's effects, and sends the view
//! to the window. Audio and images never pass through the web view.

use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use jarvis_core::brain::{BrainEvent, BrainProcess, BrainSpec, Ready};
use jarvis_core::keys::{self, Provider};
use jarvis_core::link::{self, LinkConfig, LinkEvent, LinkHandle};
use jarvis_core::player::{PlayerEvent, ResponsePlayer};
use jarvis_core::sender::{FrameOut, Sender};
use jarvis_core::state::{Effect, MediaEvent, Model, UserAction};
use jarvis_core::vision::{self, CameraPacer, FrameGate, PixelFrame, Snapshot, Thumbnail};
use jarvis_core::voice::{MicPipeline, PREBUFFER_MS, VoiceNote, VoiceRouter};
use jarvis_protocol::frame::Kind;
use jarvis_protocol::{BrainMessage, ClientMessage, SnapshotFailReason};
use tokio::sync::{mpsc, oneshot};

use crate::config::{self, ControlChoice, EchoChoice};
use crate::platform::{
    self, AudioPorts, CameraEvent, DEVICE_RATE, FrameSlot, PlatformError, ShareEvent, Sink,
    VoiceOptions,
};

/// The mic rates this app can send; the brain picks one.
const MIC_RATES: [u32; 2] = [16_000, 24_000];
const TICK: Duration = Duration::from_millis(20);
/// The view is checked this often even without events (timers, the mic light).
const VIEW_EVERY: Duration = Duration::from_millis(250);
const CAMERA_PREVIEW_EVERY: Duration = Duration::from_millis(500);
const CAMERA_PREVIEW_EDGE: u32 = 320;
/// Two seconds of microphone samples between the audio thread and this task.
const MIC_RING: usize = DEVICE_RATE as usize * 2;
/// The brain is restarted by itself at most this many times in RESTART_WINDOW; then the user decides.
const AUTO_RESTARTS: usize = 3;
const RESTART_WINDOW: Duration = Duration::from_secs(300);
/// Why the echo and control choices are refused while a control job waits or runs.
const CONTROL_BUSY: &str = "A mouse-and-keyboard job is waiting or running, and changing this restarts the brain, which would end it in the middle of an action. Stop the job first.";

/// Where the core sends what the window shows.
pub trait Window: Send + 'static {
    fn view(&self, json: String);
    fn camera_preview(&self, jpeg: Option<Vec<u8>>);
}

pub enum CoreEvent {
    User(UserAction),
    /// The window loaded: send it the current view.
    ViewWanted,
    /// The user saved or removed a key; the brain uses it from its next start.
    KeyChanged {
        provider: Provider,
        stored: bool,
    },
    Notice(String),
    Shutdown(oneshot::Sender<()>),
    Link {
        generation: u64,
        event: LinkEvent,
    },
    Brain {
        generation: u64,
        event: BrainEvent,
    },
    BrainStarted {
        generation: u64,
        result: Result<(BrainProcess, Ready), String>,
        stored: HashSet<Provider>,
        /// Keys the Keychain did not give; the brain started without them.
        key_problems: Vec<String>,
    },
    /// The brain stopped for a restart the user asked for.
    BrainStopped,
    /// The user picked another microphone (saved in the config folder): reopen the device if it runs.
    MicChanged,
    /// The user picked how Jarvis handles its own echo: save it and restart the brain with it.
    SetEcho {
        choice: EchoChoice,
        done: oneshot::Sender<Result<(), String>>,
    },
    /// The user picked whether Jarvis may use the mouse and keyboard: save it and restart the brain,
    /// unless a control job waits or runs (the restart would end it).
    SetControl {
        choice: ControlChoice,
        done: oneshot::Sender<Result<(), String>>,
    },
    AudioOpened {
        generation: u64,
        result: Result<Audio, PlatformError>,
    },
    /// `source` is the number given to the pick or open the event belongs to.
    Share {
        source: u64,
        event: ShareEvent,
    },
    Camera {
        source: u64,
        event: CameraEvent,
    },
    FrameEncoded {
        kind: Kind,
        source: u64,
        frame_id: u16,
        thumb: Option<Box<Thumbnail>>,
        jpeg: Result<Vec<u8>, String>,
    },
    SnapshotEncoded {
        id: u16,
        result: Result<Snapshot, String>,
    },
    PreviewEncoded {
        source: u64,
        jpeg: Result<Vec<u8>, String>,
    },
}

pub type CoreSender = mpsc::UnboundedSender<CoreEvent>;

/// The open voice device with the app's ends of its ports.
pub struct Audio {
    device: platform::audio::VoiceDevice,
    mic: rtrb::Consumer<f32>,
    latency_us: Arc<AtomicU32>,
}

struct Capture {
    /// Changes with every new share or camera, so late results of an old one are recognised.
    source: u64,
    frames: FrameSlot,
    _handle: Box<dyn Send>,
    encoding: bool,
    frame_id: u16,
}

struct Pending {
    socket: u64,
    share: u64,
}

struct LinkOut<'a>(&'a LinkHandle);

impl FrameOut for LinkOut<'_> {
    fn queued_bytes(&self) -> usize {
        self.0.queued_bytes()
    }

    fn send_frame(&mut self, frame: Vec<u8>) {
        self.0.send_frame(frame);
    }
}

pub struct Core<W: Window> {
    window: W,
    tx: CoreSender,
    /// The app's configuration and log folders.
    dirs: Result<(PathBuf, PathBuf), String>,
    starting_brain: Option<tokio::task::JoinHandle<()>>,
    restarting: bool,
    clock: Instant,
    model: Model,
    brain: Option<BrainProcess>,
    ready: Option<Ready>,
    brain_generation: u64,
    restarts: Vec<Instant>,
    link: Option<LinkHandle>,
    link_generation: u64,
    socket: u64,
    audio: Option<Audio>,
    player: Arc<Mutex<ResponsePlayer>>,
    mic_dropped: Arc<AtomicU64>,
    render_missed: Arc<AtomicU64>,
    router: VoiceRouter,
    mic: Option<MicPipeline>,
    sender: Sender,
    share: Option<Capture>,
    camera: Option<Capture>,
    sources: u64,
    gate: FrameGate,
    pacer: CameraPacer,
    pending: HashMap<u16, Pending>,
    player_events: Vec<PlayerEvent>,
    last_view: String,
    dirty: bool,
    last_preview: Instant,
    stored_keys: HashSet<Provider>,
    audio_generation: u64,
    audio_opening: Option<u64>,
    /// The device being opened replaces a running one (another microphone was picked), so the state
    /// model is not told that audio started again.
    audio_swap: bool,
    /// Jarvis's own cursor, or why this system cannot draw it.
    overlay: Result<platform::overlay::Overlay, PlatformError>,
    /// The user was told once that the cursor cannot be drawn here.
    overlay_told: bool,
}

impl<W: Window> Core<W> {
    pub fn new(window: W, tx: CoreSender, dirs: Result<(PathBuf, PathBuf), String>) -> Core<W> {
        Core {
            window,
            tx,
            dirs,
            starting_brain: None,
            restarting: false,
            clock: Instant::now(),
            model: Model::default(),
            brain: None,
            ready: None,
            brain_generation: 0,
            restarts: Vec::new(),
            link: None,
            link_generation: 0,
            socket: 0,
            audio: None,
            player: Arc::new(Mutex::new(ResponsePlayer::new(DEVICE_RATE, PREBUFFER_MS))),
            mic_dropped: Arc::new(AtomicU64::new(0)),
            render_missed: Arc::new(AtomicU64::new(0)),
            router: VoiceRouter::new(DEVICE_RATE),
            mic: None,
            sender: Sender::default(),
            share: None,
            camera: None,
            sources: 0,
            gate: FrameGate::default(),
            pacer: CameraPacer::default(),
            pending: HashMap::new(),
            player_events: Vec::new(),
            last_view: String::new(),
            dirty: true,
            last_preview: Instant::now(),
            stored_keys: HashSet::new(),
            audio_generation: 0,
            audio_opening: None,
            audio_swap: false,
            overlay: platform::overlay::Overlay::new(),
            overlay_told: false,
        }
    }

    fn now(&self) -> u64 {
        self.clock.elapsed().as_millis() as u64
    }

    /// Run until Shutdown.
    pub async fn run(mut self, mut rx: mpsc::UnboundedReceiver<CoreEvent>) {
        self.model.on_media(MediaEvent::DeviceRate(DEVICE_RATE), 0);
        self.start_brain();
        let mut tick = tokio::time::interval(TICK);
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        let mut view_tick = tokio::time::interval(VIEW_EVERY);
        loop {
            tokio::select! {
                event = rx.recv() => {
                    let Some(event) = event else { return };
                    if let CoreEvent::Shutdown(done) = event {
                        self.shutdown().await;
                        // A brain that finished starting while the app quit is stopped too.
                        rx.close();
                        while let Some(event) = rx.recv().await {
                            if let CoreEvent::BrainStarted { result: Ok((brain, _)), .. } = event {
                                brain.stop().await;
                            }
                        }
                        let _ = done.send(());
                        return;
                    }
                    self.on_event(event);
                    self.dirty = true;
                }
                _ = tick.tick() => self.media_tick(),
                _ = view_tick.tick() => {
                    let now = self.now();
                    self.model.tick(now);
                    self.player_stats();
                    self.dirty = true;
                }
            }
            self.apply_effects();
            if self.dirty {
                self.dirty = false;
                self.emit_view();
            }
        }
    }

    fn emit_view(&mut self) {
        let view = self.model.view(self.now());
        let json = serde_json::to_string(&view).expect("the view serialises");
        if json != self.last_view {
            self.last_view = json.clone();
            self.window.view(json);
        }
    }

    fn media(&mut self, event: MediaEvent) {
        let now = self.now();
        self.model.on_media(event, now);
    }

    // ---- events ----

    fn on_event(&mut self, event: CoreEvent) {
        let now = self.now();
        match event {
            CoreEvent::User(action) => self.model.on_user(action, now),
            CoreEvent::ViewWanted => {
                self.last_view.clear();
            }
            CoreEvent::KeyChanged { provider, stored } => {
                if stored {
                    self.stored_keys.insert(provider);
                } else {
                    self.stored_keys.remove(&provider);
                }
                self.publish_keys();
                let verb = if stored { "Saved" } else { "Removed" };
                self.media(MediaEvent::SystemLine(format!(
                    "{verb} the {} key. Click Restart brain to use the change.",
                    provider.label()
                )));
            }
            CoreEvent::Notice(text) => self.media(MediaEvent::Notice(text)),
            CoreEvent::Shutdown(_) => unreachable!("handled in run"),
            CoreEvent::Link { generation, event } if generation == self.link_generation => {
                self.on_link(event)
            }
            CoreEvent::Link { .. } => {}
            CoreEvent::Brain {
                generation,
                event: BrainEvent::Exited { status, tail },
            } if generation == self.brain_generation => self.on_brain_exit(status, tail),
            CoreEvent::Brain { .. } => {}
            CoreEvent::BrainStarted {
                generation,
                result,
                stored,
                key_problems,
            } => {
                if !key_problems.is_empty() {
                    self.media(MediaEvent::Notice(format!(
                        "These keys could not be read from the Keychain, so the brain started without them: {}",
                        key_problems.join("; ")
                    )));
                }
                self.on_brain_started(generation, result, stored)
            }
            CoreEvent::BrainStopped => {
                self.restarting = false;
                self.start_brain();
            }
            CoreEvent::MicChanged => {
                if self.audio.is_some() && self.audio_opening.is_none() {
                    if let Some(audio) = self.audio.take() {
                        release_audio(audio);
                    }
                    self.audio_swap = true;
                    self.open_audio();
                }
            }
            CoreEvent::SetEcho { choice, done } => {
                let result = if self.model.control_busy() {
                    Err(CONTROL_BUSY.to_string())
                } else {
                    self.config_dir()
                        .and_then(|dir| config::save_echo(&dir, choice))
                };
                if result.is_ok() {
                    self.model.on_user(UserAction::RestartBrain, now);
                }
                let _ = done.send(result);
            }
            CoreEvent::SetControl { choice, done } => {
                let result = if self.model.control_busy() {
                    Err(CONTROL_BUSY.to_string())
                } else {
                    self.config_dir()
                        .and_then(|dir| config::save_control(&dir, choice))
                };
                if result.is_ok() {
                    self.model.on_user(UserAction::RestartBrain, now);
                }
                let _ = done.send(result);
            }
            CoreEvent::AudioOpened { generation, result } => {
                self.on_audio_opened(generation, result)
            }
            CoreEvent::Share { source, event } => self.on_share(source, event),
            CoreEvent::Camera { source, event } => self.on_camera(source, event),
            CoreEvent::FrameEncoded {
                kind,
                source,
                frame_id,
                thumb,
                jpeg,
            } => self.on_frame_encoded(kind, source, frame_id, thumb, jpeg),
            CoreEvent::SnapshotEncoded { id, result } => self.on_snapshot_encoded(id, result),
            CoreEvent::PreviewEncoded { source, jpeg } => {
                if self.camera.as_ref().is_some_and(|c| c.source == source) {
                    match jpeg {
                        Ok(jpeg) => self.window.camera_preview(Some(jpeg)),
                        Err(err) => eprintln!("camera preview failed: {err}"),
                    }
                }
            }
        }
    }

    fn on_link(&mut self, event: LinkEvent) {
        match event {
            LinkEvent::Open(welcome) => {
                self.socket += 1;
                self.media(MediaEvent::LinkOpen(welcome));
            }
            LinkEvent::Message(message) => self.on_brain_message(*message),
            LinkEvent::Voice { response, payload } => {
                let halted = self.model.halted();
                let note = self
                    .with_player(|router, player| router.voice(player, response, &payload, halted));
                self.voice_note(note);
            }
            LinkEvent::Rtt(ms) => self.media(MediaEvent::Rtt(ms)),
            LinkEvent::Lost { .. } => {
                self.socket += 1;
                self.media(MediaEvent::LinkLost);
            }
            LinkEvent::Reconnecting { in_ms } => self.media(MediaEvent::LinkReconnecting { in_ms }),
            LinkEvent::Failed(message) => self.media(MediaEvent::LinkFailed(message)),
            LinkEvent::Note(note) => eprintln!("{note}"),
        }
    }

    fn on_brain_message(&mut self, message: BrainMessage) {
        let halted = self.model.halted();
        match message {
            BrainMessage::AudioBegin { response } => {
                let note =
                    self.with_player(|router, player| router.begin(player, response, halted));
                self.voice_note(note);
            }
            BrainMessage::AudioEnd {
                response,
                total_samples,
            } => {
                let note = self.with_player(|router, player| {
                    router.end(player, response, total_samples, halted)
                });
                self.voice_note(note);
            }
            BrainMessage::AudioFlush { response } => {
                let latency = self.latency_ms();
                let answer =
                    self.with_player(|router, player| router.flush(player, response, latency));
                self.send(&answer);
            }
            other => {
                let now = self.now();
                self.model.on_brain(other, now);
            }
        }
    }

    /// Run `f` with the router and, while the voice device runs or is being reopened for another
    /// microphone, the player (which keeps the voice through the swap and plays on afterwards).
    fn with_player<T>(
        &mut self,
        f: impl FnOnce(&mut VoiceRouter, Option<&Mutex<ResponsePlayer>>) -> T,
    ) -> T {
        let running = self.audio.is_some() || (self.audio_swap && self.audio_opening.is_some());
        let player = running.then_some(&*self.player);
        f(&mut self.router, player)
    }

    fn voice_note(&mut self, note: Result<(), VoiceNote>) {
        match note {
            Ok(()) => {}
            Err(VoiceNote::Mismatch { response, received, total_samples }) => self.media(MediaEvent::SystemLine(format!(
                "audio mismatch on response {response}: {received} of {total_samples} samples arrived"
            ))),
            Err(VoiceNote::Dropped(reason)) => eprintln!("voice dropped: {reason}"),
        }
    }

    /// The output delay of the running voice device in whole milliseconds; 0 without one.
    fn latency_ms(&self) -> u64 {
        self.audio.as_ref().map_or(0, |a| {
            (u64::from(a.latency_us.load(Ordering::Relaxed)) + 500) / 1000
        })
    }

    fn config_dir(&self) -> Result<PathBuf, String> {
        self.dirs
            .as_ref()
            .map(|(dir, _)| dir.clone())
            .map_err(Clone::clone)
    }

    fn send(&self, message: &ClientMessage) -> bool {
        self.link
            .as_ref()
            .is_some_and(|link| link.send_json(message))
    }

    // ---- the brain ----

    fn start_brain(&mut self) {
        self.brain_generation += 1;
        let generation = self.brain_generation;
        self.media(MediaEvent::BrainStarting);
        let dirs = self.dirs.clone();
        let tx = self.tx.clone();
        self.starting_brain = Some(tokio::spawn(async move {
            // The Keychain may ask the user for access once per build, so it is read off the core task.
            let loaded = tokio::task::spawn_blocking(|| {
                Provider::ALL.map(|provider| (provider, platform::keys::load(provider)))
            })
            .await
            .expect("key loading does not panic");
            let mut stored = HashMap::new();
            let mut key_problems = Vec::new();
            for (provider, result) in loaded {
                match result {
                    Ok(Some(key)) => {
                        stored.insert(provider, key);
                    }
                    Ok(None) => {}
                    Err(err) => key_problems.push(format!("{}: {err}", provider.label())),
                }
            }
            let stored_set: HashSet<Provider> = stored.keys().copied().collect();
            // Read at every start, so a brain.json written after an error is used by Restart brain.
            let config = dirs.and_then(|(config_dir, log_dir)| config::load(&config_dir, &log_dir));
            let result = match config {
                Err(message) => Err(message),
                Ok(config) => {
                    let env =
                        keys::child_env(|p| Ok::<_, ()>(stored.remove(&p))).expect("infallible");
                    let spec = BrainSpec {
                        repo: config.repo,
                        args: config.args,
                        env,
                        log_path: config.log_path,
                    };
                    let (events_tx, mut events_rx) = mpsc::unbounded_channel();
                    let forward = tx.clone();
                    tokio::spawn(async move {
                        while let Some(event) = events_rx.recv().await {
                            let _ = forward.send(CoreEvent::Brain { generation, event });
                        }
                    });
                    BrainProcess::start(spec, events_tx).await
                }
            };
            let _ = tx.send(CoreEvent::BrainStarted {
                generation,
                result,
                stored: stored_set,
                key_problems,
            });
        }));
    }

    fn publish_keys(&mut self) {
        let stored = &self.stored_keys;
        let statuses = keys::statuses(|p| stored.contains(&p), |name| std::env::var(name).ok());
        self.media(MediaEvent::Keys(statuses));
    }

    fn on_brain_started(
        &mut self,
        generation: u64,
        result: Result<(BrainProcess, Ready), String>,
        stored: HashSet<Provider>,
    ) {
        self.stored_keys = stored;
        self.publish_keys();
        if generation != self.brain_generation {
            if let Ok((brain, _)) = result {
                tokio::spawn(brain.stop());
            }
            return;
        }
        self.starting_brain = None;
        match result {
            Ok((brain, ready)) => {
                self.brain = Some(brain);
                self.ready = Some(ready);
                self.media(MediaEvent::BrainReady);
                self.connect();
            }
            Err(message) => self.media(MediaEvent::BrainFailed(message)),
        }
    }

    fn on_brain_exit(&mut self, status: String, tail: Vec<String>) {
        self.brain = None;
        self.ready = None;
        self.close_link();
        let now = Instant::now();
        self.restarts
            .retain(|at| now.duration_since(*at) < RESTART_WINDOW);
        let mut message = format!("The brain stopped ({status}).");
        if !tail.is_empty() {
            message.push_str(" Its last lines:\n");
            message.push_str(&tail.join("\n"));
        }
        if self.restarts.len() < AUTO_RESTARTS {
            self.restarts.push(now);
            self.media(MediaEvent::SystemLine(format!("{message}\nRestarting it.")));
            self.start_brain();
        } else {
            self.media(MediaEvent::BrainFailed(format!(
                "{message}\nIt stopped {AUTO_RESTARTS} times in 5 minutes, so it is not restarted by itself. Click Restart brain."
            )));
        }
    }

    fn connect(&mut self) {
        let Some(ready) = self.ready.clone() else {
            return;
        };
        self.close_link();
        self.link_generation += 1;
        let generation = self.link_generation;
        let (events_tx, mut events_rx) = mpsc::unbounded_channel();
        let tx = self.tx.clone();
        tokio::spawn(async move {
            while let Some(event) = events_rx.recv().await {
                let _ = tx.send(CoreEvent::Link { generation, event });
            }
        });
        let config = LinkConfig {
            port: ready.port,
            token: ready.token.clone(),
            version: env!("CARGO_PKG_VERSION").to_string(),
            mic_rates: MIC_RATES.to_vec(),
        };
        self.link = Some(link::spawn(config, events_tx));
        self.media(MediaEvent::LinkConnecting);
    }

    fn close_link(&mut self) {
        if let Some(link) = self.link.take() {
            link.close();
            // Events of the old link are ignored from now on.
            self.link_generation += 1;
            self.socket += 1;
            self.media(MediaEvent::LinkLost);
        }
    }

    async fn shutdown(&mut self) {
        if let Some(starting) = self.starting_brain.take() {
            // Cancelling the start drops a brain that is still starting, which kills it.
            starting.abort();
            let _ = starting.await;
        }
        self.stop_audio();
        self.share = None;
        self.camera = None;
        if let Ok(overlay) = &self.overlay {
            overlay.hide();
        }
        if let Some(link) = self.link.take() {
            link.close();
        }
        if let Some(brain) = self.brain.take() {
            brain.stop().await;
        }
    }

    // ---- effects ----

    fn apply_effects(&mut self) {
        loop {
            let effects = self.model.take_effects();
            if effects.is_empty() {
                return;
            }
            for effect in effects {
                self.apply(effect);
            }
        }
    }

    fn apply(&mut self, effect: Effect) {
        match effect {
            Effect::Send(message) => {
                self.send(&message);
            }
            Effect::StartAudio => self.start_audio(),
            Effect::StopAudio => self.stop_audio(),
            Effect::ConfigureAudio { in_rate, out_rate } => {
                self.router.configure(out_rate);
                match MicPipeline::new(DEVICE_RATE, in_rate) {
                    Ok(mic) => self.mic = Some(mic),
                    Err(err) => {
                        self.mic = None;
                        self.media(MediaEvent::Notice(format!(
                            "The brain asked for a microphone rate this app cannot send: {err}"
                        )));
                    }
                }
            }
            Effect::ResetVoice => {
                self.router.reset();
                *self.player.lock().expect("player lock") =
                    ResponsePlayer::new(DEVICE_RATE, PREBUFFER_MS);
            }
            Effect::FlushVoiceLocally => {
                let latency = self.latency_ms();
                self.with_player(|router, player| router.flush_locally(player, latency));
            }
            Effect::SetPace(pace) => {
                self.gate.set_pace(&pace);
                self.pacer.set_pace(&pace);
            }
            Effect::DropFrames(kind) => self.sender.drop_frames(kind),
            Effect::AbandonSnapshots(reason) => {
                for id in self.sender.drop_snapshots() {
                    self.send(&ClientMessage::SnapshotFailed { id, reason });
                }
            }
            Effect::DropSnapshotsSilently => {
                self.sender.drop_snapshots();
            }
            Effect::PickWindow => {
                self.sources += 1;
                let (tx, source) = (self.tx.clone(), self.sources);
                let sink: Sink<ShareEvent> = Arc::new(move |event| {
                    let _ = tx.send(CoreEvent::Share { source, event });
                });
                if let Err(err) = platform::capture::pick_window(sink) {
                    self.media(MediaEvent::ShareFailed(err.0));
                }
            }
            Effect::StopShare => {
                self.share = None;
                self.gate = FrameGate::default();
                self.gate.set_pace(&self.model.pace());
            }
            Effect::ForceScreenFrame => self.gate.force(),
            Effect::StartCamera => {
                self.sources += 1;
                let (tx, source) = (self.tx.clone(), self.sources);
                let sink: Sink<CameraEvent> = Arc::new(move |event| {
                    let _ = tx.send(CoreEvent::Camera { source, event });
                });
                if let Err(err) = platform::camera::open(sink) {
                    self.media(MediaEvent::CameraFailed(err.0));
                }
            }
            Effect::StopCamera => {
                self.camera = None;
                self.pacer = CameraPacer::default();
                self.pacer.set_pace(&self.model.pace());
                self.window.camera_preview(None);
            }
            Effect::TakeSnapshot(id) => self.take_snapshot(id),
            Effect::CancelSnapshot(id) => {
                let encoding = self.pending.remove(&id).is_some();
                let queued = self.sender.drop_snapshot(id);
                if encoding || queued {
                    eprintln!(
                        "snapshot {id} cancelled by the brain while {}",
                        if encoding { "encoding" } else { "sending" }
                    );
                }
            }
            Effect::Reconnect => self.connect(),
            Effect::ShowCursor(draw) => match &self.overlay {
                Ok(overlay) => overlay.show(&draw),
                Err(err) => {
                    if !std::mem::replace(&mut self.overlay_told, true) {
                        let text = err.0.clone();
                        self.media(MediaEvent::SystemLine(text));
                    }
                }
            },
            Effect::HideCursor => {
                if let Ok(overlay) = &self.overlay {
                    overlay.hide();
                }
            }
            Effect::RestartBrain => {
                // The new brain starts once the old one exited (it holds the state folder's lock);
                // the core keeps serving events meanwhile. A second click while that runs does nothing.
                if self.restarting {
                    return;
                }
                self.restarting = true;
                self.close_link();
                self.ready = None;
                self.restarts.clear();
                self.brain_generation += 1;
                let brain = self.brain.take();
                let starting = self.starting_brain.take();
                let tx = self.tx.clone();
                tokio::spawn(async move {
                    if let Some(starting) = starting {
                        starting.abort();
                        let _ = starting.await;
                    }
                    if let Some(brain) = brain {
                        brain.stop().await;
                    }
                    let _ = tx.send(CoreEvent::BrainStopped);
                });
            }
        }
    }
}

impl<W: Window> Core<W> {
    // ---- the voice device ----

    fn start_audio(&mut self) {
        if self.audio.is_some() {
            self.media(MediaEvent::AudioStarted);
            return;
        }
        if self.audio_opening.is_some() {
            // The first open is still waiting (for example for the microphone permission).
            return;
        }
        self.audio_swap = false;
        self.open_audio();
    }

    fn open_audio(&mut self) {
        let mic_uid = self
            .dirs
            .as_ref()
            .ok()
            .and_then(|(config_dir, _)| config::load_mic(config_dir));
        let agc = match self.config_dir().and_then(|dir| config::load_agc(&dir)) {
            Ok(agc) => agc,
            Err(err) => {
                self.media(MediaEvent::SystemLine(format!(
                    "{err}. Automatic gain control stays off."
                )));
                false
            }
        };
        eprintln!(
            "voice: automatic gain control {} ({} with \"on\" in the config folder turns it on)",
            if agc { "on" } else { "off" },
            config::AGC_FILE
        );
        let options = VoiceOptions { agc, bypass: false };
        self.audio_generation += 1;
        let generation = self.audio_generation;
        self.audio_opening = Some(generation);
        let tx = self.tx.clone();
        let player = self.player.clone();
        let mic_dropped = self.mic_dropped.clone();
        let render_missed = self.render_missed.clone();
        // Opening may wait for the user's answer to the microphone permission, so it runs off this task.
        tokio::task::spawn_blocking(move || {
            let (producer, consumer) = rtrb::RingBuffer::new(MIC_RING);
            let latency_us = Arc::new(AtomicU32::new(0));
            let ports = AudioPorts {
                mic: producer,
                mic_dropped,
                player,
                render_missed,
                output_latency_us: latency_us.clone(),
            };
            let result = platform::audio::VoiceDevice::open(ports, mic_uid.as_deref(), options)
                .map(|device| Audio {
                    device,
                    mic: consumer,
                    latency_us,
                });
            let _ = tx.send(CoreEvent::AudioOpened { generation, result });
        });
    }

    fn on_audio_opened(&mut self, generation: u64, result: Result<Audio, PlatformError>) {
        if self.audio_opening != Some(generation) {
            // End session came while the device opened: it is not wanted any more.
            if let Ok(audio) = result {
                release_audio(audio);
            }
            return;
        }
        self.audio_opening = None;
        let swap = std::mem::take(&mut self.audio_swap);
        match result {
            Ok(audio) => {
                for warning in audio.device.warnings() {
                    self.media(MediaEvent::SystemLine(warning.clone()));
                }
                self.audio = Some(audio);
                if swap {
                    self.media(MediaEvent::SystemLine("Switched the microphone.".into()));
                } else {
                    self.media(MediaEvent::AudioStarted);
                }
            }
            // ponytail: a failed swap only says so; End session and Start reopen from scratch.
            Err(err) if swap => {
                self.drop_voice(0);
                self.media(MediaEvent::Notice(format!(
                    "The new microphone could not start: {}. Click End session, then Start.",
                    err.0
                )));
            }
            Err(err) => self.media(MediaEvent::AudioFailed(err.0)),
        }
    }

    fn stop_audio(&mut self) {
        let latency = self.latency_ms();
        self.audio_opening = None;
        self.audio_swap = false;
        if let Some(audio) = self.audio.take() {
            release_audio(audio);
        }
        self.drop_voice(latency);
    }

    /// The voice device is gone. Every response that got audio.begin still gets its playback report,
    /// which the brain's echo guard counts on: done for those the player finished, flushed with what
    /// was heard for the rest, oldest first. Then the player starts empty.
    fn drop_voice(&mut self, latency_ms: u64) {
        let mut events = Vec::new();
        self.player
            .lock()
            .expect("player lock")
            .take_events(&mut events);
        for event in events {
            let report = self.router.on_event(event, latency_ms);
            self.send(&report);
        }
        let reports = self.router.stop(Some(&*self.player), latency_ms);
        for report in &reports {
            self.send(report);
        }
        *self.player.lock().expect("player lock") = ResponsePlayer::new(DEVICE_RATE, PREBUFFER_MS);
    }

    fn player_stats(&mut self) {
        if self.audio.is_none() {
            return;
        }
        let (underruns, buffered_ms) = {
            let player = self.player.lock().expect("player lock");
            (player.underruns(), player.buffered_ms())
        };
        self.media(MediaEvent::PlayerStats {
            underruns,
            buffered_ms,
            mic_dropped: self.mic_dropped.load(Ordering::Relaxed),
            render_missed: self.render_missed.load(Ordering::Relaxed),
        });
    }

    /// Every 20 ms: microphone chunks first, each with its share of image pieces; playback reports;
    /// then the change gate and the camera pacer. Screen work never delays audio.
    fn media_tick(&mut self) {
        let t_us = self.clock.elapsed().as_micros() as u64;
        let mut chunks: Vec<Vec<u8>> = Vec::new();
        if let Some(audio) = self.audio.as_mut() {
            let available = audio.mic.slots();
            if available > 0
                && let Ok(chunk) = audio.mic.read_chunk(available)
            {
                let (first, second) = chunk.as_slices();
                if let Some(mic) = self.mic.as_mut() {
                    mic.push(first, |pcm| chunks.push(pcm));
                    mic.push(second, |pcm| chunks.push(pcm));
                }
                chunk.commit_all();
            }
            self.player
                .lock()
                .expect("player lock")
                .take_events(&mut self.player_events);
        }
        let upload = self.model.uploads_mic();
        let mut sent_audio = false;
        if let Some(link) = self.link.as_ref().filter(|link| link.is_open()) {
            let mut out = LinkOut(link);
            if chunks.is_empty() {
                // Without microphone chunks the images still move, at the same pace.
                self.sender.tick(&mut out, None, t_us);
            }
            for pcm in &chunks {
                sent_audio |= self
                    .sender
                    .tick(&mut out, upload.then_some(pcm.as_slice()), t_us)
                    .audio;
            }
        }
        if sent_audio {
            self.media(MediaEvent::MicSent);
        }
        let latency = self.latency_ms();
        for event in std::mem::take(&mut self.player_events) {
            let report = self.router.on_event(event, latency);
            self.send(&report);
        }
        if self.model.captures() {
            self.poll_share();
            self.poll_camera();
        }
        self.preview_camera();
    }

    // ---- the shared window and the camera ----

    fn on_share(&mut self, source: u64, event: ShareEvent) {
        match event {
            ShareEvent::Started(share) => {
                self.share = Some(Capture {
                    source,
                    frames: share.frames,
                    _handle: share.handle,
                    encoding: false,
                    frame_id: 0,
                });
                self.gate = FrameGate::default();
                self.media(MediaEvent::ShareStarted {
                    label: share.label,
                    width: share.width,
                    height: share.height,
                });
                eprintln!("sharing a window of {}x{} px", share.width, share.height);
            }
            ShareEvent::Cancelled => self.media(MediaEvent::ShareCancelled),
            ShareEvent::Failed(reason) => self.media(MediaEvent::ShareFailed(reason)),
            // An end of an earlier share must not end the current one.
            ShareEvent::Ended(reason)
                if self.share.as_ref().is_some_and(|s| s.source == source) =>
            {
                self.media(MediaEvent::ShareEnded(reason))
            }
            ShareEvent::Ended(_) => {}
        }
    }

    fn on_camera(&mut self, source: u64, event: CameraEvent) {
        match event {
            CameraEvent::Started(feed) => {
                self.camera = Some(Capture {
                    source,
                    frames: feed.frames,
                    _handle: feed.handle,
                    encoding: false,
                    frame_id: 0,
                });
                self.pacer = CameraPacer::default();
                self.media(MediaEvent::CameraStarted { label: feed.label });
            }
            CameraEvent::Failed(reason) => self.media(MediaEvent::CameraFailed(reason)),
            CameraEvent::Ended(reason)
                if self.camera.as_ref().is_some_and(|c| c.source == source) =>
            {
                self.media(MediaEvent::CameraEnded(reason))
            }
            CameraEvent::Ended(_) => {}
        }
    }

    fn latest(slot: &FrameSlot) -> Option<Arc<dyn PixelFrame>> {
        slot.lock().ok().and_then(|frame| frame.clone())
    }

    fn poll_share(&mut self) {
        let now = self.now();
        let Some(share) = self.share.as_mut() else {
            return;
        };
        if share.encoding {
            return;
        }
        let Some(frame) = Self::latest(&share.frames) else {
            return;
        };
        if !self.gate.wants_thumbnail(now) {
            return;
        }
        let thumb = match vision::frame_thumbnail(frame.as_ref()) {
            Ok(thumb) => thumb,
            Err(err) => {
                eprintln!("screen thumbnail failed: {err}");
                return;
            }
        };
        if self.gate.reason(now, &thumb).is_none() {
            return;
        }
        share.encoding = true;
        let (source, frame_id, tx) = (share.source, share.frame_id, self.tx.clone());
        tokio::task::spawn_blocking(move || {
            let jpeg = vision::frame_jpeg(frame.as_ref());
            let _ = tx.send(CoreEvent::FrameEncoded {
                kind: Kind::Screen,
                source,
                frame_id,
                thumb: Some(Box::new(thumb)),
                jpeg,
            });
        });
    }

    /// The window's camera preview runs while the camera is on, also while Jarvis is stopped.
    fn preview_camera(&mut self) {
        let Some(camera) = self.camera.as_ref() else {
            return;
        };
        if self.last_preview.elapsed() < CAMERA_PREVIEW_EVERY {
            return;
        }
        let Some(frame) = Self::latest(&camera.frames) else {
            return;
        };
        self.last_preview = Instant::now();
        let (source, tx) = (camera.source, self.tx.clone());
        tokio::task::spawn_blocking(move || {
            let _ = tx.send(CoreEvent::PreviewEncoded {
                source,
                jpeg: preview_jpeg(frame.as_ref()),
            });
        });
    }

    fn poll_camera(&mut self) {
        let now = self.now();
        let Some(camera) = self.camera.as_mut() else {
            return;
        };
        let Some(frame) = Self::latest(&camera.frames) else {
            return;
        };
        if camera.encoding || !self.pacer.due(now) {
            return;
        }
        camera.encoding = true;
        let (source, frame_id, tx) = (camera.source, camera.frame_id, self.tx.clone());
        tokio::task::spawn_blocking(move || {
            let jpeg = vision::frame_jpeg(frame.as_ref());
            let _ = tx.send(CoreEvent::FrameEncoded {
                kind: Kind::Camera,
                source,
                frame_id,
                thumb: None,
                jpeg,
            });
        });
    }

    /// Queue an encoded frame unless its source, the session, the pace or the socket ended meanwhile.
    fn on_frame_encoded(
        &mut self,
        kind: Kind,
        source: u64,
        frame_id: u16,
        thumb: Option<Box<Thumbnail>>,
        jpeg: Result<Vec<u8>, String>,
    ) {
        let now = self.now();
        let capture = match kind {
            Kind::Screen => self.share.as_mut(),
            _ => self.camera.as_mut(),
        };
        let Some(capture) = capture.filter(|c| c.source == source) else {
            return;
        };
        capture.encoding = false;
        let jpeg = match jpeg {
            Ok(jpeg) => jpeg,
            Err(err) => {
                // A source whose frames cannot be encoded is unusable: stop it and say why.
                let message = format!(
                    "{} stopped because a frame could not be encoded: {err}",
                    if kind == Kind::Screen {
                        "Window sharing"
                    } else {
                        "The camera"
                    }
                );
                self.media(if kind == Kind::Screen {
                    MediaEvent::ShareEnded(message)
                } else {
                    MediaEvent::CameraEnded(message)
                });
                return;
            }
        };
        if !self.model.accepts_frame(kind) {
            return;
        }
        capture.frame_id = vision::next_frame_id(frame_id);
        self.sender.enqueue_frame(kind, frame_id, jpeg);
        match (kind, thumb) {
            (Kind::Screen, Some(thumb)) => self.gate.mark_sent(now, *thumb),
            _ => self.pacer.mark_sent(now),
        }
        self.media(MediaEvent::FrameQueued(kind));
    }

    // ---- snapshots (look_closely) ----

    fn take_snapshot(&mut self, id: u16) {
        let Some(share) = self.share.as_ref() else {
            self.send(&ClientMessage::SnapshotFailed {
                id,
                reason: SnapshotFailReason::NotSharing,
            });
            return;
        };
        let Some(frame) = Self::latest(&share.frames) else {
            eprintln!("snapshot {id} failed: the shared window has not sent a picture yet");
            self.send(&ClientMessage::SnapshotFailed {
                id,
                reason: SnapshotFailReason::CaptureFailed,
            });
            return;
        };
        self.pending.insert(
            id,
            Pending {
                socket: self.socket,
                share: share.source,
            },
        );
        let tx = self.tx.clone();
        tokio::task::spawn_blocking(move || {
            let _ = tx.send(CoreEvent::SnapshotEncoded {
                id,
                result: vision::snapshot(frame.as_ref()),
            });
        });
    }

    fn on_snapshot_encoded(&mut self, id: u16, result: Result<Snapshot, String>) {
        let Some(pending) = self.pending.remove(&id) else {
            eprintln!("snapshot {id} dropped after encoding: the brain cancelled it");
            return;
        };
        if pending.socket != self.socket {
            // The request belongs to a socket that is gone; pieces on a new one would answer nothing.
            eprintln!("snapshot {id} dropped: the connection changed while it was encoded");
            return;
        }
        let snapshot = match result {
            Ok(snapshot) => snapshot,
            Err(err) => {
                eprintln!("snapshot {id} failed: {err}");
                self.send(&ClientMessage::SnapshotFailed {
                    id,
                    reason: SnapshotFailReason::CaptureFailed,
                });
                return;
            }
        };
        let reason = if self
            .share
            .as_ref()
            .is_none_or(|s| s.source != pending.share)
        {
            Err(SnapshotFailReason::NotSharing)
        } else {
            self.model.snapshot_allowed()
        };
        match reason {
            Ok(()) => {
                eprintln!(
                    "snapshot {id}: {:?} {}x{} px, {} bytes queued",
                    snapshot.kind,
                    snapshot.width,
                    snapshot.height,
                    snapshot.bytes.len()
                );
                self.sender.enqueue_snapshot(id, snapshot.bytes);
            }
            Err(reason) => {
                self.send(&ClientMessage::SnapshotFailed { id, reason });
            }
        }
    }
}

/// Stop and release the voice device off the core task: tearing down the voice unit can take a while.
fn release_audio(audio: Audio) {
    tokio::task::spawn_blocking(move || drop(audio));
}

/// A small JPEG of a camera frame for the window's preview.
fn preview_jpeg(frame: &dyn PixelFrame) -> Result<Vec<u8>, String> {
    let (width, height) = frame.size();
    if width == 0 || height == 0 {
        return Err("the frame is empty".into());
    }
    let (w, h) = vision::scaled_size(width, height, CAMERA_PREVIEW_EDGE);
    let mut result = Err("the frame had no pixels".to_string());
    frame.with_bgra(&mut |bytes, stride| {
        let small = vision::downscale_bgra(
            bytes,
            width as usize,
            height as usize,
            stride,
            w as usize,
            h as usize,
        );
        result = vision::encode_jpeg(&small, w, h, vision::JPEG_QUALITY);
    })?;
    result
}
