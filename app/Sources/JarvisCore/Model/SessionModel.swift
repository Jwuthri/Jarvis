import Foundation
import Observation

/// What the model asks of the platform side: the socket, the voice player, the send queue and the
/// capture devices. The app's controller implements it; tests record the calls.
@MainActor
public protocol SessionEffects: AnyObject {
    /// Send one message on the welcomed socket; false when there is none.
    func send(_ message: ClientMessage) -> Bool
    /// Silence the player now without telling the brain (STOP, a lost socket).
    func silenceVoice()
    func gateChanged(_ gate: LiveGate)
    func paceChanged(_ pace: CapturePace)
    func dropFrames(_ kind: FrameKind)
    func dropSnapshot(id: UInt16) -> Bool
    func dropSnapshots() -> [UInt16]
    func enqueueSnapshot(id: UInt16, image: Data)
    /// Make the next allowed window frame a forced one.
    func forceScreenFrame()
    /// Take a native-resolution snapshot of the shared window; the answer comes to `snapshotTaken`.
    func takeSnapshot(id: UInt16, ticket: SnapshotTicket)
    func startAudio() async throws
    func stopAudio() async
    /// Share a window (the system picker; nil when the user cancelled) or a whole display.
    func openShare(_ target: ShareTarget) async throws -> ShareInfo?
    /// The displays the user can share whole, for the share menu.
    func shareDisplays() -> [ShareDisplay]
    func closeShare()
    /// Open the camera; returns its name.
    func openCamera() async throws -> String
    func closeCamera()
    /// Draw Jarvis's own cursor where a control job acts, or hide it (nil).
    func cursorChanged(_ cursor: JarvisCursor?)
}

/// Which socket and which share a snapshot was asked for, so its image is sent only if both still stand.
public struct SnapshotTicket: Equatable, Sendable {
    public let link: Int
    public let share: Int
}

/// The app's state, built from the brain's messages and the user's actions (the logic of app.js). The
/// client holds no policy: it captures, plays, shows and forwards. All decisions are the brain's.
@MainActor
@Observable
public final class SessionModel {
    public static let transcriptMaxLines = 300
    public nonisolated static let chatImageLimit = 512 * 1024
    public static let chatImagesKept = 12
    public static let taskNotesMax = 200
    public static let jobHistoryMax = 20
    public static let toolNoticeSeconds = 4.0
    public static let confirmArmSeconds = 1.0
    /// Protocol limits (text.text, question.reply.text), counted in Unicode scalars as the brain does.
    public static let textMaxCharacters = 4000
    public static let answerMaxCharacters = 2000
    /// Brain states in which mic audio is uploaded. In standby the brain only listens for the user's
    /// voice to wake; in connecting it keeps the audio of a voice wake for the new connection.
    static let uploadStates: Set<String> = ["connecting", "listening", "hearing", "thinking", "speaking", "standby"]
    static let memoryRefusedCodes: Set<String> = ["memory_off", "control_running"]

    // MARK: State shown by the views

    public private(set) var brainProcess: BrainProcessStatus = .notStarted
    public private(set) var link: LinkStatus = .connecting
    public private(set) var welcome: Welcome?
    public private(set) var brainLive = "off"
    public private(set) var brainHalted = false
    public private(set) var liveRequested = false
    public private(set) var freshChat = false
    public let history = ChatHistory()
    public private(set) var chatID = UUID().uuidString
    public private(set) var temporaryChat = false
    public var hasHistory: Bool { welcome?.caps.history == true }
    private var liveStart: ClientMessage {
        .liveStart(LiveStart(fresh: freshChat || temporaryChat ? true : nil,
                             chat: hasHistory && !temporaryChat ? chatID : nil,
                             temporary: temporaryChat ? true : nil))
    }
    public var talkShortcutAvailable = false
    public var stopShortcutAvailable = false
    public private(set) var starting = false
    public private(set) var stopping = false
    public var canSwitchChat: Bool { !starting && !stopping && job?.isLive != true && job?.undoing != true }
    public private(set) var haltRequested = false
    public private(set) var pace = CapturePace.paused
    public private(set) var share: SourceState = .off
    public private(set) var shareSize: (width: Int, height: Int)?
    /// A window, or the entire screen.
    public private(set) var shareKind: ShareKind = .window
    /// While the entire screen is shared: the app on the deny list that is in front, whose frames are not sent.
    public private(set) var sharePausedFor: String?
    public private(set) var camera: SourceState = .off
    public private(set) var usage: Usage?
    public private(set) var insight: InsightPanel?
    public private(set) var transcript: [TranscriptLine] = []
    public private(set) var runningTools: [(callId: String, name: String)] = []
    public private(set) var toolNotice: (text: String, until: Double)?
    public private(set) var job: JobView?
    /// Ended jobs before the current one, oldest first, for the transcript's margin.
    public private(set) var jobHistory: [JobView] = []
    /// The transcript line each job started after (job id to line id).
    public private(set) var jobAnchors: [String: String] = [:]
    public private(set) var confirms: [ConfirmCard] = []
    public private(set) var questions: [QuestionCard] = []
    /// The approvals in force, each shown with a way to take it back.
    public private(set) var approvals: [Approval] = []
    /// The brain's report on the programs on this Mac, its roles and what leaves the Mac, from its last
    /// settings message.
    public private(set) var brainStatus: BrainStatus?
    /// The brain's last settings message, whole: Settings builds its settings.apply from it.
    public private(set) var settingsMessage: BrainSettingsMessage?
    /// Downloads of models of this Mac, by model id, as the brain last reported them.
    public private(set) var downloads: [String: ModelProgress] = [:]
    /// A settings change the brain wants the user to accept first.
    public private(set) var settingsConfirm: SettingsConfirm?
    /// The brain's answer to the last settings change, in a sentence; nil when there is nothing to say.
    public private(set) var settingsNote: String?
    private var lastApplyValues: JSONValue?
    /// Jarvis's own cursor while a control job acts.
    public private(set) var cursor: JarvisCursor?
    /// Where Jarvis's pointer is in the current job and where it acted before, oldest first, for the scope.
    /// The current control job's actions and frames for the Scope card, kept after the job ends until the
    /// next job starts. Frames live in memory only.
    public private(set) var scopeSteps: [ScopeStep] = []
    public private(set) var scopeFrames: [JobFrame] = []
    public private(set) var memory = MemoryPanelState()
    public private(set) var notice: String?
    public var stats = LinkStats()
    public var micActive = false

    // MARK: Private bookkeeping

    @ObservationIgnored private weak var effects: SessionEffects?
    @ObservationIgnored private let now: @MainActor () -> Double
    @ObservationIgnored private var transcriptSession = ""
    @ObservationIgnored private var localLines = 0
    @ObservationIgnored private var encodingSnapshots: Set<UInt16> = []
    /// Counts welcomes, so a snapshot taken for an old socket is not sent on a new one.
    @ObservationIgnored public private(set) var linkEpoch = 0
    /// Counts shares, so a snapshot of a window no longer shared is not sent.
    @ObservationIgnored private var shareEpoch = 0
    // Keep starting true until the microphone request settles. A late grant must never undo STOP.
    @ObservationIgnored private var startCancelled = false
    @ObservationIgnored private var lastGate = LiveGate()

    public init(effects: SessionEffects?, now: @escaping @MainActor () -> Double = { Date().timeIntervalSince1970 }) {
        self.effects = effects
        self.now = now
    }

    public func attach(_ effects: SessionEffects) { self.effects = effects }

    // MARK: Derived state

    public var connected: Bool { link == .open }
    var isFailed: Bool { if case .failed = link { true } else { false } }
    public var halted: Bool { haltRequested || brainHalted }

    /// The state label: the brain's state, or the link's when not connected.
    public var stateLabel: String {
        if connected { return halted ? "halted" : brainLive }
        if case .failed = link { return "offline" }
        if case .reconnecting = link { return "reconnecting" }
        return "connecting"
    }

    public var controlRunning: Bool { job.map { $0.isControl && $0.state == .running } ?? false }
    public var canStartSource: Bool { connected && liveRequested && !controlRunning }
    public var canType: Bool {
        connected && liveRequested && !halted && !controlRunning && Self.uploadStates.contains(brainLive) && brainLive != "connecting"
    }
    /// Changing modes reconnects the brain. Never interrupt an active action or carry a pending decision over.
    public var canChangePermissionMode: Bool {
        connected && canSwitchChat && runningTools.isEmpty && confirms.isEmpty && questions.isEmpty
            && settingsConfirm == nil && !history.busy
    }
    public var showsResume: Bool { halted || (connected && brainLive == "capped") }
    public var showsWake: Bool { stateLabel == "standby" }
    /// Jarvis is speaking a reply that Interrupt (or Space) can cut.
    public var canInterrupt: Bool { connected && !halted && brainLive == "speaking" }
    public var runningJobId: String? { job?.state == .running ? job?.id : nil }
    public var undoJobId: String? {
        guard let job, job.isEnded, job.undo, !job.undoing else { return nil }
        return job.id
    }

    /// The tool status line: a notice for a few seconds, else the newest running tool.
    public func toolStatus(now: Double) -> (text: String, isNotice: Bool)? {
        if let toolNotice, now < toolNotice.until { return (toolNotice.text, true) }
        guard let running = runningTools.last else { return nil }
        return (Display.toolRunningText[running.name] ?? "Running \(running.name)...", false)
    }

    /// The control banner while a control job runs.
    public var controlBanner: String? {
        guard let job, controlRunning else { return nil }
        // In the background the user's own pointer is theirs, so moving it stops nothing.
        if let app = job.app { return "Jarvis is working in \(app) with its own cursor. Press STOP or say: Jarvis, stop." }
        return job.dryRun
            ? "Jarvis is looking at your screen. Dry run: nothing is clicked or typed. Move the mouse or say: Jarvis, stop."
            : "Jarvis is using the mouse and keyboard. Move the mouse or say: Jarvis, stop."
    }

    // MARK: Brain process and link

    public func brainProcessChanged(_ status: BrainProcessStatus) {
        brainProcess = status
        // Approvals last as long as the brain's session: a brain that stopped holds none.
        if status != .running {
            approvals = []
            brainStatus = nil
        }
    }

    public func linkChanged(_ status: LinkStatus, welcome newWelcome: Welcome? = nil) {
        link = status
        if status != .open { startCancelled = true }
        if status == .open, let newWelcome { onWelcome(newWelcome) }
        if case .failed(let message) = status {
            // Nothing could receive the window or the camera any more.
            releaseShare()
            releaseCamera()
            showNotice(message)
        }
        updateGate()
    }

    private func onWelcome(_ welcome: Welcome) {
        clearNotice()
        linkEpoch += 1
        // STOP pressed while the socket was down never reached the brain: send it now.
        if haltRequested && !welcome.sync.halted { _ = effects?.send(.halt(Reason(reason: "stop while disconnected"))) }
        self.welcome = welcome
        brainHalted = welcome.sync.halted
        // The voice path resets its response numbers itself, before any audio of a new session arrives.
        if !welcome.resumed { usage = nil }
        transcriptSession = welcome.sessionId
        setPace(welcome.sync.pace)
        // A job outlives the voice session and the socket, so the panel is redrawn from the brain's state.
        syncJob(welcome.sync.jobs)
        // A client stopped with STOP shows no card: a confirmation the brain still holds then times out.
        confirms = []
        if !halted { welcome.sync.confirms.forEach(openConfirm) }
        questions = welcome.sync.questions.compactMap(questionCard)
        approvals = welcome.sync.approvals ?? []
        // A control job sends its next action's cursor; the last one is not part of the session state.
        setCursor(nil)
        memory.deleting = []
        if memory.open { refreshMemory() }
        // Frames queued for the old socket were dropped, so the brain may lack the current view.
        if share.isOn { effects?.forceScreenFrame() }
        // End session may have been clicked while the socket was down.
        if !liveRequested && welcome.resumed { _ = effects?.send(.liveStop) }
        // A new brain session knows nothing of the mic, window and camera; states sent while the socket
        // was down were lost.
        sendMediaState()
        if liveRequested && !welcome.resumed { _ = effects?.send(liveStart) }
    }

    /// The socket closed (it may come back).
    public func socketLost() {
        if history.pending != nil { history.fail("Disconnected. Reopen History to try again.") }
        // The rest of a response cannot arrive on a dead socket; the player keeps its account, so a
        // resumed session's audio.flush gets the right played_ms.
        effects?.silenceVoice()
        effects?.dropFrames(.screen)
        effects?.dropFrames(.camera)
        _ = effects?.dropSnapshots()  // the brain times them out
        encodingSnapshots.removeAll()
        // A tool's final phase may have been lost with the socket.
        runningTools = []
        micActive = false
        // The brain stops a control job when its client goes.
        setCursor(nil)
        if job?.undoing == true { job?.undoing = false }
        memory.loading = false
        memory.deleting = []
    }

    // MARK: Brain messages

    public func receive(_ message: BrainMessage) {
        switch message {
        case .state(let state):
            // A halt the brain made itself (the spoken stop phrase) pauses frames as STOP does.
            if state.halted && !brainHalted {
                startCancelled = true
                effects?.dropFrames(.screen)
                effects?.dropFrames(.camera)
            }
            brainLive = state.live
            brainHalted = state.halted
            updateGate()
        case .transcript(let transcript):
            onTranscript(transcript)
        case .capturePace(let pace):
            setPace(pace)
        case .snapshotRequest(let request):
            onSnapshotRequest(request)
        case .snapshotCancel(let ref):
            guard let id = UInt16(exactly: ref.id) else { return }
            encodingSnapshots.remove(id)
            _ = effects?.dropSnapshot(id: id)
        case .tool(let tool):
            onTool(tool)
        case .task(let task):
            onTask(task)
            updateGate()
        case .confirmRequest(let request):
            if !halted { openConfirm(request) }
        case .confirmClosed(let closed):
            confirms.removeAll { $0.id == closed.confirmId }
        case .approvals(let list):
            approvals = list.approvals
        case .settings(let message):
            brainStatus = message.status
            settingsMessage = message
        case .settingsResult(let result):
            onSettingsResult(result)
        case .modelProgress(let progress):
            downloads[progress.id] = progress
        case .cursor(let event):
            onCursor(event)
        case .jobFrame(let frame):
            onFrame(frame)
        case .question(let question):
            if let card = questionCard(question) {
                questions.removeAll { $0.id == card.id }
                questions.append(card)
            }
        case .questionClosed(let closed):
            questions.removeAll { $0.id == closed.questionId }
        case .memoryItems(let list):
            memory.items = list.items
            memory.loading = false
            memory.deleting = []
            memory.refusal = nil
        case .historyResult(let result):
            if history.receive(result) { listChats(history.query) }
        case .memoryAdded(let added):
            showSystemLine("remembered: \(added.text)")
            if memory.open { refreshMemory() }
        case .usage(let usage):
            self.usage = usage
        case .error(let error):
            if error.code == "undo_failed", job?.undoing == true { job?.undoing = false }
            if Self.memoryRefusedCodes.contains(error.code), memory.loading || !memory.deleting.isEmpty {
                memory.loading = false
                memory.deleting = []
                memory.refusal = error.message
            }
            showSystemLine("brain error \(error.code): \(error.message)")
            if error.fatal { showNotice("The brain reported a fatal error (\(error.code)): \(error.message)") }
        case .clientCall(let call):
            // This client offers no client-executed tools (hello lists none), so any call is refused.
            _ = effects?.send(.clientResult(ClientResult(callId: call.callId, ok: false, output: .null, error: "this client has no tool named \(call.name)")))
        case .welcome, .pong, .audioBegin, .audioEnd, .audioFlush, .unknown:
            // The link handles welcome and pong; the voice path handles audio; unknown types are ignored.
            break
        }
    }

    // MARK: Transcript

    private func onTranscript(_ message: Transcript) {
        guard let role = TranscriptLine.Role(rawValue: message.role), role == .user || role == .model else { return }
        let key = "\(transcriptSession):\(message.role):\(message.turn)"
        let cut = message.cut == true
        // A cut line holds what the user heard; the full text may still arrive and must not replace it.
        if !cut, let previous = transcript.last(where: { $0.id == key }),
           previous.cut || (previous.final && !message.final) { return }
        if role == .model, message.final, !cut, let panel = message.panel, panel.valid {
            insight = panel
        }
        let picture = role == .model && message.final && !cut ? message.image : nil
        upsertLine(key, role: role, text: message.text, final: message.final, cut: cut, image: picture)
    }

    private func upsertLine(_ key: String, role: TranscriptLine.Role, text: String, final: Bool, cut: Bool, image: Data? = nil) {
        let picture = image.flatMap { $0.count <= 2 * 1024 * 1024 && $0.starts(with: [0xff, 0xd8, 0xff]) ? $0 : nil }
        if let index = transcript.lastIndex(where: { $0.id == key }) {
            transcript[index].text = text
            transcript[index].final = final
            transcript[index].cut = cut
            transcript[index].image = picture
        } else {
            transcript.append(TranscriptLine(id: key, role: role, text: text, final: final, cut: cut, image: picture))
            if transcript.count > Self.transcriptMaxLines { transcript.removeFirst(transcript.count - Self.transcriptMaxLines) }
        }
        if picture != nil {
            let pictures = transcript.indices.filter { transcript[$0].image != nil }
            for index in pictures.dropLast(Self.chatImagesKept) { transcript[index].image = nil }
        }
    }

    public func showSystemLine(_ text: String) {
        localLines += 1
        upsertLine("system:\(localLines)", role: .system, text: text, final: true, cut: false)
    }

    // MARK: Tools

    private func onTool(_ tool: ToolProgress) {
        if tool.phase == "start" {
            runningTools.removeAll { $0.callId == tool.callId }
            runningTools.append((tool.callId, tool.name))
            return
        }
        runningTools.removeAll { $0.callId == tool.callId }
        if tool.phase == "error" || tool.phase == "denied" {
            let text = tool.text.isEmpty ? "\(tool.name) \(tool.phase == "error" ? "failed" : "was refused")" : tool.text
            toolNotice = (text, now() + Self.toolNoticeSeconds)
        }
    }

    // MARK: Jobs

    /// Every job of this session for the transcript's margin, oldest first: the ended ones, then the
    /// current one.
    public var feedJobs: [JobView] { jobHistory + (job.map { [$0] } ?? []) }

    /// A job other than the current one takes its place: the current one goes to the history, and the
    /// new one is anchored to the newest spoken or typed line.
    private func replaceJob(with id: String) {
        guard job?.id != id else { return }
        retireJob()
        scopeSteps = []
        scopeFrames = []
        // A job that comes back (a later phase, a resync) leaves the history: it is shown once.
        if jobHistory.contains(where: { $0.id == id }) {
            jobHistory.removeAll { $0.id == id }
            return
        }
        jobAnchors[id] = transcript.last(where: { $0.role != .system })?.id
    }

    /// The current job goes to the history.
    private func retireJob() {
        guard let old = job else { return }
        job = nil
        jobHistory.removeAll { $0.id == old.id }
        jobHistory.append(old)
        if jobHistory.count > Self.jobHistoryMax {
            for dropped in jobHistory.prefix(jobHistory.count - Self.jobHistoryMax) { jobAnchors[dropped.id] = nil }
            jobHistory.removeFirst(jobHistory.count - Self.jobHistoryMax)
        }
    }

    private func onTask(_ task: TaskProgress) {
        switch task.phase {
        case "started", "waiting":
            if task.phase == "waiting", job?.id == task.jobId { return }  // already shown
            replaceJob(with: task.jobId)
            job = JobView(
                id: task.jobId, state: task.phase == "waiting" ? .waiting : .running, access: task.access ?? "read",
                dryRun: task.dryRun == true, app: task.app, approval: task.approval, goal: task.text, notes: [], result: nil,
                costUsd: task.costUsd, startedAt: now(), elapsedS: 0
            )
        case "note", "done", "failed", "stopped", "undone":
            guard var current = job, current.id == task.jobId else { return }
            if task.phase == "undone" {
                guard current.isEnded, current.undo || current.undoing else { return }
                current.undo = false
                current.undoing = false
                current.undoneText = task.text
                job = current
                return
            }
            // Notes come only while the job runs; a job ends from running, or from waiting when not allowed.
            if task.phase == "note" ? current.state != .running : !current.isLive { return }
            current.costUsd = task.costUsd
            if task.phase == "note" {
                current.notes = Array((current.notes + [task.text]).suffix(Self.taskNotesMax))
            } else {
                current.state = JobView.State(rawValue: task.phase)!
                current.result = task.text
                current.elapsedS = max(0, now() - current.startedAt)
                current.stopping = false
                current.undo = Self.undoOffered(access: current.access, undo: task.undo)
                // The cursor of a job ends with the job.
                if cursor?.jobId == current.id { setCursor(nil) }
            }
            job = current
        default:
            break  // a phase this client does not know
        }
    }

    /// welcome.sync.jobs: the brain's current or last job. Fields the entry lacks are kept from the
    /// panel when it shows the same job, so a socket drop does not blank what was already received.
    private func syncJob(_ jobs: [JobSummary]) {
        guard let entry = jobs.last, let state = JobView.State(rawValue: entry.state) else {
            retireJob()
            return
        }
        let known = job?.id == entry.jobId ? job : nil
        replaceJob(with: entry.jobId)
        let result: String? = switch state {
        case .done: entry.summary
        case .failed, .stopped: entry.reason
        case .waiting, .running: nil
        }
        let access = entry.access ?? "read"
        job = JobView(
            id: entry.jobId, state: state, access: access, dryRun: entry.dryRun == true,
            app: entry.app ?? known?.app, approval: known?.approval, goal: entry.goal ?? known?.goal ?? "",
            notes: Array((entry.notes ?? known?.notes ?? []).suffix(Self.taskNotesMax)),
            result: result, costUsd: entry.costUsd ?? known?.costUsd,
            startedAt: now() - entry.elapsedS, elapsedS: entry.elapsedS,
            undo: Self.undoOffered(access: access, undo: entry.undo), undoneText: known?.undoneText
        )
    }

    // MARK: Jarvis's cursor

    private func onCursor(_ event: CursorEvent) {
        // Only for the control job that runs now: a late message of an ended job draws nothing.
        guard !halted, let job, job.id == event.jobId, job.isControl, job.state == .running else { return }
        let new = JarvisCursor(
            jobId: event.jobId, mode: event.mode, x: event.x, y: event.y, label: event.label,
            outcome: event.phase == "end" ? event.outcome ?? "done" : nil, window: event.window
        )
        setCursor(new)
        // A begin opens a step on the newest frame; its end gives the step its outcome.
        if event.phase == "begin" {
            let asked = transcript.last { ($0.role == .user || $0.role == .typed) && !$0.noWords }?.text
            scopeSteps.append(ScopeStep(
                x: event.x, y: event.y, label: event.label, frame: scopeFrames.last?.step,
                number: (scopeSteps.last?.number ?? 0) + 1, about: event.about, asked: asked
            ))
            if scopeSteps.count > ScopeReading.stepLimit { scopeSteps.removeFirst(scopeSteps.count - ScopeReading.stepLimit) }
        } else if let open = scopeSteps.lastIndex(where: { $0.outcome == nil }) {
            scopeSteps[open].outcome = new.outcome
        }
    }

    private func onFrame(_ frame: JobFrame) {
        guard !halted, let job, job.id == frame.jobId, job.isControl, job.state == .running else { return }
        // Each step keeps its picture; of the looks in between only the newest stays, for the step to come.
        let used = Set(scopeSteps.compactMap(\.frame))
        scopeFrames.removeAll { !used.contains($0.step) }
        scopeFrames.append(frame)
    }

    private func setCursor(_ new: JarvisCursor?) {
        guard new != cursor else { return }
        cursor = new
        effects?.cursorChanged(new)
    }

    /// Only when the brain says so, and never for a control job, which cannot be undone.
    static func undoOffered(access: String, undo: Bool?) -> Bool { undo == true && access != "control" }

    // MARK: Confirmations and questions

    private func openConfirm(_ request: PendingConfirm) {
        confirms.removeAll { $0.id == request.confirmId }
        guard request.expiresMs > 0 else { return }
        let t = now()
        let sameJob = job.flatMap { $0.id == request.jobId && $0.isControl ? $0 : nil }
        confirms.append(ConfirmCard(
            id: request.confirmId, jobId: request.jobId, action: request.action, question: request.question,
            deadline: t + Double(request.expiresMs) / 1000, openedAt: t, armedAt: t + Self.confirmArmSeconds,
            dryRun: sameJob?.dryRun ?? false, app: sameJob?.app, offersSession: request.options?.contains("session") == true
        ))
    }

    private func questionCard(_ question: PendingQuestion) -> QuestionCard? {
        guard question.expiresMs > 0 else { return nil }
        return QuestionCard(id: question.questionId, jobId: question.jobId, text: question.text, deadline: now() + Double(question.expiresMs) / 1000)
    }

    /// A person's click (or Enter/Space, via "key") on Allow or Deny. Nothing else can answer a card.
    /// forSession is the "Allow for this session" button, only on a card that offers it.
    public func answerConfirm(_ id: String, yes: Bool, via: String, forSession: Bool = false) {
        guard let index = confirms.firstIndex(where: { $0.id == id }), confirms[index].answer == nil else { return }
        if yes && now() < confirms[index].armedAt { return }
        if forSession && !(yes && confirms[index].offersSession) { return }
        let reply = ConfirmReply(confirmId: id, yes: yes, via: via, remember: forSession ? "session" : nil)
        guard send(.confirmReply(reply), failure: "your answer was not sent") else { return }
        confirms[index].answer = yes ? .yes(session: forSession) : .no
    }

    /// Take back every approval of one access level ("write" or "control"); the brain answers with the
    /// new list.
    public func revokeApprovals(access: String) {
        _ = send(.approvalRevoke(ApprovalRevoke(access: access)), failure: "the approval was not taken back")
    }

    public func answerQuestion(_ id: String, text: String) {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard text.unicodeScalars.count <= Self.answerMaxCharacters else {
            showNotice("The answer is too long: at most \(Self.answerMaxCharacters) characters.")
            return
        }
        guard !text.isEmpty, let index = questions.firstIndex(where: { $0.id == id }), !questions[index].answered else { return }
        guard send(.questionReply(QuestionReply(questionId: id, text: text, via: "typed")), failure: "your answer was not sent") else { return }
        questions[index].answered = true
    }

    /// Once its time is up the brain has closed a card, so it goes. Called every second.
    public func tick() {
        let t = now()
        confirms.removeAll { t >= $0.deadline }
        questions.removeAll { t >= $0.deadline }
        if let toolNotice, t >= toolNotice.until { self.toolNotice = nil }
    }

    // MARK: Memory

    public func toggleMemory() {
        memory.open.toggle()
        if memory.open { refreshMemory() }
    }

    public func refreshMemory() {
        memory.refusal = nil
        memory.loading = effects?.send(.memoryList) ?? false
    }

    /// The Delete button, after the user agreed.
    public func deleteMemory(_ id: String) {
        guard !memory.deleting.contains(id) else { return }
        guard send(.memoryDelete(MemoryRef(memoryId: id)), failure: "nothing was deleted") else { return }
        memory.deleting.insert(id)
    }

    // MARK: Pace and snapshots

    private func setPace(_ pace: CapturePace) {
        self.pace = pace
        effects?.paceChanged(pace)
        // No frame may reach the brain after it set its source's rate to 0, not even one already queued.
        if pace.screenFps == 0 { effects?.dropFrames(.screen) }
        if pace.cameraFps == 0 { effects?.dropFrames(.camera) }
    }

    private func onSnapshotRequest(_ request: SnapshotRequest) {
        guard let id = UInt16(exactly: request.id) else { return }
        guard request.source == "screen" else { return failSnapshot(id, "capture_failed") }
        guard !halted else { return failSnapshot(id, "capture_failed") }
        guard share.isOn else { return failSnapshot(id, "not_sharing") }
        encodingSnapshots.insert(id)
        effects?.takeSnapshot(id: id, ticket: SnapshotTicket(link: linkEpoch, share: shareEpoch))
    }

    /// The snapshot asked for with `takeSnapshot` is ready (or failed).
    public func snapshotTaken(id: UInt16, ticket: SnapshotTicket, result: Result<Data, Error>) {
        guard encodingSnapshots.remove(id) != nil else { return }  // cancelled by the brain
        guard ticket.link == linkEpoch, connected else { return }  // for a socket that is gone
        guard case .success(let image) = result else { return failSnapshot(id, "capture_failed") }
        guard share.isOn, ticket.share == shareEpoch else { return failSnapshot(id, "not_sharing") }
        guard !halted else { return failSnapshot(id, "capture_failed") }
        effects?.enqueueSnapshot(id: id, image: image)
    }

    private func failSnapshot(_ id: UInt16, _ reason: String) {
        _ = effects?.send(.snapshotFailed(SnapshotFailed(id: Int(id), reason: reason)))
    }

    private func abandonSnapshots(_ reason: String) {
        for id in effects?.dropSnapshots() ?? [] { failSnapshot(id, reason) }
        for id in encodingSnapshots { failSnapshot(id, reason) }
        encodingSnapshots.removeAll()
    }

    // MARK: User actions

    /// Unlike an explicit click on Start, neither shortcut nor auto-start can lift a stop or spending cap.
    public func startOnLaunch() async {
        guard canStart, !halted, brainLive == "off", !controlRunning else { return }
        await start()
    }

    public func talkShortcut() async {
        guard connected, !halted, brainLive != "capped", !stopping else { return }
        if canInterrupt { interrupt() }
        else if showsWake { wake(reason: "shortcut") }
        else if canStart { await startOnLaunch() }
    }

    /// Start: the audio engine (which asks for the microphone), then live.start.
    public func start() async {
        guard canStart, brainLive != "capped", let effects else { return }
        starting = true
        startCancelled = false
        defer { starting = false }
        do {
            try await effects.startAudio()
        } catch {
            guard !startCancelled else { return }
            showNotice("Could not start audio: \(error.localizedDescription)")
            return
        }
        guard !startCancelled, connected, brainLive != "capped" else {
            await effects.stopAudio()
            return
        }
        liveRequested = true
        clearNotice()
        // Start is the user's own go-ahead, so it lifts a STOP pressed before this live run.
        if halted { resume() }
        sendMediaState()
        guard effects.send(liveStart) else {
            liveRequested = false
            updateGate()
            await effects.stopAudio()
            showNotice("The connection closed before the session started. Reconnect and try again.")
            return
        }
        updateGate()
    }

    public func stop() async {
        startCancelled = true
        guard liveRequested else { return }
        stopping = true
        defer { stopping = false }
        liveRequested = false
        freshChat = false
        releaseShare()
        releaseCamera()
        // live.stop first: screen or camera "off" during a live run would make the model start a reply.
        _ = effects?.send(.liveStop)
        sendMediaState()
        micActive = false
        updateGate()
        await effects?.stopAudio()
    }

    public func listChats(_ query: String = "", more: Bool = false) {
        requestHistory(HistoryRequest(action: "list", query: String(query.unicodeScalars.prefix(200)),
                                      offset: more ? history.items.count : nil))
    }

    public func openChat(_ id: String) {
        guard canSwitchChat, id != chatID else { return }
        requestHistory(HistoryRequest(action: "open", chat: id))
    }

    public func renameChat(_ id: String, title: String) {
        let text = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        requestHistory(HistoryRequest(action: "rename", chat: id, title: String(text.unicodeScalars.prefix(100))))
    }

    public func deleteChat(_ id: String) {
        guard id != chatID else { return }
        requestHistory(HistoryRequest(action: "delete", chat: id))
    }

    private func requestHistory(_ request: HistoryRequest) {
        guard !history.busy else { return }
        guard hasHistory, connected, !controlRunning, effects?.send(.historyRequest(request)) == true else {
            history.fail(controlRunning ? "Finish app control first." : "History is unavailable. Check the connection.")
            return
        }
        history.begin(request)
    }

    /// The controller closes the old link before clearing the UI and starting a fresh brain.
    public func clearChat(restoring chat: SavedChat? = nil, temporary: Bool = false) {
        guard !liveRequested, canSwitchChat else { return }
        linkChanged(.connecting)
        socketLost()
        history.clear()
        temporaryChat = temporary
        chatID = chat?.id ?? UUID().uuidString
        freshChat = true
        usage = nil
        insight = nil
        transcript = chat?.lines ?? []
        localLines = 0
        job = nil
        jobHistory = []
        jobAnchors = [:]
        scopeSteps = []
        scopeFrames = []
        confirms = []
        questions = []
        approvals = []
        toolNotice = nil
        memory.open = false
        brainLive = "off"
        brainHalted = false
        haltRequested = false
        clearNotice()
    }

    public func halt(reason: String) {
        startCancelled = true
        let sent = effects?.send(.halt(Reason(reason: reason))) ?? false
        haltRequested = true
        // The gate first, so no newer response can begin between the silence and the gate.
        updateGate()
        effects?.silenceVoice()
        // Frames pause while stopped; the window stays shared and the camera on until the user ends them.
        effects?.dropFrames(.screen)
        effects?.dropFrames(.camera)
        abandonSnapshots("capture_failed")
        // The brain closes every open confirmation on halt as not allowed, and stops the job.
        confirms = []
        setCursor(nil)
        if !sent { showNotice("Not connected to the brain: STOP silenced Jarvis here but could not reach the brain.") }
        updateGate()
    }

    /// Resume. At a cost cap the view asks first (`Display.capQuestion`), since it grants more spending.
    public func resume() {
        haltRequested = false
        _ = effects?.send(.resume(Reason()))
        clearNotice()
        updateGate()
    }

    /// Cut the reply Jarvis is speaking, as talking over it does. The brain flushes the voice, so the
    /// played time it is told stays right; nothing else stops.
    public func interrupt() {
        guard canInterrupt else { return }
        _ = send(.interrupt, failure: "Jarvis was not interrupted")
    }

    public func wake(reason: String) {
        guard brainLive == "standby", !halted else { return }
        _ = send(.wake(Reason(reason: reason)), failure: "Jarvis was not woken")
    }

    /// Typed text; returns whether it was sent (the view keeps the text otherwise).
    public func sendText(_ raw: String, image: Data? = nil) -> Bool {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if let image {
            guard welcome?.caps.video != "none", let fps = welcome?.caps.maxFps, fps > 0 else {
                showNotice("Choose a voice with image support to send a picture.")
                return false
            }
            guard !controlRunning, image.count <= Self.chatImageLimit, image.starts(with: [0xff, 0xd8, 0xff]) else {
                showNotice(controlRunning ? "Wait for app control to finish before sending a picture." : "Could not send this picture.")
                return false
            }
            if text.isEmpty { text = "What’s in this image?" }
        }
        guard !text.isEmpty else { return false }
        guard text.unicodeScalars.count <= Self.textMaxCharacters else {
            showNotice("The text is too long: at most \(Self.textMaxCharacters) characters.")
            return false
        }
        if halted {
            showNotice("Jarvis is stopped: it does not listen, watch or read. Press Resume, then send again.")
            return false
        }
        guard canType else { return false }
        guard send(.text(TextInput(text: text, image: image)), failure: "the message was not sent") else { return false }
        localLines += 1
        upsertLine("typed:\(localLines)", role: .typed, text: text, final: true, cut: false, image: image)
        return true
    }

    public func stopJob() {
        guard let id = runningJobId else { return }
        guard send(.taskStop(JobRef(jobId: id)), failure: "the job was not stopped") else { return }
        job?.stopping = true
    }

    /// Undo changes, after the user agreed.
    public func undoJob() {
        guard let id = undoJobId else { return }
        guard send(.taskUndo(JobRef(jobId: id)), failure: "nothing was undone") else { return }
        job?.undoing = true
    }

    /// What the share chip says while sharing: "Notes window", "Whole screen", or "Whole screen · paused".
    public var shareTitle: String? {
        guard case .on(let name) = share else { return nil }
        if shareKind == .window { return "\(name) window" }
        return sharePausedFor == nil ? name : "\(name) · paused"
    }

    /// The default share mode from Settings: listed first in the share menu.
    public var shareMode: ShareKind = .screen

    /// The share menu's items.
    public var shareChoices: [ShareChoice] { ShareChoice.all(displays: effects?.shareDisplays() ?? [], preferred: shareMode) }

    public func startSharing(_ target: ShareTarget = .window) async {
        guard share == .off, canStartSource, let effects else { return }
        share = .starting
        let info: ShareInfo?
        do {
            info = try await effects.openShare(target)
        } catch {
            share = .off
            showNotice("\(target == .window ? "Window" : "Screen") sharing did not start: \(error.localizedDescription)")
            return
        }
        guard let info else {
            share = .off
            return
        }
        // The session ended, or the connection failed for good, while the picker was open.
        if !liveRequested || isFailed {
            effects.closeShare()
            share = .off
            return
        }
        clearNotice()
        shareEpoch += 1
        share = .on(label: info.label)
        shareKind = info.kind
        sharePausedFor = nil
        shareSize = info.width.flatMap { w in info.height.map { (w, $0) } }
        stats.screenFrames = 0
        sendMediaState()
        updateGate()
    }

    /// The user stopped sharing (here or from the system's own control).
    public func stopSharing() {
        guard share.isOn else { return }
        releaseShare()
        sendMediaState()
    }

    /// Sharing failed while running (a frame could not be read or encoded).
    public func shareFailed(_ message: String) {
        guard share.isOn else { return }
        stopSharing()
        showNotice("Sharing stopped: \(message)")
    }

    /// The capture paused (an app on the deny list came to the front of a shared screen) or went on (nil).
    public func sharePaused(_ app: String?) {
        guard share.isOn, shareKind == .screen else { return }
        sharePausedFor = app
    }

    private func releaseShare() {
        guard share != .off else { return }
        // Also while the picker is open: closing it ends the pick.
        effects?.closeShare()
        share = .off
        shareSize = nil
        sharePausedFor = nil
        effects?.dropFrames(.screen)
        abandonSnapshots("not_sharing")
    }

    public func startCamera() async {
        guard camera == .off, canStartSource, let effects else { return }
        camera = .starting
        let label: String
        do {
            label = try await effects.openCamera()
        } catch {
            camera = .off
            showNotice("The camera did not start: \(error.localizedDescription)")
            return
        }
        if !liveRequested || isFailed {
            effects.closeCamera()
            camera = .off
            return
        }
        // The brain sends no frames to a voice model without vision; the user should not think it sees.
        if welcome?.caps.video == "none" {
            showNotice("This voice model cannot see images: the camera is on, but Jarvis does not see it.")
        } else {
            clearNotice()
        }
        camera = .on(label: label)
        stats.cameraFrames = 0
        sendMediaState()
    }

    public func stopCamera() {
        guard camera.isOn else { return }
        releaseCamera()
        sendMediaState()
    }

    public func cameraFailed(_ message: String) {
        guard camera.isOn else { return }
        stopCamera()
        showNotice("The camera was turned off: \(message)")
    }

    private func releaseCamera() {
        guard camera != .off else { return }
        effects?.closeCamera()
        camera = .off
        effects?.dropFrames(.camera)
    }

    public func showNotice(_ text: String) { notice = text }
    public func clearNotice() { notice = nil }

    // MARK: Helpers

    private func sendMediaState() {
        var state = MediaState(mic: liveRequested ? "on" : "muted", screen: share.isOn ? "on" : "off", camera: camera.isOn ? "on" : "off")
        if share.isOn, let shareSize {
            state.w = shareSize.width
            state.h = shareSize.height
        }
        if share.isOn { state.share = shareKind.rawValue }
        _ = effects?.send(.mediaState(state))
    }

    // MARK: - Models of this Mac and settings changes

    /// The user's Download click: the brain downloads the model and reports model.progress.
    public func downloadModel(_ id: String) {
        if send(.modelDownload(ModelRef(id: id)), failure: "the download did not start") {
            downloads[id] = ModelProgress(id: id, state: "downloading", bytes: 0)
        }
    }

    /// The user's Cancel click on a download; the brain answers with model.progress cancelled.
    public func cancelDownload(_ id: String) {
        _ = send(.modelCancel(ModelRef(id: id)), failure: "the download goes on")
    }

    /// Use a model of this Mac where it belongs (the voice, its voice, or every text role).
    public func useModel(_ model: LocalModel, for part: ModelPart? = nil) {
        if let message = settingsMessage?.applyUsing(model, for: part) { sendApply(message) }
    }

    /// The first provider whose key ``choice`` needs and the brain does not have.
    public func missingKey(for choice: ModelChoice) -> String? {
        guard let settings = settingsMessage, let message = settings.apply(choice) else { return nil }
        return settings.missingKeys(in: message).first
    }

    /// Apply a choice of Settings > Models.
    public func choose(_ choice: ModelChoice) {
        if case .preset(let id) = choice { return usePreset(id) }
        if let message = settingsMessage?.apply(choice) { sendApply(message) }
    }

    /// The voice name of the live voice in use, such as "marin".
    public func useVoice(_ name: String) {
        guard let settings = settingsMessage, let values = settings.raw["values"] else { return }
        sendApply(settings.apply(values.setting(["roles", "voice", "voice"], .string(name))))
    }

    /// Apply a preset of the catalogue, such as "on_this_mac". A preset that asks for approval "each" first
    /// takes approvals back, which the brain keeps across the restart the settings bring.
    public func usePreset(_ id: String) {
        guard let message = settingsMessage?.applyPreset(id) else { return }
        if LocalModel.presetApproval(id, in: settingsMessage?.raw) == "each" {
            _ = send(.approvalRevoke(ApprovalRevoke(access: nil)), failure: "approvals were not taken back")
        }
        sendApply(message)
    }

    /// The user's yes to the brain's confirmation of a settings change.
    public func confirmSettings() {
        guard let confirm = settingsConfirm, let settings = settingsMessage else { return }
        settingsConfirm = nil
        sendApply(settings.apply(confirm.values, confirmId: confirm.confirmId))
    }

    public func cancelSettings() {
        settingsConfirm = nil
    }

    private func sendApply(_ message: ClientMessage) {
        if case .settingsApply(let raw) = message { lastApplyValues = raw["values"] }
        settingsNote = nil
        _ = send(message, failure: "the settings did not change")
    }

    private func onSettingsResult(_ result: JSONValue) {
        switch result["status"]?.stringValue {
        case "confirm":
            if let values = lastApplyValues, let id = result["confirm_id"]?.stringValue {
                settingsConfirm = SettingsConfirm(values: values, confirmId: id, lines: result["lines"]?.arrayValue?.compactMap(\.stringValue) ?? [])
            }
        case "invalid":
            let errors = result["errors"]?.arrayValue?.compactMap { $0["message"]?.stringValue } ?? []
            settingsNote = "Not changed: " + (errors.isEmpty ? "the brain refused these settings." : errors.joined(separator: "; ")) + "."
        case "unchanged":
            settingsNote = "Already in use."
        case "restarting":
            settingsNote = "Jarvis restarts with the new settings."
        default:
            settingsNote = result["reason"]?.stringValue
        }
    }

    /// Send, or show that it could not go out.
    private func send(_ message: ClientMessage, failure: String) -> Bool {
        if effects?.send(message) == true { return true }
        showNotice("Not connected to the brain: \(failure).")
        return false
    }

    private func updateGate() {
        let gate = LiveGate(
            upload: connected && liveRequested && !halted && Self.uploadStates.contains(brainLive),
            frames: connected && liveRequested && !halted,
            halted: halted
        )
        guard gate != lastGate else { return }
        lastGate = gate
        effects?.gateChanged(gate)
    }
}

/// A settings change the brain asks the user to accept, with its own sentences.
public struct SettingsConfirm: Sendable, Equatable {
    public let values: JSONValue
    public let confirmId: String
    public let lines: [String]

    public init(values: JSONValue, confirmId: String, lines: [String]) {
        self.values = values
        self.confirmId = confirmId
        self.lines = lines
    }
}
