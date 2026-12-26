//! JSON text messages of protocol/jarvis.v1.json. Every message is an object whose "type" selects
//! one variant. Unknown fields are ignored, as the protocol requires of receivers.

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

pub const PROTOCOL_VERSION: u32 = 1;

// ---- shared values ----

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ClientKind {
    Web,
    Mac,
    Desktop,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ClientTool {
    pub name: String,
    pub description: String,
    pub parameters: Value,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ClientInfo {
    pub kind: ClientKind,
    pub version: String,
    pub tools: Vec<ClientTool>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum MicState {
    On,
    Muted,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum OnOff {
    On,
    Off,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ShareKind {
    Window,
    Screen,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum PlaybackState {
    Done,
    Flushed,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ReplyVia {
    Click,
    Key,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum QuestionVia {
    Typed,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SnapshotFailReason {
    NotSharing,
    CaptureFailed,
}

/// Frame pacing (capture.pace and welcome.sync.pace).
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct Pace {
    pub screen_fps: f64,
    pub camera_fps: f64,
    pub heartbeat_s: f64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Tier {
    Voice,
    Click,
}

/// An answer a confirmation card offers besides Deny (confirmOptions).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ConfirmOption {
    Once,
    Session,
}

/// confirm.reply remember: "Allow for this session".
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Remember {
    Session,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PendingConfirm {
    pub confirm_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub job_id: Option<String>,
    pub action: String,
    pub detail: String,
    pub question: String,
    pub tier: Tier,
    pub expires_ms: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub options: Option<Vec<ConfirmOption>>,
}

impl PendingConfirm {
    /// Whether the card offers "Allow for this session".
    pub fn offers_session(&self) -> bool {
        self.options
            .as_ref()
            .is_some_and(|options| options.contains(&ConfirmOption::Session))
    }
}

/// The access level an approval covers.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ConsentAccess {
    Write,
    Control,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ApprovalUntil {
    /// Given with "Allow for this session".
    BrainStop,
    /// The brain was started with the approval setting never.
    Setting,
}

/// One approval in force (approvals, welcome.sync).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Approval {
    pub access: ConsentAccess,
    pub until: ApprovalUntil,
    pub text: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub app: Option<String>,
}

/// How a write or control job was allowed (task.approval).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Approved {
    Click,
    Session,
    Setting,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum ControlMode {
    DryRun,
    Background,
    Drive,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CursorPhase {
    Begin,
    End,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CursorOutcome {
    Done,
    Refused,
    Failed,
}

/// The target app's front window of a background control job, in global points.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct CursorWindow {
    pub id: u64,
    pub app: String,
    pub bundle_id: String,
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}

/// Where a control job acts. x and y are global points: origin at the top-left corner of the main
/// display, y down.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Cursor {
    pub job_id: String,
    pub phase: CursorPhase,
    pub mode: ControlMode,
    pub x: f64,
    pub y: f64,
    pub label: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub outcome: Option<CursorOutcome>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub window: Option<CursorWindow>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PendingQuestion {
    pub question_id: String,
    pub job_id: String,
    pub text: String,
    pub expires_ms: u64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum JobState {
    Running,
    Waiting,
    Done,
    Failed,
    Stopped,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Access {
    #[default]
    Read,
    Write,
    Control,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct JobSummary {
    pub job_id: String,
    pub state: JobState,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub access: Option<Access>,
    pub elapsed_s: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub goal: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub notes: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub summary: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cost_usd: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub undo: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub dry_run: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub app: Option<String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemorySource {
    UserSpeech,
    Conductor,
    WorkerProposal,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MemoryItem {
    pub memory_id: String,
    pub text: String,
    pub source: MemorySource,
    pub created: String,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Sync {
    pub confirms: Vec<PendingConfirm>,
    pub questions: Vec<PendingQuestion>,
    pub jobs: Vec<JobSummary>,
    pub halted: bool,
    pub pace: Pace,
    /// Absent from brains that have no approvals.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub approvals: Option<Vec<Approval>>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct AudioRates {
    pub in_rate: u32,
    pub out_rate: u32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum VideoCaps {
    Frames,
    Images,
    None,
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct Caps {
    pub video: VideoCaps,
    pub max_fps: f64,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Welcome {
    pub v: u32,
    pub session_id: String,
    pub resumed: bool,
    pub provider: String,
    pub model: String,
    pub voice: String,
    pub audio: AudioRates,
    pub caps: Caps,
    pub sync: Sync,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum LiveState {
    Off,
    Connecting,
    Listening,
    Hearing,
    Thinking,
    Speaking,
    Standby,
    Reconnecting,
    Confirm,
    Question,
    Capped,
    Halted,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum WorkerState {
    Idle,
    Running,
    Waiting,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    User,
    Model,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum SnapshotSource {
    Screen,
    Camera,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ToolPhase {
    Start,
    Ok,
    Error,
    Denied,
    Cancelled,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum TaskPhase {
    Started,
    Note,
    Waiting,
    Done,
    Failed,
    Stopped,
    Undone,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ConfirmOutcome {
    Yes,
    No,
    Timeout,
    Halt,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum QuestionOutcome {
    Answered,
    Timeout,
    Halt,
    Cancelled,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "action", rename_all = "lowercase")]
pub enum HistoryRequest {
    List {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        query: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        offset: Option<u32>,
    },
    Open {
        chat: String,
    },
    Rename {
        chat: String,
        title: String,
    },
    Delete {
        chat: String,
    },
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryItem {
    pub id: String,
    pub title: String,
    pub updated: f64,
    pub count: u64,
    pub pictures: bool,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryLine {
    pub id: String,
    pub role: String,
    pub text: String,
    pub cut: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub image: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct FrameArea {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}

// ---- client to brain ----

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type")]
pub enum ClientMessage {
    #[serde(rename = "hello")]
    Hello {
        v: u32,
        token: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        session_id: Option<String>,
        client: ClientInfo,
        mic_rates: Vec<u32>,
    },
    #[serde(rename = "live.start")]
    LiveStart {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        voice: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        language: Option<String>,
    },
    #[serde(rename = "live.stop")]
    LiveStop,
    #[serde(rename = "text")]
    Text { text: String },
    #[serde(rename = "media.state")]
    MediaState {
        mic: MicState,
        screen: OnOff,
        camera: OnOff,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        share: Option<ShareKind>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        w: Option<u32>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        h: Option<u32>,
    },
    #[serde(rename = "playback")]
    Playback {
        response: u16,
        played_ms: u64,
        state: PlaybackState,
        underruns: u64,
        /// The output delay after the report, so the brain's echo guard knows how long Jarvis still
        /// sounds. Absent when the client has no audio output to measure.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        latency_ms: Option<u32>,
    },
    #[serde(rename = "confirm.reply")]
    ConfirmReply {
        confirm_id: String,
        yes: bool,
        via: ReplyVia,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        remember: Option<Remember>,
    },
    #[serde(rename = "question.reply")]
    QuestionReply {
        question_id: String,
        text: String,
        via: QuestionVia,
    },
    #[serde(rename = "task.steer")]
    TaskSteer { job_id: String, text: String },
    #[serde(rename = "task.stop")]
    TaskStop { job_id: String },
    #[serde(rename = "task.undo")]
    TaskUndo { job_id: String },
    /// Take approvals back: of one access level, or of both when None.
    #[serde(rename = "approval.revoke")]
    ApprovalRevoke {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        access: Option<ConsentAccess>,
    },
    /// Stop the reply being spoken now, like a spoken barge-in; not a halt.
    #[serde(rename = "interrupt")]
    Interrupt,
    #[serde(rename = "memory.list")]
    MemoryList,
    #[serde(rename = "memory.delete")]
    MemoryDelete { memory_id: String },
    #[serde(rename = "halt")]
    Halt {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        reason: Option<String>,
    },
    #[serde(rename = "resume")]
    Resume {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        reason: Option<String>,
    },
    #[serde(rename = "wake")]
    Wake {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        reason: Option<String>,
    },
    #[serde(rename = "ping")]
    Ping { t_us: u64 },
    #[serde(rename = "client.result")]
    ClientResult {
        call_id: String,
        ok: bool,
        output: Value,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        error: Option<String>,
    },
    #[serde(rename = "snapshot.failed")]
    SnapshotFailed { id: u16, reason: SnapshotFailReason },
    #[serde(rename = "history.request")]
    HistoryRequest {
        request: String,
        #[serde(flatten)]
        action: HistoryRequest,
    },
    #[serde(rename = "model.download")]
    ModelDownload { id: String },
    #[serde(rename = "model.cancel")]
    ModelCancel { id: String },
}

impl ClientMessage {
    pub fn to_json(&self) -> String {
        // Every field is a plain value, so serialisation cannot fail.
        serde_json::to_string(self).expect("client messages always serialise")
    }
}

// ---- brain to client ----

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type")]
pub enum BrainMessage {
    #[serde(rename = "welcome")]
    Welcome(Welcome),
    #[serde(rename = "state")]
    State {
        live: LiveState,
        worker: WorkerState,
        halted: bool,
    },
    #[serde(rename = "transcript")]
    Transcript {
        role: Role,
        text: String,
        #[serde(rename = "final")]
        is_final: bool,
        turn: u64,
        #[serde(default, skip_serializing_if = "std::ops::Not::not")]
        cut: bool,
    },
    #[serde(rename = "audio.begin")]
    AudioBegin { response: u16 },
    #[serde(rename = "audio.flush")]
    AudioFlush { response: u16 },
    #[serde(rename = "audio.end")]
    AudioEnd { response: u16, total_samples: u64 },
    #[serde(rename = "capture.pace")]
    CapturePace(Pace),
    #[serde(rename = "snapshot.request")]
    SnapshotRequest { id: u16, source: SnapshotSource },
    #[serde(rename = "snapshot.cancel")]
    SnapshotCancel { id: u16 },
    #[serde(rename = "tool")]
    Tool {
        call_id: String,
        name: String,
        phase: ToolPhase,
        text: String,
    },
    #[serde(rename = "task")]
    Task {
        job_id: String,
        phase: TaskPhase,
        text: String,
        cost_usd: f64,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        access: Option<Access>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        undo: Option<bool>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        dry_run: Option<bool>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        app: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        approval: Option<Approved>,
    },
    #[serde(rename = "confirm.request")]
    ConfirmRequest(PendingConfirm),
    #[serde(rename = "confirm.closed")]
    ConfirmClosed {
        confirm_id: String,
        outcome: ConfirmOutcome,
        by: String,
    },
    #[serde(rename = "approvals")]
    Approvals { approvals: Vec<Approval> },
    #[serde(rename = "cursor")]
    Cursor(Cursor),
    #[serde(rename = "question")]
    Question(PendingQuestion),
    #[serde(rename = "question.closed")]
    QuestionClosed {
        question_id: String,
        outcome: QuestionOutcome,
    },
    #[serde(rename = "memory.added")]
    MemoryAdded {
        memory_id: String,
        text: String,
        source: MemorySource,
    },
    #[serde(rename = "memory.items")]
    MemoryItems { items: Vec<MemoryItem> },
    #[serde(rename = "history.result")]
    HistoryResult {
        request: String,
        action: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        chat: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        error: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        more: Option<bool>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        items: Option<Vec<HistoryItem>>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        line: Option<HistoryLine>,
    },
    #[serde(rename = "job.frame")]
    JobFrame {
        job_id: String,
        step: u64,
        media_type: String,
        data: String,
        area: FrameArea,
    },
    #[serde(rename = "model.progress")]
    ModelProgress {
        id: String,
        state: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        bytes: Option<u64>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        total_bytes: Option<u64>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        message: Option<String>,
    },
    #[serde(rename = "usage")]
    Usage {
        usd_session: f64,
        usd_hour: f64,
        usd_today: f64,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        usd_today_by_role: Option<std::collections::BTreeMap<String, f64>>,
        cap_hour_usd: f64,
        cap_day_usd: f64,
        estimated: bool,
    },
    #[serde(rename = "error")]
    Error {
        code: String,
        message: String,
        fatal: bool,
    },
    #[serde(rename = "pong")]
    Pong { t_us: u64 },
    #[serde(rename = "client.call")]
    ClientCall {
        call_id: String,
        name: String,
        args: Map<String, Value>,
        deadline_s: f64,
    },
}

/// Why a brain text message could not be used.
#[derive(Debug)]
pub enum ParseError {
    /// Not JSON, or not an object with a string "type".
    NotAMessage(String),
    /// A message type this client does not know; a newer brain may send it.
    UnknownType(String),
    /// A known type whose fields do not match the protocol.
    Invalid { kind: String, reason: String },
}

impl std::fmt::Display for ParseError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ParseError::NotAMessage(reason) => write!(f, "not a protocol message: {reason}"),
            ParseError::UnknownType(kind) => write!(f, "unknown message type \"{kind}\""),
            ParseError::Invalid { kind, reason } => {
                write!(f, "invalid \"{kind}\" message: {reason}")
            }
        }
    }
}

impl std::error::Error for ParseError {}

/// The brain message types this client reads. The settings family is not among them yet: this app
/// has no settings screen, so those messages are logged and dropped as unknown.
const BRAIN_TYPES: [&str; 26] = [
    "welcome",
    "state",
    "transcript",
    "audio.begin",
    "audio.flush",
    "audio.end",
    "capture.pace",
    "snapshot.request",
    "snapshot.cancel",
    "tool",
    "task",
    "confirm.request",
    "confirm.closed",
    "approvals",
    "cursor",
    "question",
    "question.closed",
    "memory.added",
    "memory.items",
    "history.result",
    "job.frame",
    "model.progress",
    "usage",
    "error",
    "pong",
    "client.call",
];

impl BrainMessage {
    /// Parse one text frame from the brain.
    pub fn parse(text: &str) -> Result<BrainMessage, ParseError> {
        let value: Value =
            serde_json::from_str(text).map_err(|err| ParseError::NotAMessage(err.to_string()))?;
        let kind = match value.get("type") {
            Some(Value::String(kind)) => kind.clone(),
            _ => return Err(ParseError::NotAMessage("no string \"type\"".into())),
        };
        if !BRAIN_TYPES.contains(&kind.as_str()) {
            return Err(ParseError::UnknownType(kind));
        }
        serde_json::from_value(value).map_err(|err| ParseError::Invalid {
            kind,
            reason: err.to_string(),
        })
    }
}
