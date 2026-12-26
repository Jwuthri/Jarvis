//! The app's one state model: brain messages, link changes, capture events and the user's actions go
//! in; messages to send, commands for the audio and capture parts, and a view for the window come out.
//! It holds no policy (every decision is the brain's) and no hardware: it is the logic of web/app.js,
//! made pure so it can be tested with recorded message sequences. Times are a monotonic clock in ms.
//!
//! Texts from the brain (goals, notes, summaries, transcripts, memory facts) can hold file or screen
//! text; the view carries them as plain strings and the window shows them as text, never as markup.

use std::collections::{BTreeSet, VecDeque};

use jarvis_protocol::{
    Access, Approval, ApprovalUntil, Approved, BrainMessage, ClientMessage, ConsentAccess,
    ControlMode, Cursor, JobState, JobSummary, LiveState, MemoryItem, MicState, OnOff, Pace,
    PendingConfirm, Remember, ReplyVia, Role, SnapshotFailReason, SnapshotSource, TaskPhase,
    ToolPhase, VideoCaps, Welcome, frame::Kind,
};
use serde::Serialize;

use crate::keys::KeyStatus;
use crate::screen::ScreenRect;

pub const TRANSCRIPT_MAX_LINES: usize = 300;
/// How long a tool error or refusal stays in the status line.
pub const TOOL_NOTICE_MS: u64 = 4_000;
/// The job panel keeps every note of a job as it arrives, up to this many (a reconnect brings back only
/// the brain's newest few).
pub const TASK_NOTES_MAX: usize = 500;
/// A confirmation card's Allow stays disabled this long after the card appears, so a click meant for
/// something else cannot land on it.
pub const CONFIRM_ARM_MS: u64 = 1_000;
pub const MIC_LIGHT_HOLD_MS: u64 = 200;
/// The cost meter warns at this share of a cap, as the brain tells the voice model to.
pub const COST_WARN_RATIO: f64 = 0.8;
pub const CONTROL_ACTION: &str = "worker.control";
pub const UNDO_FAILED_CODE: &str = "undo_failed";
const MEMORY_REFUSED_CODES: [&str; 2] = ["memory_off", "control_running"];
pub const CONTROL_BANNER_TEXT: &str =
    "Jarvis is using the mouse and keyboard. Move the mouse or say: Jarvis, stop.";
pub const DRY_RUN_BANNER_TEXT: &str = "Jarvis is looking at your screen. Dry run: nothing is clicked or typed. Move the mouse or say: Jarvis, stop.";

/// What the core must do for the model.
#[derive(Clone, Debug, PartialEq)]
pub enum Effect {
    Send(ClientMessage),
    StartAudio,
    StopAudio,
    /// The brain's rates, from a welcome.
    ConfigureAudio {
        in_rate: u32,
        out_rate: u32,
    },
    /// A new brain session: forget every response and replace the player.
    ResetVoice,
    /// Silence the player without telling the brain (STOP, a lost socket).
    FlushVoiceLocally,
    SetPace(Pace),
    DropFrames(Kind),
    /// Drop queued and pending snapshots and send snapshot.failed with this reason for each.
    AbandonSnapshots(SnapshotFailReason),
    /// Drop queued snapshots without a word: the socket they belong to is gone.
    DropSnapshotsSilently,
    PickWindow,
    StopShare,
    ForceScreenFrame,
    StartCamera,
    StopCamera,
    TakeSnapshot(u16),
    CancelSnapshot(u16),
    Reconnect,
    RestartBrain,
    /// Draw Jarvis's own cursor where a control job acts.
    ShowCursor(CursorDraw),
    /// The control job ended, was stopped or the link is gone: remove the cursor and the outline.
    HideCursor,
}

/// Jarvis's own cursor as the overlay draws it: the point where the job acts (global points), the
/// brain's label, and in background mode the target window's outline.
#[derive(Clone, Debug, PartialEq)]
pub struct CursorDraw {
    pub x: f64,
    pub y: f64,
    pub label: String,
    pub mode: ControlMode,
    pub window: Option<ScreenRect>,
}

/// The user's actions, from the window, the tray or the STOP hotkey.
#[derive(Clone, Debug, PartialEq, serde::Deserialize)]
#[serde(tag = "action", rename_all = "snake_case")]
pub enum UserAction {
    Start,
    Stop,
    ShareWindow,
    StopSharing,
    CameraOn,
    CameraOff,
    Halt {
        reason: String,
    },
    Resume,
    Wake {
        reason: String,
    },
    SendText {
        text: String,
    },
    ConfirmReply {
        confirm_id: String,
        yes: bool,
        via: ReplyVia,
        /// "Allow for this session", only on a card that offers it.
        #[serde(default)]
        remember: Option<Remember>,
    },
    /// Stop the reply Jarvis is speaking (the Interrupt button or Space).
    Interrupt,
    /// Take back the approvals of one access level.
    ApprovalRevoke {
        access: ConsentAccess,
    },
    TaskStop,
    TaskUndo,
    /// Close the panel of a job that ended; it stays closed until another job starts.
    TaskDismiss,
    MemoryToggle,
    MemoryDelete {
        memory_id: String,
    },
    Reconnect,
    RestartBrain,
    DismissNotice,
}

/// What the operating-system parts and the brain process report.
#[derive(Clone, Debug, PartialEq)]
pub enum MediaEvent {
    AudioStarted,
    AudioFailed(String),
    ShareStarted {
        label: String,
        width: u32,
        height: u32,
    },
    ShareCancelled,
    ShareFailed(String),
    ShareEnded(String),
    CameraStarted {
        label: String,
    },
    CameraFailed(String),
    CameraEnded(String),
    FrameQueued(Kind),
    MicSent,
    PlayerStats {
        underruns: u64,
        buffered_ms: u64,
        /// Microphone samples the core could not take in time, since the device opened.
        mic_dropped: u64,
        /// Speaker buffers played as silence because the voice was being written, since the device opened.
        render_missed: u64,
    },
    DeviceRate(u32),
    BrainStarting,
    BrainReady,
    BrainFailed(String),
    /// The link to the brain.
    LinkConnecting,
    LinkOpen(Box<Welcome>),
    LinkReconnecting {
        in_ms: u64,
    },
    LinkLost,
    LinkFailed(String),
    Rtt(f64),
    Keys(Vec<KeyStatus>),
    /// A line for the transcript from the core (a note about audio, a key saved).
    SystemLine(String),
    Notice(String),
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum LinkPhase {
    BrainStarting,
    Connecting,
    Open,
    Reconnecting { in_ms: u64 },
    Failed { message: String },
    BrainDown { message: String },
}

#[derive(Clone, Debug, PartialEq, Eq)]
enum Source {
    Off,
    Starting,
    On {
        label: String,
        size: Option<(u32, u32)>,
    },
}

#[derive(Clone, Debug, PartialEq)]
struct Job {
    id: String,
    state: JobState,
    access: Access,
    dry_run: bool,
    /// The one app a background control job works in.
    app: Option<String>,
    approval: Option<Approved>,
    goal: String,
    notes: Vec<String>,
    result: Option<String>,
    cost_usd: Option<f64>,
    started_at: u64,
    elapsed_s: f64,
    stopping: bool,
    undo: bool,
    undoing: bool,
    undone_text: Option<String>,
}

impl Job {
    fn live(&self) -> bool {
        matches!(self.state, JobState::Waiting | JobState::Running)
    }

    fn ended(&self) -> bool {
        matches!(
            self.state,
            JobState::Done | JobState::Failed | JobState::Stopped
        )
    }
}

#[derive(Clone, Debug, PartialEq)]
struct Card {
    id: String,
    action: String,
    question: String,
    control: bool,
    dry_run: bool,
    /// The target app of a background control job.
    app: Option<String>,
    /// The card offers "Allow for this session".
    session_option: bool,
    deadline: u64,
    armed_at: u64,
    answer: Option<bool>,
}

#[derive(Clone, Debug, Default)]
struct Memory {
    open: bool,
    items: Option<Vec<MemoryItem>>,
    loading: bool,
    deleting: BTreeSet<String>,
    refused: Option<String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum LineRole {
    User,
    Model,
    Typed,
    System,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Line {
    pub key: String,
    pub role: LineRole,
    pub text: String,
    #[serde(rename = "final")]
    pub is_final: bool,
    pub cut: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
pub struct Usage {
    pub usd_session: f64,
    pub usd_hour: f64,
    pub usd_today: f64,
    pub cap_hour_usd: f64,
    pub cap_day_usd: f64,
    pub estimated: bool,
}

struct WelcomeInfo {
    provider: String,
    model: String,
    in_rate: u32,
    out_rate: u32,
    video: VideoCaps,
}

pub struct Model {
    link: LinkPhase,
    welcome: Option<WelcomeInfo>,
    live: LiveState,
    brain_halted: bool,
    live_requested: bool,
    starting: bool,
    halt_requested: bool,
    pace: Pace,
    share: Source,
    screen_frames: u64,
    camera: Source,
    camera_frames: u64,
    usage: Option<Usage>,
    session: String,
    lines: VecDeque<Line>,
    local_lines: u64,
    tools: Vec<(String, String)>,
    tool_notice: Option<(String, u64)>,
    job: Option<Job>,
    /// The ended job the user closed, so a reconnect does not bring its panel back.
    dismissed_job: Option<String>,
    cards: Vec<Card>,
    /// The approvals in force, as the brain last listed them.
    approvals: Vec<Approval>,
    /// The job whose cursor the overlay shows.
    cursor_job: Option<String>,
    memory: Memory,
    notice: Option<String>,
    rtt_ms: Option<f64>,
    underruns: u64,
    buffered_ms: u64,
    mic_dropped: u64,
    render_missed: u64,
    device_rate: Option<u32>,
    mic_light_until: u64,
    keys: Vec<KeyStatus>,
    effects: Vec<Effect>,
}

impl Default for Model {
    fn default() -> Model {
        Model {
            link: LinkPhase::BrainStarting,
            welcome: None,
            live: LiveState::Off,
            brain_halted: false,
            live_requested: false,
            starting: false,
            halt_requested: false,
            pace: Pace {
                screen_fps: 0.0,
                camera_fps: 0.0,
                heartbeat_s: 30.0,
            },
            share: Source::Off,
            screen_frames: 0,
            camera: Source::Off,
            camera_frames: 0,
            usage: None,
            session: String::new(),
            lines: VecDeque::new(),
            local_lines: 0,
            tools: Vec::new(),
            tool_notice: None,
            job: None,
            dismissed_job: None,
            cards: Vec::new(),
            approvals: Vec::new(),
            cursor_job: None,
            memory: Memory::default(),
            notice: None,
            rtt_ms: None,
            underruns: 0,
            buffered_ms: 0,
            mic_dropped: 0,
            render_missed: 0,
            device_rate: None,
            mic_light_until: 0,
            keys: Vec::new(),
            effects: Vec::new(),
        }
    }
}

impl Model {
    /// The effects produced since the last call.
    pub fn take_effects(&mut self) -> Vec<Effect> {
        std::mem::take(&mut self.effects)
    }

    fn connected(&self) -> bool {
        self.link == LinkPhase::Open
    }

    pub fn halted(&self) -> bool {
        self.halt_requested || self.brain_halted
    }

    pub fn pace(&self) -> Pace {
        self.pace
    }

    /// Mic audio is uploaded only in states where the brain uses it (see the web client's UPLOAD_STATES):
    /// in off, capped and halted it would drop it.
    pub fn uploads_mic(&self) -> bool {
        self.live_requested
            && !self.halted()
            && matches!(
                self.live,
                LiveState::Connecting
                    | LiveState::Listening
                    | LiveState::Hearing
                    | LiveState::Thinking
                    | LiveState::Speaking
                    | LiveState::Standby
            )
    }

    /// Whether the change gate and the camera pacer run at all.
    pub fn captures(&self) -> bool {
        self.live_requested && !self.halted()
    }

    /// Whether an encoded frame of this kind may still be queued.
    pub fn accepts_frame(&self, kind: Kind) -> bool {
        let (on, fps) = match kind {
            Kind::Screen => (
                matches!(self.share, Source::On { .. }),
                self.pace.screen_fps,
            ),
            Kind::Camera => (
                matches!(self.camera, Source::On { .. }),
                self.pace.camera_fps,
            ),
            _ => return false,
        };
        on && self.captures() && fps > 0.0 && self.connected()
    }

    /// Whether an encoded snapshot may still be sent, or why not.
    pub fn snapshot_allowed(&self) -> Result<(), SnapshotFailReason> {
        if self.halted() {
            return Err(SnapshotFailReason::CaptureFailed);
        }
        if !matches!(self.share, Source::On { .. }) {
            return Err(SnapshotFailReason::NotSharing);
        }
        Ok(())
    }

    fn control_running(&self) -> bool {
        self.job
            .as_ref()
            .is_some_and(|job| job.access == Access::Control && job.state == JobState::Running)
    }

    /// A control job waits for its Allow click or runs: restarting the brain now would end it.
    pub fn control_busy(&self) -> bool {
        self.job
            .as_ref()
            .is_some_and(|job| job.access == Access::Control && job.live())
    }

    /// Jarvis is speaking a reply that the user may interrupt.
    fn speaking(&self) -> bool {
        self.connected() && !self.halted() && self.live == LiveState::Speaking
    }

    fn send(&mut self, message: ClientMessage) -> bool {
        if !self.connected() {
            return false;
        }
        self.effects.push(Effect::Send(message));
        true
    }

    fn effect(&mut self, effect: Effect) {
        self.effects.push(effect);
    }

    fn show_notice(&mut self, text: impl Into<String>) {
        self.notice = Some(text.into());
    }

    // ---- events ----

    pub fn on_media(&mut self, event: MediaEvent, now: u64) {
        match event {
            MediaEvent::AudioStarted => self.on_audio_started(),
            MediaEvent::AudioFailed(reason) => {
                self.starting = false;
                self.show_notice(format!("Could not start audio: {reason}"));
            }
            MediaEvent::ShareStarted {
                label,
                width,
                height,
            } => self.on_share_started(label, width, height),
            MediaEvent::ShareCancelled => {
                if self.share == Source::Starting {
                    self.share = Source::Off;
                }
            }
            MediaEvent::ShareFailed(reason) => {
                if self.share == Source::Starting {
                    self.share = Source::Off;
                }
                self.show_notice(reason);
            }
            MediaEvent::ShareEnded(reason) => {
                if matches!(self.share, Source::On { .. }) {
                    self.release_share();
                    self.send_media_state();
                    self.show_notice(reason);
                }
            }
            MediaEvent::CameraStarted { label } => self.on_camera_started(label),
            MediaEvent::CameraFailed(reason) => {
                if self.camera == Source::Starting {
                    self.camera = Source::Off;
                }
                self.show_notice(reason);
            }
            MediaEvent::CameraEnded(reason) => {
                if matches!(self.camera, Source::On { .. }) {
                    self.release_camera();
                    self.send_media_state();
                    self.show_notice(reason);
                }
            }
            MediaEvent::FrameQueued(Kind::Screen) => self.screen_frames += 1,
            MediaEvent::FrameQueued(Kind::Camera) => self.camera_frames += 1,
            MediaEvent::FrameQueued(_) => {}
            MediaEvent::MicSent => self.mic_light_until = now + MIC_LIGHT_HOLD_MS,
            MediaEvent::PlayerStats {
                underruns,
                buffered_ms,
                mic_dropped,
                render_missed,
            } => {
                self.underruns = underruns;
                self.buffered_ms = buffered_ms;
                self.mic_dropped = mic_dropped;
                self.render_missed = render_missed;
            }
            MediaEvent::DeviceRate(rate) => self.device_rate = Some(rate),
            MediaEvent::BrainStarting => self.link = LinkPhase::BrainStarting,
            MediaEvent::BrainReady | MediaEvent::LinkConnecting => {
                self.link = LinkPhase::Connecting
            }
            MediaEvent::BrainFailed(message) => {
                self.on_socket_lost();
                self.link = LinkPhase::BrainDown { message };
                self.welcome = None;
                // The approvals lived in the brain that stopped.
                self.approvals.clear();
            }
            MediaEvent::LinkOpen(welcome) => self.on_welcome(*welcome, now),
            MediaEvent::LinkReconnecting { in_ms } => self.link = LinkPhase::Reconnecting { in_ms },
            MediaEvent::LinkLost => {
                if self.connected() {
                    self.link = LinkPhase::Reconnecting { in_ms: 0 };
                }
                self.on_socket_lost();
            }
            MediaEvent::LinkFailed(message) => {
                self.link = LinkPhase::Failed {
                    message: message.clone(),
                };
                // Nothing could receive the window or the camera any more: stop both.
                self.release_share();
                self.release_camera();
                self.show_notice(message);
            }
            MediaEvent::Rtt(ms) => self.rtt_ms = Some(ms),
            MediaEvent::Keys(keys) => self.keys = keys,
            MediaEvent::SystemLine(text) => self.system_line(text),
            MediaEvent::Notice(text) => self.show_notice(text),
        }
    }

    pub fn on_brain(&mut self, message: BrainMessage, now: u64) {
        match message {
            BrainMessage::State { live, halted, .. } => {
                // A halt the brain made itself (the spoken stop phrase) pauses frames as STOP does.
                if halted && !self.brain_halted {
                    self.effect(Effect::DropFrames(Kind::Screen));
                    self.effect(Effect::DropFrames(Kind::Camera));
                }
                self.live = live;
                self.brain_halted = halted;
            }
            BrainMessage::Transcript {
                role,
                text,
                is_final,
                turn,
                cut,
            } => self.on_transcript(role, text, is_final, turn, cut),
            BrainMessage::CapturePace(pace) => self.set_pace(pace),
            BrainMessage::SnapshotRequest { id, source } => self.on_snapshot_request(id, source),
            BrainMessage::SnapshotCancel { id } => self.effect(Effect::CancelSnapshot(id)),
            BrainMessage::Tool {
                call_id,
                name,
                phase,
                text,
            } => self.on_tool(call_id, name, phase, text, now),
            BrainMessage::Task {
                job_id,
                phase,
                text,
                cost_usd,
                access,
                undo,
                dry_run,
                app,
                approval,
            } => self.on_task(
                job_id,
                phase,
                text,
                cost_usd,
                access.unwrap_or_default(),
                undo == Some(true),
                dry_run == Some(true),
                app,
                approval,
                now,
            ),
            BrainMessage::Approvals { approvals } => self.approvals = approvals,
            BrainMessage::Cursor(cursor) => self.on_cursor(cursor),
            BrainMessage::ConfirmRequest(confirm) => {
                // A window stopped with STOP shows no card: the brain closes it as not allowed.
                if !self.halted() {
                    self.open_card(confirm, now);
                }
            }
            BrainMessage::ConfirmClosed { confirm_id, .. } => {
                self.cards.retain(|card| card.id != confirm_id)
            }
            BrainMessage::MemoryItems { items } => {
                self.memory.items = Some(items);
                self.memory.loading = false;
                self.memory.deleting.clear();
                self.memory.refused = None;
            }
            BrainMessage::MemoryAdded { text, .. } => {
                self.system_line(format!("remembered: {text}"));
                if self.memory.open {
                    self.refresh_memory();
                }
            }
            BrainMessage::Usage {
                usd_session,
                usd_hour,
                usd_today,
                cap_hour_usd,
                cap_day_usd,
                estimated,
                ..
            } => {
                self.usage = Some(Usage {
                    usd_session,
                    usd_hour,
                    usd_today,
                    cap_hour_usd,
                    cap_day_usd,
                    estimated,
                });
            }
            BrainMessage::Error {
                code,
                message,
                fatal,
            } => {
                if code == UNDO_FAILED_CODE
                    && let Some(job) = self.job.as_mut()
                {
                    job.undoing = false;
                }
                if MEMORY_REFUSED_CODES.contains(&code.as_str())
                    && (self.memory.loading || !self.memory.deleting.is_empty())
                {
                    self.memory.loading = false;
                    self.memory.deleting.clear();
                    self.memory.refused = Some(message.clone());
                }
                self.system_line(format!("brain error {code}: {message}"));
                if fatal {
                    self.show_notice(format!(
                        "The brain reported a fatal error ({code}): {message}"
                    ));
                }
            }
            // The link handles welcome and pong; the core routes the voice messages.
            BrainMessage::Welcome(_)
            | BrainMessage::Pong { .. }
            | BrainMessage::AudioBegin { .. }
            | BrainMessage::AudioEnd { .. }
            | BrainMessage::AudioFlush { .. } => {}
            // The desktop window has no history, frame preview, or model download view yet.
            BrainMessage::HistoryResult { .. }
            | BrainMessage::JobFrame { .. }
            | BrainMessage::ModelProgress { .. } => {}
            // This client offers no client-executed tools and shows no worker questions, as the web client.
            BrainMessage::ClientCall { .. }
            | BrainMessage::Question(_)
            | BrainMessage::QuestionClosed { .. } => {}
        }
    }

    pub fn on_user(&mut self, action: UserAction, now: u64) {
        match action {
            UserAction::Start => {
                if self.starting || self.live_requested || !self.connected() {
                    return;
                }
                self.starting = true;
                self.effect(Effect::StartAudio);
            }
            UserAction::Stop => self.stop(),
            UserAction::ShareWindow => {
                if self.share != Source::Off || !self.can_start_source() {
                    return;
                }
                self.share = Source::Starting;
                self.effect(Effect::PickWindow);
            }
            UserAction::StopSharing => {
                if matches!(self.share, Source::On { .. }) {
                    self.release_share();
                    self.send_media_state();
                }
            }
            UserAction::CameraOn => {
                if self.camera != Source::Off || !self.can_start_source() {
                    return;
                }
                self.camera = Source::Starting;
                self.effect(Effect::StartCamera);
            }
            UserAction::CameraOff => {
                if matches!(self.camera, Source::On { .. }) {
                    self.release_camera();
                    self.send_media_state();
                }
            }
            UserAction::Halt { reason } => self.halt(reason),
            UserAction::Resume => self.resume(),
            UserAction::Wake { reason } => {
                if self.live != LiveState::Standby || self.halted() {
                    return;
                }
                if !self.send(ClientMessage::Wake {
                    reason: Some(reason),
                }) {
                    self.show_notice("Not connected to the brain: Jarvis was not woken.");
                }
            }
            UserAction::SendText { text } => self.send_text(text),
            UserAction::ConfirmReply {
                confirm_id,
                yes,
                via,
                remember,
            } => self.answer_card(confirm_id, yes, via, remember, now),
            UserAction::Interrupt => {
                if !self.speaking() {
                    return;
                }
                if !self.send(ClientMessage::Interrupt) {
                    self.show_notice("Not connected to the brain: Jarvis was not interrupted.");
                    return;
                }
                // Silent at once; the brain's audio.flush that follows still gets the played time.
                self.effect(Effect::FlushVoiceLocally);
            }
            UserAction::ApprovalRevoke { access } => {
                if !self.send(ClientMessage::ApprovalRevoke {
                    access: Some(access),
                }) {
                    self.show_notice("Not connected to the brain: nothing was taken back.");
                }
            }
            UserAction::TaskStop => {
                let Some(job) = self
                    .job
                    .as_ref()
                    .filter(|job| job.state == JobState::Running && !job.stopping)
                else {
                    return;
                };
                let job_id = job.id.clone();
                if !self.send(ClientMessage::TaskStop { job_id }) {
                    self.show_notice("Not connected to the brain: the job was not stopped.");
                    return;
                }
                if let Some(job) = self.job.as_mut() {
                    job.stopping = true;
                }
            }
            UserAction::TaskDismiss => {
                if let Some(job) = self.job.take_if(|job| job.ended()) {
                    self.dismissed_job = Some(job.id);
                }
            }
            UserAction::TaskUndo => {
                let Some(job) = self
                    .job
                    .as_ref()
                    .filter(|job| job.ended() && job.undo && !job.undoing)
                else {
                    return;
                };
                let job_id = job.id.clone();
                if !self.send(ClientMessage::TaskUndo { job_id }) {
                    self.show_notice("Not connected to the brain: nothing was undone.");
                    return;
                }
                if let Some(job) = self.job.as_mut() {
                    job.undoing = true;
                }
            }
            UserAction::MemoryToggle => {
                self.memory.open = !self.memory.open;
                if self.memory.open {
                    self.refresh_memory();
                }
            }
            UserAction::MemoryDelete { memory_id } => {
                if self.memory.deleting.contains(&memory_id) {
                    return;
                }
                if !self.send(ClientMessage::MemoryDelete {
                    memory_id: memory_id.clone(),
                }) {
                    self.show_notice("Not connected to the brain: nothing was deleted.");
                    return;
                }
                self.memory.deleting.insert(memory_id);
            }
            UserAction::Reconnect => {
                if matches!(self.link, LinkPhase::Failed { .. }) {
                    self.link = LinkPhase::Connecting;
                    self.effect(Effect::Reconnect);
                }
            }
            UserAction::RestartBrain => {
                self.link = LinkPhase::BrainStarting;
                self.effect(Effect::RestartBrain);
            }
            UserAction::DismissNotice => self.notice = None,
        }
    }

    /// Expire confirmation cards (the brain has closed them as not allowed) and the tool notice.
    pub fn tick(&mut self, now: u64) {
        self.cards.retain(|card| now < card.deadline);
        if self
            .tool_notice
            .as_ref()
            .is_some_and(|(_, until)| now >= *until)
        {
            self.tool_notice = None;
        }
    }

    // ---- connection ----

    fn on_welcome(&mut self, welcome: Welcome, now: u64) {
        self.link = LinkPhase::Open;
        self.notice = None;
        self.brain_halted = welcome.sync.halted;
        if !welcome.resumed {
            // A new brain session numbers its responses from 1 again and has its own session dollars.
            self.effect(Effect::ResetVoice);
            self.usage = None;
        }
        self.session = welcome.session_id.clone();
        self.welcome = Some(WelcomeInfo {
            provider: welcome.provider.clone(),
            model: welcome.model.clone(),
            in_rate: welcome.audio.in_rate,
            out_rate: welcome.audio.out_rate,
            video: welcome.caps.video,
        });
        self.effect(Effect::ConfigureAudio {
            in_rate: welcome.audio.in_rate,
            out_rate: welcome.audio.out_rate,
        });
        self.set_pace(welcome.sync.pace);
        self.approvals = welcome.sync.approvals.clone().unwrap_or_default();
        // A job outlives the voice session and the socket, so the panel is redrawn from the brain's state.
        self.sync_jobs(&welcome.sync.jobs, now);
        // The confirmations still open replace every card; a window stopped with STOP shows none.
        self.cards.clear();
        if !self.halted() {
            for confirm in welcome.sync.confirms {
                self.open_card(confirm, now);
            }
        }
        self.memory.deleting.clear();
        if self.memory.open {
            self.refresh_memory();
        }
        if matches!(self.share, Source::On { .. }) {
            self.effect(Effect::ForceScreenFrame);
        }
        // End session may have been clicked while the socket was down, so its live.stop never arrived.
        if !self.live_requested && welcome.resumed {
            self.send(ClientMessage::LiveStop);
        }
        // The brain is told the capture state on every welcome, before going live.
        self.send_media_state();
        if self.live_requested && !welcome.resumed {
            self.send(ClientMessage::LiveStart {
                voice: None,
                language: None,
            });
        }
    }

    fn on_socket_lost(&mut self) {
        // The rest of a response cannot arrive on a dead socket, so stop playing it.
        self.effect(Effect::FlushVoiceLocally);
        // Where a job acts is not known any more; a resumed job draws its cursor again at its next step.
        self.hide_cursor();
        // Pieces queued for the dead socket would arrive stale or split across two sockets.
        self.effect(Effect::DropFrames(Kind::Screen));
        self.effect(Effect::DropFrames(Kind::Camera));
        self.effect(Effect::DropSnapshotsSilently);
        // A tool's final phase may have been lost with the socket.
        self.tools.clear();
        self.mic_light_until = 0;
        if let Some(job) = self.job.as_mut() {
            job.undoing = false;
        }
        self.memory.loading = false;
        self.memory.deleting.clear();
    }

    fn set_pace(&mut self, pace: Pace) {
        self.pace = pace;
        self.effect(Effect::SetPace(pace));
        // No frame may reach the brain after it set its source's rate to 0, not even one already queued.
        if pace.screen_fps == 0.0 {
            self.effect(Effect::DropFrames(Kind::Screen));
        }
        if pace.camera_fps == 0.0 {
            self.effect(Effect::DropFrames(Kind::Camera));
        }
    }

    fn send_media_state(&mut self) {
        let size = match &self.share {
            Source::On { size, .. } => *size,
            _ => None,
        };
        self.send(ClientMessage::MediaState {
            mic: if self.live_requested {
                MicState::On
            } else {
                MicState::Muted
            },
            screen: if matches!(self.share, Source::On { .. }) {
                OnOff::On
            } else {
                OnOff::Off
            },
            camera: if matches!(self.camera, Source::On { .. }) {
                OnOff::On
            } else {
                OnOff::Off
            },
            // The desktop picker reports a label and size, without a source kind.
            share: None,
            w: size.map(|(w, _)| w),
            h: size.map(|(_, h)| h),
        });
    }

    // ---- live session ----

    fn on_audio_started(&mut self) {
        if !self.starting {
            // Stop was pressed while audio was opening.
            self.effect(Effect::StopAudio);
            return;
        }
        self.starting = false;
        self.live_requested = true;
        self.notice = None;
        // Start is the user's own go-ahead, so it lifts a STOP pressed before this live run.
        if self.halted() {
            self.resume();
        }
        self.send_media_state();
        self.send(ClientMessage::LiveStart {
            voice: None,
            language: None,
        });
    }

    fn stop(&mut self) {
        let was = self.live_requested || self.starting;
        self.live_requested = false;
        self.starting = false;
        self.release_share();
        self.release_camera();
        // live.stop first: it discards the provider conversation and its images, whereas screen or camera
        // "off" during a live run would make the brain tell the model, which starts a reply.
        self.send(ClientMessage::LiveStop);
        self.send_media_state();
        if was {
            self.effect(Effect::StopAudio);
        }
        self.mic_light_until = 0;
    }

    fn halt(&mut self, reason: String) {
        let sent = self.send(ClientMessage::Halt {
            reason: Some(reason),
        });
        self.halt_requested = true;
        self.effect(Effect::FlushVoiceLocally);
        // Frames pause while stopped; the window stays shared and the camera on until the user ends them.
        self.effect(Effect::DropFrames(Kind::Screen));
        self.effect(Effect::DropFrames(Kind::Camera));
        self.effect(Effect::AbandonSnapshots(SnapshotFailReason::CaptureFailed));
        // The brain closes every open confirmation on halt as not allowed.
        self.cards.clear();
        self.hide_cursor();
        if !sent {
            self.show_notice(
                "Not connected to the brain: STOP silenced this app but could not reach the brain.",
            );
        }
    }

    fn resume(&mut self) {
        self.halt_requested = false;
        self.send(ClientMessage::Resume { reason: None });
        self.notice = None;
    }

    fn send_text(&mut self, text: String) {
        let text = text.trim().to_string();
        if text.is_empty() {
            return;
        }
        if self.halted() {
            self.show_notice("Jarvis is stopped: it does not listen, watch or read. Press Resume, then send again.");
            return;
        }
        if text.chars().count() > 4_000 {
            self.show_notice("The text is longer than 4000 characters; send it in parts.");
            return;
        }
        if !self.send(ClientMessage::Text { text: text.clone() }) {
            self.show_notice("Not connected to the brain: the text was not sent.");
            return;
        }
        self.local_lines += 1;
        let key = format!("typed:{}", self.local_lines);
        self.show_line(key, LineRole::Typed, text, true, false);
    }

    fn can_start_source(&self) -> bool {
        // A control job could click this window, and the user allowed it the screen, mouse and keyboard,
        // not a shared window or the camera: neither starts while one runs (the brain refuses it too).
        self.connected() && self.live_requested && !self.control_running()
    }

    // ---- screen, camera, snapshots ----

    fn on_share_started(&mut self, label: String, width: u32, height: u32) {
        let wanted = self.share == Source::Starting
            && self.live_requested
            && !matches!(self.link, LinkPhase::Failed { .. });
        if !wanted {
            // The session ended, or the connection failed for good, while the picker was open.
            self.share = Source::Off;
            self.effect(Effect::StopShare);
            return;
        }
        self.notice = None;
        self.share = Source::On {
            label,
            size: (width > 0 && height > 0).then_some((width, height)),
        };
        self.screen_frames = 0;
        self.effect(Effect::SetPace(self.pace));
        self.send_media_state();
    }

    fn release_share(&mut self) {
        if !matches!(self.share, Source::On { .. }) {
            return;
        }
        self.share = Source::Off;
        self.effect(Effect::StopShare);
        self.effect(Effect::DropFrames(Kind::Screen));
        self.effect(Effect::AbandonSnapshots(SnapshotFailReason::NotSharing));
    }

    fn on_camera_started(&mut self, label: String) {
        let wanted = self.camera == Source::Starting
            && self.live_requested
            && !matches!(self.link, LinkPhase::Failed { .. });
        if !wanted {
            self.camera = Source::Off;
            self.effect(Effect::StopCamera);
            return;
        }
        // The brain sends no frames to a voice model without vision; the user should not think it sees.
        if self
            .welcome
            .as_ref()
            .is_some_and(|w| w.video == VideoCaps::None)
        {
            self.show_notice(
                "This voice model cannot see images: the camera is on, but Jarvis does not see it.",
            );
        } else {
            self.notice = None;
        }
        self.camera = Source::On { label, size: None };
        self.camera_frames = 0;
        self.effect(Effect::SetPace(self.pace));
        self.send_media_state();
    }

    fn release_camera(&mut self) {
        if !matches!(self.camera, Source::On { .. }) {
            return;
        }
        self.camera = Source::Off;
        self.effect(Effect::StopCamera);
        self.effect(Effect::DropFrames(Kind::Camera));
    }

    fn on_snapshot_request(&mut self, id: u16, source: SnapshotSource) {
        let refusal = if source != SnapshotSource::Screen {
            Err(SnapshotFailReason::CaptureFailed)
        } else {
            self.snapshot_allowed()
        };
        match refusal {
            Ok(()) => self.effect(Effect::TakeSnapshot(id)),
            Err(reason) => {
                self.send(ClientMessage::SnapshotFailed { id, reason });
            }
        }
    }

    // ---- tools ----

    fn on_tool(&mut self, call_id: String, name: String, phase: ToolPhase, text: String, now: u64) {
        if phase == ToolPhase::Start {
            match self.tools.iter_mut().find(|(id, _)| *id == call_id) {
                Some(entry) => entry.1 = name,
                None => self.tools.push((call_id, name)),
            }
            // A running tool replaces a notice still on screen.
            self.tool_notice = None;
            return;
        }
        self.tools.retain(|(id, _)| *id != call_id);
        match phase {
            ToolPhase::Error | ToolPhase::Denied => {
                let what = if phase == ToolPhase::Error {
                    "failed"
                } else {
                    "was refused"
                };
                let text = if text.is_empty() {
                    format!("{name} {what}")
                } else {
                    text
                };
                self.tool_notice = Some((text, now + TOOL_NOTICE_MS));
            }
            _ => {
                if !self.tools.is_empty() {
                    self.tool_notice = None;
                }
            }
        }
    }

    // ---- jobs ----

    #[allow(clippy::too_many_arguments)]
    fn on_task(
        &mut self,
        job_id: String,
        phase: TaskPhase,
        text: String,
        cost_usd: f64,
        access: Access,
        undo: bool,
        dry_run: bool,
        app: Option<String>,
        approval: Option<Approved>,
        now: u64,
    ) {
        if matches!(phase, TaskPhase::Started | TaskPhase::Waiting) {
            let same = self.job.as_ref().filter(|job| job.id == job_id);
            if phase == TaskPhase::Waiting && same.is_some() {
                return;
            }
            // started after waiting keeps the app the waiting phase named.
            let app = app.or_else(|| same.and_then(|job| job.app.clone()));
            self.job = Some(Job {
                id: job_id,
                state: if phase == TaskPhase::Waiting {
                    JobState::Waiting
                } else {
                    JobState::Running
                },
                access,
                dry_run,
                app,
                approval,
                goal: text,
                notes: Vec::new(),
                result: None,
                cost_usd: Some(cost_usd),
                started_at: now,
                elapsed_s: 0.0,
                stopping: false,
                undo: false,
                undoing: false,
                undone_text: None,
            });
            return;
        }
        let Some(job) = self.job.as_mut().filter(|job| job.id == job_id) else {
            return;
        };
        if phase == TaskPhase::Undone {
            if job.ended() && (job.undo || job.undoing) {
                job.undo = false;
                job.undoing = false;
                job.undone_text = Some(text);
            }
            return;
        }
        // Notes come only while the job runs; a job ends from running, or from waiting when not allowed.
        let fits = if phase == TaskPhase::Note {
            job.state == JobState::Running
        } else {
            job.live()
        };
        if !fits {
            return;
        }
        job.cost_usd = Some(cost_usd);
        if phase == TaskPhase::Note {
            job.notes.push(text);
            if job.notes.len() > TASK_NOTES_MAX {
                job.notes.remove(0);
            }
            return;
        }
        job.state = match phase {
            TaskPhase::Done => JobState::Done,
            TaskPhase::Failed => JobState::Failed,
            _ => JobState::Stopped,
        };
        job.result = Some(text);
        job.elapsed_s = now.saturating_sub(job.started_at) as f64 / 1000.0;
        job.stopping = false;
        // A control job cannot be undone, whatever the message says.
        job.undo = undo && job.access != Access::Control;
        if self.cursor_job.as_ref() == Some(&job_id) {
            self.hide_cursor();
        }
    }

    // ---- Jarvis's own cursor ----

    fn on_cursor(&mut self, cursor: Cursor) {
        // Only the running job of this window draws, and nothing while Jarvis is stopped.
        let current = self
            .job
            .as_ref()
            .is_some_and(|job| job.id == cursor.job_id && job.state == JobState::Running);
        if !current || self.halted() {
            return;
        }
        self.cursor_job = Some(cursor.job_id);
        let window = cursor.window.map(|w| ScreenRect {
            x: w.x,
            y: w.y,
            w: w.w,
            h: w.h,
        });
        self.effect(Effect::ShowCursor(CursorDraw {
            x: cursor.x,
            y: cursor.y,
            label: cursor.label,
            mode: cursor.mode,
            window,
        }));
    }

    fn hide_cursor(&mut self) {
        if self.cursor_job.take().is_some() {
            self.effect(Effect::HideCursor);
        }
    }

    fn sync_jobs(&mut self, jobs: &[JobSummary], now: u64) {
        let entry = jobs
            .last()
            .filter(|entry| self.dismissed_job.as_ref() != Some(&entry.job_id));
        // A cursor drawn before the reconnect belongs to a job that ended or will draw again.
        self.hide_cursor();
        let Some(entry) = entry else {
            self.job = None;
            return;
        };
        let known = self.job.take().filter(|job| job.id == entry.job_id);
        let result = match entry.state {
            JobState::Done => entry.summary.clone(),
            JobState::Failed | JobState::Stopped => entry.reason.clone(),
            _ => None,
        };
        let access = entry.access.unwrap_or_default();
        let mut notes = entry
            .notes
            .clone()
            .or_else(|| known.as_ref().map(|j| j.notes.clone()))
            .unwrap_or_default();
        if notes.len() > TASK_NOTES_MAX {
            notes.drain(..notes.len() - TASK_NOTES_MAX);
        }
        self.job = Some(Job {
            id: entry.job_id.clone(),
            state: entry.state,
            access,
            dry_run: entry.dry_run == Some(true),
            app: entry
                .app
                .clone()
                .or_else(|| known.as_ref().and_then(|j| j.app.clone())),
            approval: known.as_ref().and_then(|j| j.approval),
            goal: entry
                .goal
                .clone()
                .or_else(|| known.as_ref().map(|j| j.goal.clone()))
                .unwrap_or_default(),
            notes,
            result,
            cost_usd: entry
                .cost_usd
                .or_else(|| known.as_ref().and_then(|j| j.cost_usd)),
            started_at: now.saturating_sub((entry.elapsed_s * 1000.0) as u64),
            elapsed_s: entry.elapsed_s,
            stopping: false,
            undo: entry.undo == Some(true) && access != Access::Control,
            undoing: false,
            undone_text: known.and_then(|j| j.undone_text),
        });
    }

    // ---- confirmation cards ----

    fn open_card(&mut self, confirm: PendingConfirm, now: u64) {
        self.cards.retain(|card| card.id != confirm.confirm_id);
        if confirm.expires_ms == 0 {
            return;
        }
        let control = confirm.action == CONTROL_ACTION;
        let job = self.job.as_ref().filter(|job| {
            control && Some(&job.id) == confirm.job_id.as_ref() && job.access == Access::Control
        });
        let dry_run = job.is_some_and(|job| job.dry_run);
        let app = job.and_then(|job| job.app.clone());
        let session_option = confirm.offers_session();
        self.cards.push(Card {
            id: confirm.confirm_id,
            action: confirm.action,
            question: confirm.question,
            control,
            dry_run,
            app,
            session_option,
            deadline: now + confirm.expires_ms,
            armed_at: now + CONFIRM_ARM_MS,
            answer: None,
        });
    }

    fn answer_card(
        &mut self,
        confirm_id: String,
        yes: bool,
        via: ReplyVia,
        remember: Option<Remember>,
        now: u64,
    ) {
        let Some(card) = self.cards.iter().find(|card| card.id == confirm_id) else {
            return;
        };
        if card.answer.is_some() || (yes && now < card.armed_at) {
            return;
        }
        // "Allow for this session" exists only as a yes, and only on a card that offers it.
        if remember.is_some() && !(yes && card.session_option) {
            return;
        }
        if !self.send(ClientMessage::ConfirmReply {
            confirm_id: confirm_id.clone(),
            yes,
            via,
            remember,
        }) {
            self.show_notice("Not connected to the brain: your answer was not sent.");
            return;
        }
        if let Some(card) = self.cards.iter_mut().find(|card| card.id == confirm_id) {
            card.answer = Some(yes);
        }
    }

    // ---- memory ----

    fn refresh_memory(&mut self) {
        self.memory.refused = None;
        self.memory.loading = self.send(ClientMessage::MemoryList);
    }

    // ---- transcript ----

    fn on_transcript(&mut self, role: Role, text: String, is_final: bool, turn: u64, cut: bool) {
        let (line_role, name) = match role {
            Role::User => (LineRole::User, "user"),
            Role::Model => (LineRole::Model, "model"),
        };
        let key = format!("{}:{name}:{turn}", self.session);
        // A cut line holds what the user heard; the full text that may come later must not replace it.
        if !cut
            && self
                .lines
                .iter()
                .rev()
                .any(|line| line.key == key && line.cut)
        {
            return;
        }
        self.show_line(key, line_role, text, is_final, cut);
    }

    fn system_line(&mut self, text: String) {
        self.local_lines += 1;
        let key = format!("system:{}", self.local_lines);
        self.show_line(key, LineRole::System, text, true, false);
    }

    fn show_line(&mut self, key: String, role: LineRole, text: String, is_final: bool, cut: bool) {
        if let Some(line) = self.lines.iter_mut().rev().find(|line| line.key == key) {
            line.text = text;
            line.is_final = is_final;
            line.cut |= cut;
            return;
        }
        self.lines.push_back(Line {
            key,
            role,
            text,
            is_final,
            cut,
        });
        while self.lines.len() > TRANSCRIPT_MAX_LINES {
            self.lines.pop_front();
        }
    }
}

// ---- the view: everything the window draws, as plain data ----

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct View {
    /// The state badge: a machine label and the text shown.
    pub badge: Badge,
    pub link: LinkPhase,
    pub notice: Option<String>,
    pub start: Button,
    pub share: SourceView,
    pub camera: SourceView,
    pub wake_visible: bool,
    pub resume_visible: bool,
    /// Shown before Resume at a cost cap: resuming grants one more allowance, which spends money.
    pub cap_question: Option<String>,
    pub halted: bool,
    pub can_type: bool,
    pub mic_on: bool,
    pub cost: Option<CostView>,
    pub control_banner: Option<&'static str>,
    pub tool_status: Option<ToolStatus>,
    pub transcript: Vec<Line>,
    pub job: Option<JobView>,
    pub cards: Vec<CardView>,
    /// The approvals in force, each with a Take back button.
    pub approvals: Vec<ApprovalView>,
    /// The Interrupt button: shown while Jarvis speaks.
    pub interrupt_visible: bool,
    /// A control job waits or runs: the control choice is locked, since changing it restarts the brain.
    pub control_busy: bool,
    pub memory: MemoryView,
    pub stats: String,
    pub keys: Vec<KeyStatus>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Badge {
    pub state: String,
    pub text: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Button {
    pub label: String,
    pub enabled: bool,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct SourceView {
    pub on: bool,
    pub label: Option<String>,
    pub button: Button,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct CostView {
    pub text: String,
    /// "ok", "warn" from 80 % of a cap, "over" at a cap.
    pub level: &'static str,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ToolStatus {
    pub text: String,
    /// "running" or "notice".
    pub kind: &'static str,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct JobView {
    pub id: String,
    pub state: JobState,
    pub state_text: &'static str,
    pub access: Access,
    pub access_text: &'static str,
    /// "in Calendar" for a background control job.
    pub app_text: Option<String>,
    pub goal: String,
    pub meta: String,
    pub notes: Vec<String>,
    pub result: Option<String>,
    pub stop: Option<Button>,
    pub undo: Option<Button>,
    pub undone_text: Option<String>,
    /// The panel of an ended job can be closed.
    pub dismiss: bool,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct CardView {
    pub id: String,
    pub action: String,
    pub control: bool,
    pub title: Option<String>,
    pub question: String,
    pub status: String,
    pub allow_label: &'static str,
    /// "Allow for this session", on a card that offers it; enabled with Allow.
    pub allow_session_label: Option<&'static str>,
    pub allow_enabled: bool,
    pub deny_enabled: bool,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ApprovalView {
    pub access: ConsentAccess,
    /// What it covers and how long, as one line.
    pub text: String,
    pub revoke: Button,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct MemoryView {
    pub open: bool,
    pub status: String,
    pub items: Vec<MemoryItemView>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct MemoryItemView {
    pub memory_id: String,
    pub text: String,
    pub created: String,
    pub deleting: bool,
    pub can_delete: bool,
}

/// The cost meter's text and level for a usage message. A cap of 0 means no cap.
pub fn cost_view(usage: &Usage) -> CostView {
    let usd = |value: f64| format!("${value:.2}");
    let period = |name: &str, used: f64, cap: f64| {
        if cap > 0.0 {
            format!("{name} {} of {}", usd(used), usd(cap))
        } else {
            format!("{name} {} (no cap)", usd(used))
        }
    };
    let ratio = f64::max(
        if usage.cap_hour_usd > 0.0 {
            usage.usd_hour / usage.cap_hour_usd
        } else {
            0.0
        },
        if usage.cap_day_usd > 0.0 {
            usage.usd_today / usage.cap_day_usd
        } else {
            0.0
        },
    );
    let text = [
        format!(
            "{}session {}",
            if usage.estimated { "est. " } else { "" },
            usd(usage.usd_session)
        ),
        period("hour", usage.usd_hour, usage.cap_hour_usd),
        period("today", usage.usd_today, usage.cap_day_usd),
    ]
    .join(" · ");
    let level = if ratio >= 1.0 {
        "over"
    } else if ratio >= COST_WARN_RATIO {
        "warn"
    } else {
        "ok"
    };
    CostView { text, level }
}

/// A memory item's created time (UTC ISO 8601) as "YYYY-MM-DD HH:MM UTC", or as sent when it does not look like one.
pub fn format_created(created: &str) -> String {
    let bytes = created.as_bytes();
    let looks_iso = bytes.len() >= 16
        && bytes[4] == b'-'
        && bytes[7] == b'-'
        && bytes[10] == b'T'
        && bytes[13] == b':'
        && created.ends_with('Z')
        && [0..4, 5..7, 8..10, 11..13, 14..16]
            .iter()
            .all(|r| bytes[r.clone()].iter().all(u8::is_ascii_digit));
    if looks_iso {
        format!("{} {} UTC", &created[..10], &created[11..16])
    } else {
        created.to_string()
    }
}

fn tool_running_text(name: &str) -> String {
    match name {
        "look_closely" => "Looking closely...".into(),
        "run_task" => "Starting a job...".into(),
        "task_status" => "Checking the job...".into(),
        "stop_task" => "Stopping the job...".into(),
        "remember" => "Remembering...".into(),
        other => format!("Running {other}..."),
    }
}

/// Elapsed time as m:ss.
fn minutes_seconds(seconds: f64) -> String {
    let total = seconds.max(0.0).floor() as u64;
    format!("{}:{:02}", total / 60, total % 60)
}

fn live_label(live: LiveState) -> &'static str {
    match live {
        LiveState::Off => "off",
        LiveState::Connecting => "connecting",
        LiveState::Listening => "listening",
        LiveState::Hearing => "hearing",
        LiveState::Thinking => "thinking",
        LiveState::Speaking => "speaking",
        LiveState::Standby => "standby",
        LiveState::Reconnecting => "reconnecting",
        LiveState::Confirm => "confirm",
        LiveState::Question => "question",
        LiveState::Capped => "capped",
        LiveState::Halted => "halted",
    }
}

impl Model {
    pub fn view(&self, now: u64) -> View {
        let connected = self.connected();
        let state = if connected {
            if self.halted() {
                "halted"
            } else {
                live_label(self.live)
            }
        } else {
            match &self.link {
                LinkPhase::BrainStarting => "starting",
                LinkPhase::Connecting => "connecting",
                LinkPhase::Reconnecting { .. } => "reconnecting",
                LinkPhase::Failed { .. } | LinkPhase::BrainDown { .. } => "offline",
                LinkPhase::Open => unreachable!("connected is false"),
            }
        };
        let badge_text = match state {
            "halted" => "stopped: press Resume".to_string(),
            "standby" => "asleep: speak, click or press Space".to_string(),
            "capped" => "capped: cost limit reached, press Resume".to_string(),
            "starting" => "starting the brain".to_string(),
            other => other.to_string(),
        };
        let can_start_source = self.can_start_source();
        let source = |source: &Source,
                      on_label: &str,
                      off_label: &str,
                      starting_label: &str,
                      prefix: &str| {
            let on = matches!(source, Source::On { .. });
            SourceView {
                on,
                label: match source {
                    Source::On { label, .. } => Some(format!("{prefix}{label}")),
                    _ => None,
                },
                button: Button {
                    label: match source {
                        Source::On { .. } => on_label,
                        Source::Starting => starting_label,
                        Source::Off => off_label,
                    }
                    .to_string(),
                    enabled: on || (*source == Source::Off && can_start_source),
                },
            }
        };
        View {
            badge: Badge {
                state: state.to_string(),
                text: badge_text,
            },
            link: self.link.clone(),
            notice: self.notice.clone(),
            start: Button {
                label: if self.live_requested {
                    "End session"
                } else if self.starting {
                    "Starting..."
                } else {
                    "Start"
                }
                .to_string(),
                enabled: !self.starting && (self.live_requested || connected),
            },
            share: source(
                &self.share,
                "Stop sharing",
                "Share window",
                "Choosing...",
                "SHARING: ",
            ),
            camera: source(
                &self.camera,
                "Stop camera",
                "Camera",
                "Opening camera...",
                "CAMERA: ",
            ),
            wake_visible: state == "standby",
            resume_visible: self.halted() || (connected && self.live == LiveState::Capped),
            cap_question: (connected && self.live == LiveState::Capped && !self.halted())
                .then(|| self.cap_question()),
            halted: self.halted(),
            can_type: connected && self.live_requested,
            mic_on: now < self.mic_light_until,
            cost: self.usage.as_ref().map(cost_view),
            control_banner: self.control_running().then(|| {
                if self.job.as_ref().is_some_and(|job| job.dry_run) {
                    DRY_RUN_BANNER_TEXT
                } else {
                    CONTROL_BANNER_TEXT
                }
            }),
            tool_status: self.tool_status(now),
            transcript: self.lines.iter().cloned().collect(),
            job: self.job.as_ref().map(|job| self.job_view(job, now)),
            cards: self
                .cards
                .iter()
                .map(|card| card_view(card, now, connected))
                .collect(),
            approvals: self
                .approvals
                .iter()
                .map(|approval| approval_view(approval, connected))
                .collect(),
            interrupt_visible: self.speaking(),
            control_busy: self.control_busy(),
            memory: self.memory_view(),
            stats: self.stats(),
            keys: self.keys.clone(),
        }
    }

    fn cap_question(&self) -> String {
        match &self.usage {
            Some(u) if u.cap_day_usd > 0.0 && u.usd_today >= u.cap_day_usd => format!(
                "Jarvis stopped at your daily cost limit of ${0:.2}. Resume and allow up to ${0:.2} more today?",
                u.cap_day_usd
            ),
            Some(u) if u.cap_hour_usd > 0.0 && u.usd_hour >= u.cap_hour_usd => format!(
                "Jarvis stopped at your hourly cost limit of ${0:.2}. Resume and allow up to ${0:.2} more this hour?",
                u.cap_hour_usd
            ),
            _ => "Jarvis stopped at a cost limit. Resume and allow it to spend one more allowance of the same size?".into(),
        }
    }

    fn tool_status(&self, now: u64) -> Option<ToolStatus> {
        if let Some((text, until)) = &self.tool_notice
            && now < *until
        {
            return Some(ToolStatus {
                text: text.clone(),
                kind: "notice",
            });
        }
        let (_, name) = self.tools.last()?;
        Some(ToolStatus {
            text: tool_running_text(name),
            kind: "running",
        })
    }

    fn job_view(&self, job: &Job, now: u64) -> JobView {
        let elapsed = if job.live() {
            now.saturating_sub(job.started_at) as f64 / 1000.0
        } else {
            job.elapsed_s
        };
        let mut meta = vec![job.id.clone(), minutes_seconds(elapsed)];
        // The brain's cost is a list-price estimate, so the panel says so.
        if let Some(cost) = job.cost_usd {
            meta.push(format!("est. ${cost:.2}"));
        }
        match job.approval {
            Some(Approved::Session) => meta.push("allowed for this session".into()),
            Some(Approved::Setting) => meta.push("allowed by your settings".into()),
            Some(Approved::Click) | None => {}
        }
        let connected = self.connected();
        JobView {
            id: job.id.clone(),
            state: job.state,
            state_text: match job.state {
                JobState::Waiting => "waiting for your OK",
                JobState::Running => "Working",
                JobState::Done => "Done",
                JobState::Failed => "Failed",
                JobState::Stopped => "Stopped",
            },
            access: job.access,
            access_text: match (job.access, job.dry_run) {
                (Access::Control, true) => "dry run: shows what it would do",
                (Access::Control, false) if job.app.is_some() => {
                    "works in the background with its own cursor"
                }
                (Access::Control, false) => "controls this Mac",
                (Access::Write, _) => "can change files",
                (Access::Read, _) => "read-only",
            },
            app_text: job.app.as_ref().map(|app| format!("in {app}")),
            goal: job.goal.clone(),
            meta: meta.join(" · "),
            notes: job.notes.clone(),
            result: job.result.clone().filter(|r| !r.is_empty()),
            stop: (job.state == JobState::Running).then(|| Button {
                label: if job.stopping {
                    "Stopping..."
                } else {
                    "Stop job"
                }
                .into(),
                enabled: !job.stopping && connected,
            }),
            undo: (job.ended() && (job.undo || job.undoing)).then(|| Button {
                label: if job.undoing {
                    "Undoing..."
                } else {
                    "Undo changes"
                }
                .into(),
                enabled: !job.undoing && connected,
            }),
            undone_text: job.undone_text.clone(),
            dismiss: job.ended(),
        }
    }

    fn memory_view(&self) -> MemoryView {
        let connected = self.connected();
        let memory = &self.memory;
        let status = if let Some(reason) = &memory.refused {
            reason.clone()
        } else {
            match &memory.items {
                None if memory.loading => "Loading...".into(),
                None if connected => String::new(),
                None => "Not connected to the brain.".into(),
                Some(items) if items.is_empty() => "Jarvis remembers nothing yet.".into(),
                Some(items) => format!(
                    "{} {}",
                    items.len(),
                    if items.len() == 1 { "fact" } else { "facts" }
                ),
            }
        };
        MemoryView {
            open: memory.open,
            status,
            items: memory
                .items
                .iter()
                .flatten()
                .map(|item| {
                    let deleting = memory.deleting.contains(&item.memory_id);
                    MemoryItemView {
                        memory_id: item.memory_id.clone(),
                        text: item.text.clone(),
                        created: format_created(&item.created),
                        deleting,
                        can_delete: !deleting && connected,
                    }
                })
                .collect(),
        }
    }

    fn stats(&self) -> String {
        let Some(welcome) = self.welcome.as_ref().filter(|_| self.connected()) else {
            return "not connected".into();
        };
        let device = self
            .device_rate
            .map_or_else(|| "device".to_string(), |r| r.to_string());
        let mut parts = vec![
            format!(
                "RTT {} ms",
                self.rtt_ms
                    .map_or_else(|| "-".to_string(), |ms| format!("{}", ms.round() as i64))
            ),
            format!("underruns {}", self.underruns),
            format!("buffer {} ms", self.buffered_ms),
            format!("mic {device}→{} Hz", welcome.in_rate),
            format!("voice {}→{device} Hz", welcome.out_rate),
        ];
        // Signs of an audio device in trouble (for example after the default device changed).
        if self.mic_dropped > 0 {
            parts.push(format!("mic samples dropped {}", self.mic_dropped));
        }
        if self.render_missed > 0 {
            parts.push(format!("speaker gaps {}", self.render_missed));
        }
        if matches!(self.share, Source::On { .. }) {
            parts.push(format!(
                "screen ≤{} fps, {} frames",
                self.pace.screen_fps, self.screen_frames
            ));
        }
        if matches!(self.camera, Source::On { .. }) {
            parts.push(format!(
                "camera ≤{} fps, {} frames",
                self.pace.camera_fps, self.camera_frames
            ));
        }
        parts.push(format!("{} {}", welcome.provider, welcome.model));
        parts.join(" · ")
    }
}

fn card_view(card: &Card, now: u64, connected: bool) -> CardView {
    let left = card.deadline.saturating_sub(now).div_ceil(1000);
    CardView {
        id: card.id.clone(),
        action: card.action.clone(),
        control: card.control,
        title: card.control.then(|| match (&card.app, card.dry_run) {
            (_, true) => "Jarvis asks to look at your screen (dry run)".to_string(),
            (Some(app), false) => format!("Jarvis asks to work in {app} with its own cursor"),
            (None, false) => "Jarvis asks to control this Mac".to_string(),
        }),
        question: card.question.clone(),
        status: match card.answer {
            Some(true) => "Allowed: starting...".into(),
            Some(false) => "Denied".into(),
            None => format!("{left} s left"),
        },
        allow_label: match (card.session_option, card.control, card.dry_run) {
            (true, _, _) => "Allow once",
            (false, true, true) => "Allow dry run",
            (false, true, false) => "Allow control",
            (false, false, _) => "Allow",
        },
        allow_session_label: card.session_option.then_some("Allow for this session"),
        allow_enabled: card.answer.is_none() && connected && now >= card.armed_at,
        deny_enabled: card.answer.is_none() && connected,
    }
}

fn approval_view(approval: &Approval, connected: bool) -> ApprovalView {
    let what = match approval.access {
        ConsentAccess::Write => "Changing files",
        ConsentAccess::Control => "Using the mouse and keyboard",
    };
    let until = match approval.until {
        ApprovalUntil::BrainStop => "allowed until the brain stops",
        ApprovalUntil::Setting => "allowed by your settings",
    };
    ApprovalView {
        access: approval.access,
        text: format!("{what}: {} ({until})", approval.text),
        revoke: Button {
            label: "Take back".into(),
            enabled: connected,
        },
    }
}
