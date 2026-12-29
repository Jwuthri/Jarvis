import Foundation

// The JSON messages of protocol/jarvis.v1.json. Field names follow the wire (snake_case) through
// CodingKeys. Fields whose set of values may grow in a minor version (states, phases, codes) are kept as
// String, so that a newer brain never makes a message undecodable; the model interprets them.

public let protocolVersion = 1

// MARK: - Shared parts

public struct CapturePace: Codable, Sendable, Equatable {
    public var screenFps: Double
    public var cameraFps: Double
    public var heartbeatS: Double

    public init(screenFps: Double, cameraFps: Double, heartbeatS: Double) {
        self.screenFps = screenFps
        self.cameraFps = cameraFps
        self.heartbeatS = heartbeatS
    }

    /// No frames: the pace before the first welcome.
    public static let paused = CapturePace(screenFps: 0, cameraFps: 0, heartbeatS: 30)

    enum CodingKeys: String, CodingKey {
        case screenFps = "screen_fps", cameraFps = "camera_fps", heartbeatS = "heartbeat_s"
    }
}

public struct PendingConfirm: Codable, Sendable, Equatable {
    public var confirmId: String
    public var jobId: String?
    public var action: String
    public var detail: String
    public var question: String
    public var tier: String
    public var expiresMs: Int
    /// The answers besides Deny: absent for one Allow button, ["once", "session"] for "Allow once" and
    /// "Allow for this session".
    public var options: [String]?

    enum CodingKeys: String, CodingKey {
        case confirmId = "confirm_id", jobId = "job_id", action, detail, question, tier, expiresMs = "expires_ms", options
    }
}

public struct PendingQuestion: Codable, Sendable, Equatable {
    public var questionId: String
    public var jobId: String
    public var text: String
    public var expiresMs: Int

    enum CodingKeys: String, CodingKey {
        case questionId = "question_id", jobId = "job_id", text, expiresMs = "expires_ms"
    }
}

public struct JobSummary: Codable, Sendable, Equatable {
    public var jobId: String
    public var state: String
    public var access: String?
    public var elapsedS: Double
    public var goal: String?
    public var notes: [String]?
    public var summary: String?
    public var reason: String?
    public var costUsd: Double?
    public var undo: Bool?
    public var dryRun: Bool?
    /// The one app a control job of a brain in background mode works in.
    public var app: String?

    enum CodingKeys: String, CodingKey {
        case jobId = "job_id", state, access, elapsedS = "elapsed_s", goal, notes, summary, reason
        case costUsd = "cost_usd", undo, dryRun = "dry_run", app
    }
}

/// One approval in force: a permission given with "Allow for this session" (until "brain_stop"), or the
/// brain's approval setting "never" (until "setting"). text says what it covers.
public struct Approval: Codable, Sendable, Equatable {
    public var access: String
    public var until: String
    public var text: String
    public var app: String?

    public init(access: String, until: String, text: String, app: String? = nil) {
        self.access = access
        self.until = until
        self.text = text
        self.app = app
    }
}

public struct MemoryItem: Codable, Sendable, Equatable, Identifiable {
    public var memoryId: String
    public var text: String
    public var source: String
    public var created: String

    public var id: String { memoryId }

    enum CodingKeys: String, CodingKey {
        case memoryId = "memory_id", text, source, created
    }
}

public struct WelcomeSync: Codable, Sendable, Equatable {
    public var confirms: [PendingConfirm]
    public var questions: [PendingQuestion]
    public var jobs: [JobSummary]
    public var halted: Bool
    public var pace: CapturePace
    public var approvals: [Approval]?
}

public struct AudioRates: Codable, Sendable, Equatable {
    public var inRate: Int
    public var outRate: Int
    /// The brain cancels the echo itself from kind-6 (played) frames; nil from a brain that cannot.
    public var echoCancel: Bool?

    public init(inRate: Int, outRate: Int, echoCancel: Bool? = nil) {
        self.inRate = inRate
        self.outRate = outRate
        self.echoCancel = echoCancel
    }

    enum CodingKeys: String, CodingKey {
        case inRate = "in_rate", outRate = "out_rate", echoCancel = "echo_cancel"
    }
}

public struct VideoCaps: Codable, Sendable, Equatable {
    public var video: String
    public var maxFps: Double
    public var history: Bool?
    public var onDemand: Bool?

    enum CodingKeys: String, CodingKey {
        case video, maxFps = "max_fps", history, onDemand = "on_demand"
    }
}

public struct ClientInfo: Codable, Sendable, Equatable {
    public var kind: String
    public var version: String
    public var tools: [ClientTool]

    public init(kind: String, version: String, tools: [ClientTool]) {
        self.kind = kind
        self.version = version
        self.tools = tools
    }
}

public struct ClientTool: Codable, Sendable, Equatable {
    public var name: String
    public var description: String
    public var parameters: JSONValue
}

// MARK: - Client to brain

public struct Hello: Codable, Sendable, Equatable {
    public var v: Int
    public var token: String
    public var sessionId: String?
    public var client: ClientInfo
    public var micRates: [Int]

    public init(v: Int, token: String, sessionId: String?, client: ClientInfo, micRates: [Int]) {
        self.v = v
        self.token = token
        self.sessionId = sessionId
        self.client = client
        self.micRates = micRates
    }

    enum CodingKeys: String, CodingKey {
        case v, token, sessionId = "session_id", client, micRates = "mic_rates"
    }
}

public struct LiveStart: Codable, Sendable, Equatable {
    public var voice: String?
    public var language: String?
    public var fresh: Bool?
    public var chat: String?
    public var temporary: Bool?

    public init(voice: String? = nil, language: String? = nil, fresh: Bool? = nil, chat: String? = nil, temporary: Bool? = nil) {
        self.voice = voice
        self.language = language
        self.fresh = fresh
        self.chat = chat
        self.temporary = temporary
    }
}

public struct TextInput: Codable, Sendable, Equatable {
    public var text: String
    public var image: Data? = nil
}

public struct MediaState: Codable, Sendable, Equatable {
    public var mic: String
    public var screen: String
    public var camera: String
    public var w: Int?
    public var h: Int?
    /// "window" or "screen" (a whole display) while the screen is on.
    public var share: String?

    public init(mic: String, screen: String, camera: String, w: Int? = nil, h: Int? = nil, share: String? = nil) {
        self.mic = mic
        self.screen = screen
        self.camera = camera
        self.w = w
        self.h = h
        self.share = share
    }
}

public struct Playback: Codable, Sendable, Equatable {
    public var response: Int
    public var playedMs: Int
    public var state: String
    public var underruns: Int
    /// The output delay after the player, so the brain's echo guard knows how long Jarvis still sounds
    /// after this report. Set only on reports from a running audio engine.
    public var latencyMs: Int?

    public static let maxLatencyMs = 1000

    public init(response: Int, playedMs: Int, state: String, underruns: Int, latencyMs: Int? = nil) {
        self.response = response
        self.playedMs = playedMs
        self.state = state
        self.underruns = underruns
        self.latencyMs = latencyMs
    }

    /// An output latency in seconds as whole milliseconds for `latencyMs`, at most `maxLatencyMs`; nil
    /// when the value is not a finite, non-negative number.
    public static func latencyMs(seconds: Double) -> Int? {
        guard seconds.isFinite, seconds >= 0 else { return nil }
        return Int(min(Double(maxLatencyMs), (seconds * 1000).rounded()))
    }

    enum CodingKeys: String, CodingKey {
        case response, playedMs = "played_ms", state, underruns, latencyMs = "latency_ms"
    }
}

public struct ConfirmReply: Codable, Sendable, Equatable {
    public var confirmId: String
    public var yes: Bool
    public var via: String
    /// "session": the "Allow for this session" button (only with yes, on a card that offers it).
    public var remember: String?

    enum CodingKeys: String, CodingKey {
        case confirmId = "confirm_id", yes, via, remember
    }
}

/// Take approvals back: of one access level ("write" or "control"), or of both when access is nil.
public struct ApprovalRevoke: Codable, Sendable, Equatable {
    public var access: String?

    public init(access: String?) {
        self.access = access
    }
}

public struct QuestionReply: Codable, Sendable, Equatable {
    public var questionId: String
    public var text: String
    public var via: String

    enum CodingKeys: String, CodingKey {
        case questionId = "question_id", text, via
    }
}

public struct JobText: Codable, Sendable, Equatable {
    public var jobId: String
    public var text: String

    enum CodingKeys: String, CodingKey {
        case jobId = "job_id", text
    }
}

public struct JobRef: Codable, Sendable, Equatable {
    public var jobId: String

    enum CodingKeys: String, CodingKey {
        case jobId = "job_id"
    }
}

public struct MemoryRef: Codable, Sendable, Equatable {
    public var memoryId: String

    enum CodingKeys: String, CodingKey {
        case memoryId = "memory_id"
    }
}

/// A model of this Mac, by its catalogue id: the user's Download or Cancel click.
public struct ModelRef: Codable, Sendable, Equatable {
    public var id: String

    public init(id: String) {
        self.id = id
    }
}

/// A download of a model of this Mac: "downloading", "done", "cancelled" or "failed" (with the brain's sentence).
public struct ModelProgress: Codable, Sendable, Equatable {
    public var id: String
    public var state: String
    public var bytes: Int?
    public var totalBytes: Int?
    public var message: String?

    enum CodingKeys: String, CodingKey {
        case id, state, bytes, totalBytes = "total_bytes", message
    }

    public init(id: String, state: String, bytes: Int? = nil, totalBytes: Int? = nil, message: String? = nil) {
        self.id = id
        self.state = state
        self.bytes = bytes
        self.totalBytes = totalBytes
        self.message = message
    }
}

public struct Reason: Codable, Sendable, Equatable {
    public var reason: String?

    public init(reason: String? = nil) {
        self.reason = reason
    }
}

public struct Clock: Codable, Sendable, Equatable {
    public var tUs: Int

    public init(tUs: Int) {
        self.tUs = tUs
    }

    enum CodingKeys: String, CodingKey {
        case tUs = "t_us"
    }
}

public struct ClientResult: Codable, Sendable, Equatable {
    public var callId: String
    public var ok: Bool
    public var output: JSONValue
    public var error: String?

    enum CodingKeys: String, CodingKey {
        case callId = "call_id", ok, output, error
    }

    public init(callId: String, ok: Bool, output: JSONValue, error: String?) {
        self.callId = callId
        self.ok = ok
        self.output = output
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        callId = try container.decode(String.self, forKey: .callId)
        ok = try container.decode(Bool.self, forKey: .ok)
        // "output" is required but may be null, which decodeIfPresent would read as absent.
        guard container.contains(.output) else {
            throw DecodingError.keyNotFound(CodingKeys.output, .init(codingPath: container.codingPath, debugDescription: "output is required"))
        }
        output = try container.decode(JSONValue.self, forKey: .output)
        error = try container.decodeIfPresent(String.self, forKey: .error)
    }
}

public struct SnapshotFailed: Codable, Sendable, Equatable {
    public var id: Int
    public var reason: String

    public init(id: Int, reason: String) {
        self.id = id
        self.reason = reason
    }
}

/// Every client to brain message.
public enum ClientMessage: Sendable, Equatable {
    case hello(Hello)
    case liveStart(LiveStart)
    case liveStop
    case text(TextInput)
    case mediaState(MediaState)
    case playback(Playback)
    case confirmReply(ConfirmReply)
    case questionReply(QuestionReply)
    case taskSteer(JobText)
    case taskStop(JobRef)
    case taskUndo(JobRef)
    /// Stop the reply being spoken now, as a spoken interruption does; not a halt.
    case interrupt
    case approvalRevoke(ApprovalRevoke)
    case memoryList
    case historyRequest(HistoryRequest)
    case memoryDelete(MemoryRef)
    case halt(Reason)
    case resume(Reason)
    case wake(Reason)
    case ping(Clock)
    case clientResult(ClientResult)
    case snapshotFailed(SnapshotFailed)
    /// The user's Download click on a model of this Mac.
    case modelDownload(ModelRef)
    /// The user's Cancel click on a download.
    case modelCancel(ModelRef)
    /// A whole settings.apply, kept as JSON: the app changes only the fields it shows.
    case settingsApply(JSONValue)

    public static let allTypes: Set<String> = [
        "history.request",
        "hello", "live.start", "live.stop", "text", "media.state", "playback", "confirm.reply", "question.reply",
        "task.steer", "task.stop", "task.undo", "interrupt", "approval.revoke", "memory.list", "memory.delete", "halt",
        "resume", "wake", "ping", "client.result", "snapshot.failed", "model.download", "model.cancel", "settings.apply",
    ]

    /// Schema messages this client never sends.
    public static let unsentTypes: Set<String> = []

    public var type: String {
        switch self {
        case .hello: "hello"
        case .liveStart: "live.start"
        case .liveStop: "live.stop"
        case .text: "text"
        case .mediaState: "media.state"
        case .playback: "playback"
        case .confirmReply: "confirm.reply"
        case .questionReply: "question.reply"
        case .taskSteer: "task.steer"
        case .taskStop: "task.stop"
        case .taskUndo: "task.undo"
        case .interrupt: "interrupt"
        case .approvalRevoke: "approval.revoke"
        case .memoryList: "memory.list"
        case .historyRequest: "history.request"
        case .memoryDelete: "memory.delete"
        case .halt: "halt"
        case .resume: "resume"
        case .wake: "wake"
        case .ping: "ping"
        case .clientResult: "client.result"
        case .snapshotFailed: "snapshot.failed"
        case .modelDownload: "model.download"
        case .modelCancel: "model.cancel"
        case .settingsApply: "settings.apply"
        }
    }
}

// MARK: - Brain to client

public struct Welcome: Codable, Sendable, Equatable {
    public var v: Int
    public var sessionId: String
    public var resumed: Bool
    public var provider: String
    public var model: String
    public var voice: String
    public var audio: AudioRates
    public var caps: VideoCaps
    public var sync: WelcomeSync

    enum CodingKeys: String, CodingKey {
        case v, sessionId = "session_id", resumed, provider, model, voice, audio, caps, sync
    }
}

public struct BrainState: Codable, Sendable, Equatable {
    public var live: String
    public var worker: String
    public var halted: Bool
}

public struct InsightPanel: Codable, Sendable, Equatable {
    public var title: String
    public var kind: String
    public var rows: [[String]]

    public var valid: Bool {
        ["chart", "table"].contains(kind) && title.count <= 80 && (1...20).contains(rows.count)
            && rows.allSatisfy { row in
                row.count == 2 && row.allSatisfy { $0.count <= 360 }
                    && (kind != "chart" || Double(row[1])?.isFinite == true)
            }
    }
}

public struct Transcript: Codable, Sendable, Equatable {
    public var panel: InsightPanel? = nil
    public var role: String
    public var text: String
    public var final: Bool
    public var turn: Int
    public var cut: Bool?
    public var image: Data? = nil
}

public struct ResponseRef: Codable, Sendable, Equatable {
    public var response: Int
}

public struct AudioEnd: Codable, Sendable, Equatable {
    public var response: Int
    public var totalSamples: Int

    enum CodingKeys: String, CodingKey {
        case response, totalSamples = "total_samples"
    }
}

public struct SnapshotRequest: Codable, Sendable, Equatable {
    public var id: Int
    public var source: String
}

public struct SnapshotRef: Codable, Sendable, Equatable {
    public var id: Int
}

public struct ToolProgress: Codable, Sendable, Equatable {
    public var callId: String
    public var name: String
    public var phase: String
    public var text: String

    enum CodingKeys: String, CodingKey {
        case callId = "call_id", name, phase, text
    }
}

public struct TaskProgress: Codable, Sendable, Equatable {
    public var jobId: String
    public var phase: String
    public var text: String
    public var costUsd: Double
    public var access: String?
    public var undo: Bool?
    public var dryRun: Bool?
    /// The one app a control job of a brain in background mode works in (on waiting and started).
    public var app: String?
    /// How a started write or control job was allowed: "click", "session" or "setting".
    public var approval: String?

    enum CodingKeys: String, CodingKey {
        case jobId = "job_id", phase, text, costUsd = "cost_usd", access, undo, dryRun = "dry_run", app, approval
    }
}

public struct Approvals: Codable, Sendable, Equatable {
    public var approvals: [Approval]
}

/// Where a control job acts, so the app can draw Jarvis's own cursor. x and y are global points with the
/// origin at the top-left corner of the main display, y down.
public struct CursorEvent: Codable, Sendable, Equatable {
    public var jobId: String
    public var phase: String
    public var mode: String
    public var x: Double
    public var y: Double
    public var label: String
    /// What the action is on and what was expected of it, when the voice acts itself.
    public var about: String?
    public var outcome: String?
    public var window: CursorWindow?

    enum CodingKeys: String, CodingKey {
        case jobId = "job_id", phase, mode, x, y, label, about, outcome, window
    }
}

/// A screenshot a control job kept: the JPEG its model sees, and the area it shows in global points (the
/// main display, or the target's window in background mode). Held in memory for the current job only.
public struct JobFrame: Codable, Sendable, Equatable {
    public var jobId: String
    public var step: Int
    public var mediaType: String
    /// The JPEG bytes (base64 on the wire).
    public var data: Data
    public var area: FrameArea

    enum CodingKeys: String, CodingKey {
        case jobId = "job_id", step, mediaType = "media_type", data, area
    }
}

public struct FrameArea: Codable, Sendable, Equatable {
    public var x: Double
    public var y: Double
    public var w: Double
    public var h: Double
}

/// The target app's front window of a background control job, its bounds in the same global points.
public struct CursorWindow: Codable, Sendable, Equatable {
    public var id: Int
    public var app: String
    public var bundleId: String
    public var x: Double
    public var y: Double
    public var w: Double
    public var h: Double

    enum CodingKeys: String, CodingKey {
        case id, app, bundleId = "bundle_id", x, y, w, h
    }
}

public struct ConfirmClosed: Codable, Sendable, Equatable {
    public var confirmId: String
    public var outcome: String
    public var by: String

    enum CodingKeys: String, CodingKey {
        case confirmId = "confirm_id", outcome, by
    }
}

public struct QuestionClosed: Codable, Sendable, Equatable {
    public var questionId: String
    public var outcome: String

    enum CodingKeys: String, CodingKey {
        case questionId = "question_id", outcome
    }
}

public struct MemoryAdded: Codable, Sendable, Equatable {
    public var memoryId: String
    public var text: String
    public var source: String

    enum CodingKeys: String, CodingKey {
        case memoryId = "memory_id", text, source
    }
}

public struct MemoryItems: Codable, Sendable, Equatable {
    public var items: [MemoryItem]
}

public struct Usage: Codable, Sendable, Equatable {
    public var usdSession: Double
    public var usdHour: Double
    public var usdToday: Double
    public var capHourUsd: Double
    public var capDayUsd: Double
    public var estimated: Bool
    /// Today's dollars by the role that spent them (voice, talk, vision, worker, control, summary, or
    /// "unknown" for what was spent before the split was kept); they add up to `usdToday`. Nil from a
    /// brain that does not split.
    public var usdTodayByRole: [String: Double]?

    public init(
        usdSession: Double, usdHour: Double, usdToday: Double, capHourUsd: Double, capDayUsd: Double, estimated: Bool,
        usdTodayByRole: [String: Double]? = nil
    ) {
        self.usdSession = usdSession
        self.usdHour = usdHour
        self.usdToday = usdToday
        self.capHourUsd = capHourUsd
        self.capDayUsd = capDayUsd
        self.estimated = estimated
        self.usdTodayByRole = usdTodayByRole
    }

    enum CodingKeys: String, CodingKey {
        case usdSession = "usd_session", usdHour = "usd_hour", usdToday = "usd_today"
        case capHourUsd = "cap_hour_usd", capDayUsd = "cap_day_usd", estimated
        case usdTodayByRole = "usd_today_by_role"
    }
}

public struct BrainError: Codable, Sendable, Equatable {
    public var code: String
    public var message: String
    public var fatal: Bool
}

public struct ClientCall: Codable, Sendable, Equatable {
    public var callId: String
    public var name: String
    public var args: JSONValue
    public var deadlineS: Double

    enum CodingKeys: String, CodingKey {
        case callId = "call_id", name, args, deadlineS = "deadline_s"
    }
}

/// Every brain to client message. A type this client does not know decodes as `unknown`, so a newer
/// brain's additions are ignored instead of breaking the connection.
public enum BrainMessage: Sendable, Equatable {
    case welcome(Welcome)
    case state(BrainState)
    case transcript(Transcript)
    case audioBegin(ResponseRef)
    case audioFlush(ResponseRef)
    case audioEnd(AudioEnd)
    case capturePace(CapturePace)
    case snapshotRequest(SnapshotRequest)
    case snapshotCancel(SnapshotRef)
    case tool(ToolProgress)
    case task(TaskProgress)
    case confirmRequest(PendingConfirm)
    case confirmClosed(ConfirmClosed)
    case approvals(Approvals)
    case cursor(CursorEvent)
    case jobFrame(JobFrame)
    case question(PendingQuestion)
    case questionClosed(QuestionClosed)
    case memoryAdded(MemoryAdded)
    case memoryItems(MemoryItems)
    case historyResult(HistoryResult)
    case usage(Usage)
    case error(BrainError)
    case pong(Clock)
    case clientCall(ClientCall)
    case settings(BrainSettingsMessage)
    /// The answer to settings.apply, kept as JSON.
    case settingsResult(JSONValue)
    case modelProgress(ModelProgress)
    case unknown(type: String)

    public static let allTypes: Set<String> = [
        "history.result",
        "welcome", "state", "transcript", "audio.begin", "audio.flush", "audio.end", "capture.pace",
        "snapshot.request", "snapshot.cancel", "tool", "task", "confirm.request", "confirm.closed", "approvals",
        "cursor", "job.frame", "question", "question.closed", "memory.added", "memory.items", "usage", "error", "pong", "client.call",
        "settings", "settings.result", "model.progress",
    ]

    /// Schema messages this client leaves alone (they decode as `unknown`).
    public static let ignoredTypes: Set<String> = []
}

// MARK: - Coding

private struct TypeKey: Decodable {
    let type: String
}

private enum TypeCodingKey: String, CodingKey {
    case type
}

/// Encodes `body`'s fields and adds "type".
private func encodeTagged(_ type: String, _ body: (any Encodable)?, to encoder: Encoder) throws {
    if let body {
        try body.encode(to: encoder)
    }
    var container = encoder.container(keyedBy: TypeCodingKey.self)
    try container.encode(type, forKey: .type)
}

extension ClientMessage: Codable {
    public init(from decoder: Decoder) throws {
        let type = try TypeKey(from: decoder).type
        switch type {
        case "hello": self = .hello(try Hello(from: decoder))
        case "live.start": self = .liveStart(try LiveStart(from: decoder))
        case "live.stop": self = .liveStop
        case "text": self = .text(try TextInput(from: decoder))
        case "media.state": self = .mediaState(try MediaState(from: decoder))
        case "playback": self = .playback(try Playback(from: decoder))
        case "confirm.reply": self = .confirmReply(try ConfirmReply(from: decoder))
        case "question.reply": self = .questionReply(try QuestionReply(from: decoder))
        case "task.steer": self = .taskSteer(try JobText(from: decoder))
        case "task.stop": self = .taskStop(try JobRef(from: decoder))
        case "task.undo": self = .taskUndo(try JobRef(from: decoder))
        case "interrupt": self = .interrupt
        case "approval.revoke": self = .approvalRevoke(try ApprovalRevoke(from: decoder))
        case "memory.list": self = .memoryList
        case "history.request": self = .historyRequest(try HistoryRequest(from: decoder))
        case "memory.delete": self = .memoryDelete(try MemoryRef(from: decoder))
        case "halt": self = .halt(try Reason(from: decoder))
        case "resume": self = .resume(try Reason(from: decoder))
        case "wake": self = .wake(try Reason(from: decoder))
        case "ping": self = .ping(try Clock(from: decoder))
        case "client.result": self = .clientResult(try ClientResult(from: decoder))
        case "snapshot.failed": self = .snapshotFailed(try SnapshotFailed(from: decoder))
        case "model.download": self = .modelDownload(try ModelRef(from: decoder))
        case "model.cancel": self = .modelCancel(try ModelRef(from: decoder))
        case "settings.apply": self = .settingsApply(try JSONValue(from: decoder))
        default:
            throw DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "unknown client message type \(type)"))
        }
    }

    public func encode(to encoder: Encoder) throws {
        // settings.apply is kept whole, its type included.
        if case .settingsApply(let raw) = self { return try raw.encode(to: encoder) }
        let body: (any Encodable)? = switch self {
        case .hello(let m): m
        case .liveStart(let m): m
        case .liveStop, .memoryList, .interrupt: nil
        case .text(let m): m
        case .mediaState(let m): m
        case .playback(let m): m
        case .confirmReply(let m): m
        case .questionReply(let m): m
        case .taskSteer(let m): m
        case .taskStop(let m), .taskUndo(let m): m
        case .approvalRevoke(let m): m
        case .memoryDelete(let m): m
        case .historyRequest(let m): m
        case .halt(let m), .resume(let m), .wake(let m): m
        case .ping(let m): m
        case .clientResult(let m): m
        case .snapshotFailed(let m): m
        case .modelDownload(let m): m
        case .modelCancel(let m): m
        case .settingsApply: nil
        }
        try encodeTagged(type, body, to: encoder)
    }
}

extension BrainMessage: Codable {
    public init(from decoder: Decoder) throws {
        let type = try TypeKey(from: decoder).type
        switch type {
        case "welcome": self = .welcome(try Welcome(from: decoder))
        case "state": self = .state(try BrainState(from: decoder))
        case "transcript": self = .transcript(try Transcript(from: decoder))
        case "audio.begin": self = .audioBegin(try ResponseRef(from: decoder))
        case "audio.flush": self = .audioFlush(try ResponseRef(from: decoder))
        case "audio.end": self = .audioEnd(try AudioEnd(from: decoder))
        case "capture.pace": self = .capturePace(try CapturePace(from: decoder))
        case "snapshot.request": self = .snapshotRequest(try SnapshotRequest(from: decoder))
        case "snapshot.cancel": self = .snapshotCancel(try SnapshotRef(from: decoder))
        case "tool": self = .tool(try ToolProgress(from: decoder))
        case "task": self = .task(try TaskProgress(from: decoder))
        case "confirm.request": self = .confirmRequest(try PendingConfirm(from: decoder))
        case "confirm.closed": self = .confirmClosed(try ConfirmClosed(from: decoder))
        case "approvals": self = .approvals(try Approvals(from: decoder))
        case "cursor": self = .cursor(try CursorEvent(from: decoder))
        case "job.frame": self = .jobFrame(try JobFrame(from: decoder))
        case "question": self = .question(try PendingQuestion(from: decoder))
        case "question.closed": self = .questionClosed(try QuestionClosed(from: decoder))
        case "memory.added": self = .memoryAdded(try MemoryAdded(from: decoder))
        case "memory.items": self = .memoryItems(try MemoryItems(from: decoder))
        case "history.result": self = .historyResult(try HistoryResult(from: decoder))
        case "usage": self = .usage(try Usage(from: decoder))
        case "error": self = .error(try BrainError(from: decoder))
        case "pong": self = .pong(try Clock(from: decoder))
        case "client.call": self = .clientCall(try ClientCall(from: decoder))
        case "settings": self = .settings(BrainSettingsMessage(raw: try JSONValue(from: decoder)))
        case "settings.result": self = .settingsResult(try JSONValue(from: decoder))
        case "model.progress": self = .modelProgress(try ModelProgress(from: decoder))
        default: self = .unknown(type: type)
        }
    }

    public func encode(to encoder: Encoder) throws {
        // The settings message is kept whole, its type included.
        if case .settings(let m) = self { return try m.raw.encode(to: encoder) }
        if case .settingsResult(let raw) = self { return try raw.encode(to: encoder) }
        let (type, body): (String, (any Encodable)?) = switch self {
        case .settings: ("settings", nil)
        case .settingsResult: ("settings.result", nil)
        case .modelProgress(let m): ("model.progress", m)
        case .welcome(let m): ("welcome", m)
        case .state(let m): ("state", m)
        case .transcript(let m): ("transcript", m)
        case .audioBegin(let m): ("audio.begin", m)
        case .audioFlush(let m): ("audio.flush", m)
        case .audioEnd(let m): ("audio.end", m)
        case .capturePace(let m): ("capture.pace", m)
        case .snapshotRequest(let m): ("snapshot.request", m)
        case .snapshotCancel(let m): ("snapshot.cancel", m)
        case .tool(let m): ("tool", m)
        case .task(let m): ("task", m)
        case .confirmRequest(let m): ("confirm.request", m)
        case .confirmClosed(let m): ("confirm.closed", m)
        case .approvals(let m): ("approvals", m)
        case .cursor(let m): ("cursor", m)
        case .jobFrame(let m): ("job.frame", m)
        case .question(let m): ("question", m)
        case .questionClosed(let m): ("question.closed", m)
        case .memoryAdded(let m): ("memory.added", m)
        case .memoryItems(let m): ("memory.items", m)
        case .historyResult(let m): ("history.result", m)
        case .usage(let m): ("usage", m)
        case .error(let m): ("error", m)
        case .pong(let m): ("pong", m)
        case .clientCall(let m): ("client.call", m)
        case .unknown(let type): (type, nil)
        }
        try encodeTagged(type, body, to: encoder)
    }
}

public enum MessageCoding {
    /// One JSON text message for the socket.
    public static func encode(_ message: ClientMessage) throws -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        return String(decoding: try encoder.encode(message), as: UTF8.self)
    }

    /// Decode one JSON text message from the brain.
    public static func decode(_ text: String) throws -> BrainMessage {
        try JSONDecoder().decode(BrainMessage.self, from: Data(text.utf8))
    }
}
