import Foundation
import Testing
@testable import JarvisCore

/// Records what the model asks of the platform side.
@MainActor
final class RecordingEffects: SessionEffects {
    var connected = true
    var sent: [ClientMessage] = []
    var calls: [String] = []
    var gates: [LiveGate] = []
    var queuedSnapshots: [UInt16] = []
    var snapshotRequests: [(UInt16, SnapshotTicket)] = []
    var shareResult: ShareInfo? = ShareInfo(label: "Notes", width: 1512, height: 982)
    var audioError: Error?
    var duringStart: (() -> Void)?
    var duringStop: (() -> Void)?

    func send(_ message: ClientMessage) -> Bool {
        guard connected else { return false }
        sent.append(message)
        return true
    }
    func silenceVoice() { calls.append("silenceVoice") }
    func gateChanged(_ gate: LiveGate) { gates.append(gate) }
    func paceChanged(_ pace: CapturePace) { calls.append("pace \(pace.screenFps)") }
    func dropFrames(_ kind: FrameKind) { calls.append("drop \(kind)") }
    func dropSnapshot(id: UInt16) -> Bool {
        let had = queuedSnapshots.contains(id)
        queuedSnapshots.removeAll { $0 == id }
        return had
    }
    func dropSnapshots() -> [UInt16] {
        defer { queuedSnapshots = [] }
        return queuedSnapshots
    }
    func enqueueSnapshot(id: UInt16, image: Data) { queuedSnapshots.append(id) }
    func forceScreenFrame() { calls.append("force") }
    func takeSnapshot(id: UInt16, ticket: SnapshotTicket) { snapshotRequests.append((id, ticket)) }
    func startAudio() async throws {
        if let audioError { throw audioError }
        calls.append("startAudio")
        duringStart?()
    }
    func stopAudio() async { calls.append("stopAudio"); duringStop?() }
    var displays: [ShareDisplay] = []
    var shareTargets: [ShareTarget] = []
    func openShare(_ target: ShareTarget) async throws -> ShareInfo? { shareTargets.append(target); return shareResult }
    func shareDisplays() -> [ShareDisplay] { displays }
    func closeShare() { calls.append("closeShare") }
    func openCamera() async throws -> String { "FaceTime HD Camera" }
    func closeCamera() { calls.append("closeCamera") }
    var cursors: [JarvisCursor?] = []
    func cursorChanged(_ cursor: JarvisCursor?) { cursors.append(cursor) }

    func sentTypes() -> [String] { sent.map(\.type) }
}

private func decode(_ json: String) -> BrainMessage { try! MessageCoding.decode(json) }

private func welcome(
    session: String = "s-1", resumed: Bool = false, halted: Bool = false, jobs: String = "[]", confirms: String = "[]", video: String = "images",
    approvals: String? = nil
) -> Welcome {
    let approvalsField = approvals.map { #","approvals":\#($0)"# } ?? ""
    let json = """
    {"type":"welcome","v":1,"session_id":"\(session)","resumed":\(resumed),"provider":"fake","model":"parrot","voice":"none",
     "audio":{"in_rate":24000,"out_rate":24000},"caps":{"video":"\(video)","max_fps":1},
     "sync":{"confirms":\(confirms),"questions":[],"jobs":\(jobs),"halted":\(halted),"pace":{"screen_fps":1,"camera_fps":0,"heartbeat_s":30}\(approvalsField)}}
    """
    guard case .welcome(let w) = decode(json) else { fatalError("bad welcome fixture") }
    return w
}

@MainActor
private final class Harness {
    var clock = 1000.0
    let effects = RecordingEffects()
    private(set) var m: SessionModel!

    init() {
        m = SessionModel(effects: effects, now: { [unowned self] in self.clock })
    }

    func open(_ w: Welcome = welcome()) { m.linkChanged(.open, welcome: w) }
    func receive(_ json: String) { m.receive(decode(json)) }

    func live() async {
        open()
        receive(#"{"type":"state","live":"listening","worker":"idle","halted":false}"#)
        await m.start()
    }
}

@MainActor
@Suite struct SessionModelTests {
    @Test func historyWaitsForCompleteChatAndRejectsStaleResults() async throws {
        let h = Harness()
        var w = welcome()
        w.caps.history = true
        h.open(w)
        h.m.listChats()
        let stale = try #require(h.m.history.pending?.request)
        h.m.listChats("notes")
        let query = try #require(h.m.history.pending?.request)
        h.receive(#"{"type":"history.result","action":"error","request":"\#(stale)","error":"Stale"}"#)
        #expect(h.m.history.error == nil)
        h.receive(#"{"type":"history.result","action":"list","request":"\#(query)","items":[{"id":"saved","title":"Notes","updated":1,"count":1,"pictures":true}],"more":false}"#)
        #expect(h.m.history.items.first?.title == "Notes")
        h.m.openChat("saved")
        let request = try #require(h.m.history.pending?.request)
        h.receive(#"{"type":"history.result","action":"line","request":"\#(request)","chat":"saved","line":{"id":"1","role":"typed","text":"hello","cut":false,"image":"/9j/2Q=="}}"#)
        #expect(h.m.history.selection == nil && h.m.transcript.isEmpty)
        h.receive(#"{"type":"history.result","action":"open","request":"\#(request)","chat":"saved"}"#)
        let selection = try #require(h.m.history.selection)
        h.m.clearChat(restoring: selection)
        #expect(h.m.transcript.first?.image == Data([0xff, 0xd8, 0xff, 0xd9]))
        h.open(w)
        await h.m.start()
        #expect(h.effects.sent.last == .liveStart(LiveStart(fresh: true, chat: "saved")))
        await h.m.stop()
        h.m.clearChat(temporary: true)
        h.open(w)
        await h.m.start()
        #expect(h.effects.sent.last == .liveStart(LiveStart(fresh: true, temporary: true)))
    }

    @Test func chatPicturesTravelWithTheirQuestionAndClearWithTheSession() async throws {
        let h = Harness()
        await h.live()
        let jpeg = Data([0xff, 0xd8, 0xff, 0xd9])
        #expect(h.m.sendText("  ", image: jpeg))
        let message = try #require(h.effects.sent.last)
        let json = try MessageCoding.encode(message)
        #expect(json.contains(jpeg.base64EncodedString()))
        #expect(h.m.transcript.last?.image == jpeg)
        #expect(h.m.transcript.last?.text == "What’s in this image?")
        for index in 0...SessionModel.chatImagesKept {
            h.receive(#"{"type":"transcript","role":"model","text":"picture","image":"/9j/2Q==","turn":\#(index),"final":true}"#)
        }
        #expect(h.m.transcript.last?.image == jpeg)
        #expect(h.m.transcript.compactMap(\.image).count == SessionModel.chatImagesKept)
        #expect(h.m.transcript.first?.image == nil)
        await h.m.stop()
        h.m.clearChat()
        #expect(h.m.transcript.isEmpty && !h.m.liveRequested && !h.m.connected)
        #expect(h.m.brainLive == "off")
        h.open(welcome(session: "fresh", video: "none"))
        await h.m.start()
        #expect(h.effects.sent.last == .liveStart(LiveStart(fresh: true)))
        h.receive(#"{"type":"state","live":"listening","worker":"idle","halted":false}"#)
        #expect(!h.m.sendText("read it", image: jpeg))
        #expect(h.m.transcript.isEmpty)
        await h.m.stop()
        #expect(!h.m.freshChat)
    }

    @Test func welcomeTellsTheBrainTheMediaState() {
        let h = Harness()
        h.open()
        #expect(h.m.connected)
        #expect(h.effects.sent == [.mediaState(MediaState(mic: "muted", screen: "off", camera: "off"))])
        #expect(h.m.pace.screenFps == 1)
        #expect(h.m.stateLabel == "off")
    }

    @Test func resumedWelcomeKeepsVoiceAndStopsAnEndedLiveRun() {
        let h = Harness()
        h.open(welcome(resumed: true))
        #expect(h.effects.sentTypes() == ["live.stop", "media.state"])
    }

    @Test func shortcutStartsOnceWakesAndNeverOverridesStopOrCap() async {
        let h = Harness()
        h.open()
        await h.m.talkShortcut()
        await h.m.talkShortcut()
        #expect(h.effects.calls.filter { $0 == "startAudio" }.count == 1)
        h.receive(#"{"type":"state","live":"standby","worker":"idle","halted":false}"#)
        await h.m.talkShortcut()
        #expect(h.effects.sent.last == .wake(Reason(reason: "shortcut")))
        h.receive(#"{"type":"state","live":"speaking","worker":"idle","halted":false}"#)
        await h.m.talkShortcut()
        #expect(h.effects.sent.last == .interrupt)
        await h.m.stop()
        h.receive(#"{"type":"state","live":"off","worker":"idle","halted":true}"#)
        await h.m.startOnLaunch()
        await h.m.talkShortcut()
        h.receive(#"{"type":"state","live":"capped","worker":"idle","halted":false}"#)
        await h.m.talkShortcut()
        #expect(h.effects.calls.filter { $0 == "startAudio" }.count == 1)
        #expect(!h.m.liveRequested)
    }

    @Test func startSendsLiveStartAndOpensTheGate() async {
        let h = Harness()
        await h.live()
        #expect(h.m.liveRequested)
        #expect(h.effects.calls.contains("startAudio"))
        #expect(h.effects.sentTypes().suffix(2) == ["media.state", "live.start"])
        #expect(h.effects.gates.last == LiveGate(upload: true, frames: true, halted: false))
    }

    @Test func stopDuringMicPermissionWinsEvenIfPermissionIsGranted() async {
        let h = Harness()
        h.open()
        h.effects.duringStart = { [unowned h] in h.m.halt(reason: "stop button") }
        await h.m.start()
        #expect(h.m.halted && !h.m.starting && !h.m.liveRequested)
        #expect(h.effects.sentTypes() == ["media.state", "halt"])
        #expect(h.effects.calls.last == "stopAudio")
        h.effects.duringStart = nil
        await h.m.start()
        #expect(!h.m.halted && h.m.liveRequested)
        #expect(h.effects.sentTypes().suffix(3) == ["resume", "media.state", "live.start"])
    }

    @Test func aDraftIsNotSentUntilVoiceIsReady() async {
        let h = Harness()
        h.open()
        await h.m.start()
        for live in ["off", "connecting", "capped"] {
            h.receive(#"{"type":"state","live":"\#(live)","worker":"idle","halted":false}"#)
            #expect(!h.m.canType && !h.m.sendText("Hold on"))
        }
        #expect(h.m.transcript.isEmpty)
        h.receive(#"{"type":"state","live":"standby","worker":"idle","halted":false}"#)
        #expect(h.m.canType && h.m.sendText("Wake up"))
    }

    @Test func audioFailureIsShown() async {
        let h = Harness()
        h.effects.audioError = NSError(domain: "x", code: 1, userInfo: [NSLocalizedDescriptionKey: "no microphone"])
        h.open()
        await h.m.start()
        #expect(!h.m.liveRequested)
        #expect(h.m.notice == "Could not start audio: no microphone")
    }

    @Test func startFailureReleasesMicAndStopSerializesSessionChanges() async {
        let h = Harness()
        h.open()
        h.effects.connected = false
        await h.m.start()
        #expect(!h.m.liveRequested && h.effects.calls.last == "stopAudio" && h.m.notice != nil)
        h.effects.connected = true
        await h.m.start()
        h.effects.duringStop = { #expect(!h.m.canStart && !h.m.canSwitchChat) }
        await h.m.stop()
        h.effects.duringStop = nil
        #expect(h.m.canStart && h.m.canSwitchChat)
    }

    @Test func insightPanelsRequireFinalModelRows() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"transcript","role":"model","text":"Plan","final":true,"turn":1,"panel":{"title":"Plan","kind":"chart","rows":[["May","42"]]}}"#)
        #expect(h.m.insight?.rows == [["May", "42"]])
        h.receive(#"{"type":"transcript","role":"model","text":"Bad","final":true,"turn":2,"panel":{"title":"Bad","kind":"chart","rows":[["May","NaN"]]}}"#)
        #expect(h.m.insight?.title == "Plan")
        h.receive(#"{"type":"transcript","role":"user","text":"Test","final":true,"turn":3,"panel":{"title":"Test","kind":"table","rows":[["June","43"]]}}"#)
        #expect(h.m.insight?.title == "Plan")
    }

    @Test func latePartialDoesNotReplaceTheFinalTranscript() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"transcript","role":"model","text":"Finished","final":true,"turn":1}"#)
        h.receive(#"{"type":"transcript","role":"model","text":"Fin","final":false,"turn":1}"#)
        #expect(h.m.transcript.last?.text == "Finished" && h.m.transcript.last?.final == true)
    }

    @Test func modeSwitchIsAvailableWhileStoppedButNotDuringAnApprovalOrReconnect() async {
        let h = Harness()
        #expect(!h.m.canChangePermissionMode)
        await h.live()
        let chat = h.m.chatID
        h.receive(#"{"type":"transcript","role":"user","text":"Plan my day","turn":1,"final":true}"#)
        #expect(h.m.canChangePermissionMode)
        h.receive(#"{"type":"confirm.request","confirm_id":"c-3","job_id":"job-5","action":"worker.write","detail":"g","question":"?","tier":"click","expires_ms":30000}"#)
        #expect(!h.m.canChangePermissionMode)
        h.m.halt(reason: "stop button")
        #expect(h.m.canChangePermissionMode)
        h.m.linkChanged(.connecting)
        h.m.socketLost()
        #expect(!h.m.canChangePermissionMode)
        h.effects.sent = []
        h.open(welcome(session: "s-2"))
        #expect(h.effects.sentTypes().first == "halt")
        #expect(h.m.halted && h.m.canChangePermissionMode)
        #expect(h.m.chatID == chat && h.m.transcript.last?.text == "Plan my day")
        #expect(h.effects.gates.last?.upload == false)
    }

    @Test func reconnectAfterANewBrainSessionStartsLiveAgain() async {
        let h = Harness()
        await h.live()
        h.m.socketLost()
        h.m.linkChanged(.reconnecting(inSeconds: 0.5))
        #expect(h.effects.calls.contains("silenceVoice"))
        h.effects.sent = []
        h.open(welcome(session: "s-2"))
        #expect(h.effects.sentTypes() == ["media.state", "live.start"])
    }

    @Test func uploadOnlyInLiveStates() async {
        let h = Harness()
        await h.live()
        h.receive(#"{"type":"state","live":"capped","worker":"idle","halted":false}"#)
        #expect(h.effects.gates.last?.upload == false)
        h.receive(#"{"type":"state","live":"standby","worker":"idle","halted":false}"#)
        #expect(h.effects.gates.last?.upload == true, "standby listens for the voice wake")
        #expect(h.m.showsWake)
    }

    @Test func transcriptPartialsReplaceAndCutLinesStay() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"transcript","role":"user","text":"What is","final":false,"turn":1}"#)
        h.receive(#"{"type":"transcript","role":"user","text":"What is two plus two","final":true,"turn":1}"#)
        h.receive(#"{"type":"transcript","role":"model","text":"Four, and","final":false,"turn":2}"#)
        #expect(h.m.transcript.count == 2)
        #expect(h.m.transcript[1].speaking)
        h.receive(#"{"type":"transcript","role":"model","text":"Four","final":true,"turn":2,"cut":true}"#)
        h.receive(#"{"type":"transcript","role":"model","text":"Four, and more","final":true,"turn":2}"#)
        #expect(h.m.transcript[1].text == "Four" && h.m.transcript[1].cut && !h.m.transcript[1].speaking)
        h.receive(#"{"type":"transcript","role":"user","text":" ","final":true,"turn":3}"#)
        #expect(h.m.transcript[2].noWords)
    }

    @Test func turnsOfANewSessionAreNewLines() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"transcript","role":"user","text":"one","final":true,"turn":1}"#)
        h.open(welcome(session: "s-2"))
        h.receive(#"{"type":"transcript","role":"user","text":"two","final":true,"turn":1}"#)
        #expect(h.m.transcript.map(\.text) == ["one", "two"])
    }

    @Test func transcriptKeepsTheNewestLines() {
        let h = Harness()
        h.open()
        for turn in 0..<310 { h.receive(#"{"type":"transcript","role":"user","text":"t\#(turn)","final":true,"turn":\#(turn)}"#) }
        #expect(h.m.transcript.count == 300)
        #expect(h.m.transcript.first?.text == "t10")
    }

    @Test func toolStatusLineAndNotice() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"tool","call_id":"c1","name":"look_closely","phase":"start","text":"x"}"#)
        #expect(h.m.toolStatus(now: h.clock)?.text == "Looking closely...")
        h.receive(#"{"type":"tool","call_id":"c1","name":"look_closely","phase":"error","text":"no snapshot"}"#)
        #expect(h.m.toolStatus(now: h.clock)! == ("no snapshot", true))
        #expect(h.m.toolStatus(now: h.clock + 4) == nil)
        h.receive(#"{"type":"tool","call_id":"c2","name":"run_task","phase":"denied","text":""}"#)
        #expect(h.m.toolStatus(now: h.clock)?.text == "run_task was refused")
    }

    @Test func readJobLifecycle() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"task","job_id":"job-3","phase":"started","text":"find the port","cost_usd":0}"#)
        #expect(h.m.job?.state == .running && h.m.job?.accessText == "read-only")
        for i in 0..<7 { h.receive(#"{"type":"task","job_id":"job-3","phase":"note","text":"n\#(i)","cost_usd":0.01}"#) }
        #expect(h.m.job?.notes == (0..<7).map { "n\($0)" }, "every step is kept for the live feed")
        h.clock += 12
        h.receive(#"{"type":"task","job_id":"job-3","phase":"done","text":"It is in config.py","cost_usd":0.05}"#)
        #expect(h.m.job?.state == .done && h.m.job?.result == "It is in config.py" && h.m.job?.elapsedS == 12)
        #expect(h.m.job?.undo == false)
        h.receive(#"{"type":"task","job_id":"job-3","phase":"note","text":"late","cost_usd":0.05}"#)
        #expect(h.m.job?.notes.last == "n6", "no notes after the end")
        h.receive(#"{"type":"transcript","role":"user","text":"and the tests?","final":true,"turn":4}"#)
        h.receive(#"{"type":"task","job_id":"job-4","phase":"started","text":"run the tests","cost_usd":0}"#)
        #expect(h.m.job?.id == "job-4" && h.m.jobHistory.map(\.id) == ["job-3"], "the ended job moves to the history")
        #expect(h.m.feedJobs.map(\.id) == ["job-3", "job-4"])
        #expect(h.m.jobAnchors["job-4"] == "s-1:user:4", "a job sits beside the line it started after")
        h.receive(#"{"type":"task","job_id":"job-3","phase":"started","text":"find the port","cost_usd":0}"#)
        #expect(h.m.feedJobs.map(\.id) == ["job-4", "job-3"], "a job that comes back is shown once")
    }

    @Test func writeJobUndo() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"task","job_id":"job-5","phase":"waiting","text":"fix","cost_usd":0,"access":"write"}"#)
        h.receive(#"{"type":"task","job_id":"job-5","phase":"started","text":"fix","cost_usd":0,"access":"write"}"#)
        h.receive(#"{"type":"task","job_id":"job-5","phase":"done","text":"fixed","cost_usd":0.3,"undo":true}"#)
        #expect(h.m.undoJobId == "job-5")
        h.m.undoJob()
        #expect(h.effects.sent.last == .taskUndo(JobRef(jobId: "job-5")))
        #expect(h.m.job?.undoing == true && h.m.undoJobId == nil)
        h.receive(#"{"type":"error","code":"undo_failed","message":"restore failed","fatal":false}"#)
        #expect(h.m.job?.undoing == false && h.m.undoJobId == "job-5")
        h.m.undoJob()
        h.receive(#"{"type":"task","job_id":"job-5","phase":"undone","text":"Undone: restored","cost_usd":0.3}"#)
        #expect(h.m.job?.undoneText == "Undone: restored" && !h.m.job!.showsUndo)
    }

    @Test func controlJobNeverOffersUndoAndBlocksSources() async {
        let h = Harness()
        await h.live()
        h.receive(#"{"type":"task","job_id":"job-8","phase":"started","text":"open calendar","cost_usd":0,"access":"control","dry_run":true}"#)
        #expect(h.m.controlRunning && !h.m.canStartSource)
        #expect(!h.m.canSwitchChat && !h.m.canType && !h.m.sendText("keep my draft"))
        #expect(!h.effects.sentTypes().contains("text"))
        #expect(h.m.controlBanner?.contains("Dry run") == true)
        #expect(h.m.job?.accessText == "dry run: shows what it would do")
        await h.m.startSharing()
        #expect(h.m.share == .off)
        h.receive(#"{"type":"task","job_id":"job-8","phase":"done","text":"done","cost_usd":0,"undo":true}"#)
        #expect(h.m.job?.undo == false)
        #expect(h.m.controlBanner == nil)
    }

    @Test func stopJobWaitsForTheBrain() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"task","job_id":"job-3","phase":"started","text":"g","cost_usd":0}"#)
        h.m.stopJob()
        #expect(h.effects.sent.last == .taskStop(JobRef(jobId: "job-3")))
        #expect(h.m.job?.stopping == true && h.m.job?.state == .running)
        h.receive(#"{"type":"task","job_id":"job-3","phase":"stopped","text":"Stopped","cost_usd":0}"#)
        #expect(h.m.job?.state == .stopped && h.m.job?.stopping == false)
    }

    @Test func syncRedrawsTheJobAndKeepsKnownFields() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"task","job_id":"job-3","phase":"started","text":"find it","cost_usd":0}"#)
        h.receive(#"{"type":"task","job_id":"job-3","phase":"note","text":"read a.py","cost_usd":0.02}"#)
        h.open(welcome(resumed: true, jobs: #"[{"job_id":"job-3","state":"running","elapsed_s":40}]"#))
        #expect(h.m.job?.goal == "find it" && h.m.job?.notes == ["read a.py"] && h.m.job?.costUsd == 0.02)
        #expect(h.m.job?.elapsed(now: h.clock) == 40)
        h.open(welcome(resumed: true, jobs: #"[{"job_id":"job-3","state":"done","elapsed_s":61,"summary":"found","undo":true,"access":"control"}]"#))
        #expect(h.m.job?.result == "found" && h.m.job?.undo == false)
        h.open(welcome(session: "s-9"))
        #expect(h.m.job == nil)
    }

    @Test func confirmCardArmsThenAnswersOnce() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"task","job_id":"job-7","phase":"waiting","text":"g","cost_usd":0,"access":"control","dry_run":true}"#)
        h.receive(#"{"type":"confirm.request","confirm_id":"c-1","job_id":"job-7","action":"worker.control","detail":"g","question":"Allow?","tier":"click","expires_ms":60000}"#)
        let card = h.m.confirms[0]
        #expect(card.title == "Look at your screen? Dry run: nothing is clicked." && card.allowLabel == "Allow dry run")
        h.m.answerConfirm("c-1", yes: true, via: "click")
        #expect(h.m.confirms[0].answer == nil, "Allow is not armed in the first second")
        h.clock += 1
        h.m.answerConfirm("c-1", yes: true, via: "click")
        h.m.answerConfirm("c-1", yes: false, via: "click")
        #expect(h.effects.sent.filter { $0.type == "confirm.reply" } == [.confirmReply(ConfirmReply(confirmId: "c-1", yes: true, via: "click"))])
        #expect(h.m.confirms[0].status(now: h.clock) == "Allowed: starting...")
        h.receive(#"{"type":"confirm.closed","confirm_id":"c-1","outcome":"yes","by":"click"}"#)
        #expect(h.m.confirms.isEmpty)
    }

    @Test func denyIsNotDelayedAndCardsTimeOut() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"confirm.request","confirm_id":"c-2","job_id":"job-5","action":"worker.write","detail":"g","question":"Allow?","tier":"click","expires_ms":3000}"#)
        #expect(h.m.confirms[0].title == nil && h.m.confirms[0].status(now: h.clock) == "3 s left")
        h.m.answerConfirm("c-2", yes: false, via: "key")
        #expect(h.effects.sent.last == .confirmReply(ConfirmReply(confirmId: "c-2", yes: false, via: "key")))
        h.clock += 3
        h.m.tick()
        #expect(h.m.confirms.isEmpty)
    }

    @Test func haltClosesCardsAndAbandonsSnapshots() async {
        let h = Harness()
        await h.live()
        await h.m.startSharing()
        h.receive(#"{"type":"confirm.request","confirm_id":"c-3","job_id":"job-5","action":"worker.write","detail":"g","question":"?","tier":"click","expires_ms":30000}"#)
        h.effects.queuedSnapshots = [9]
        h.m.halt(reason: "stop button")
        #expect(h.effects.sent.contains(.halt(Reason(reason: "stop button"))))
        #expect(h.effects.sent.contains(.snapshotFailed(SnapshotFailed(id: 9, reason: "capture_failed"))))
        #expect(h.m.confirms.isEmpty && h.m.halted && h.m.showsResume)
        #expect(h.effects.calls.contains("silenceVoice"))
        #expect(h.effects.gates.last == LiveGate(upload: false, frames: false, halted: true))
        h.receive(#"{"type":"confirm.request","confirm_id":"c-4","job_id":"job-5","action":"worker.write","detail":"g","question":"?","tier":"click","expires_ms":30000}"#)
        #expect(h.m.confirms.isEmpty, "no card while stopped")
        #expect(!h.m.sendText("hello"))
        h.m.resume()
        #expect(h.effects.sent.last == .resume(Reason()))
        #expect(!h.m.haltRequested)
    }

    @Test func stopWhileDisconnectedReachesTheBrainOnReconnect() {
        let h = Harness()
        h.open()
        h.m.socketLost()
        h.effects.connected = false
        h.m.halt(reason: "stop button")
        #expect(h.m.notice?.contains("could not reach the brain") == true)
        h.effects.connected = true
        h.open(welcome(resumed: true))
        #expect(h.effects.sent.contains(.halt(Reason(reason: "stop while disconnected"))))
        #expect(h.m.halted)
    }

    @Test func tooLongTextIsNotSent() async {
        let h = Harness()
        await h.live()
        #expect(!h.m.sendText(String(repeating: "a", count: 4001)))
        #expect(h.m.notice?.contains("at most 4000") == true)
        #expect(h.m.sendText(String(repeating: "é", count: 4000)))
    }

    @Test func haltedWelcomeShowsNoCards() {
        let h = Harness()
        h.open(welcome(halted: true, confirms: #"[{"confirm_id":"c-12","job_id":"job-3","action":"worker.write","detail":"x","question":"?","tier":"click","expires_ms":21000}]"#))
        #expect(h.m.halted && h.m.confirms.isEmpty)
        h.open(welcome(resumed: true, confirms: #"[{"confirm_id":"c-12","job_id":"job-3","action":"worker.write","detail":"x","question":"?","tier":"click","expires_ms":21000}]"#))
        #expect(h.m.confirms.map(\.id) == ["c-12"])
    }

    @Test func snapshotRequestWithoutSharingFailsAtOnce() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"snapshot.request","id":9,"source":"screen"}"#)
        h.receive(#"{"type":"snapshot.request","id":10,"source":"camera"}"#)
        #expect(h.effects.sent.suffix(2) == [
            .snapshotFailed(SnapshotFailed(id: 9, reason: "not_sharing")),
            .snapshotFailed(SnapshotFailed(id: 10, reason: "capture_failed")),
        ])
    }

    @Test func theShareMenuOffersTheWholeScreenAndOneWindowDefaultFirst() {
        #expect(ShareChoice.all(displays: []) == [
            ShareChoice(title: "Whole screen", target: .display(id: 0)), ShareChoice(title: "One window…", target: .window),
        ])
        #expect(ShareChoice.all(displays: [ShareDisplay(id: 7, name: "Built-in")], preferred: .window).map(\.target) == [.window, .display(id: 7)])
        let two = ShareChoice.all(displays: [ShareDisplay(id: 1, name: "Built-in"), ShareDisplay(id: 2, name: "LG UltraFine")])
        #expect(two.map(\.title) == ["Whole screen: Built-in", "Whole screen: LG UltraFine", "One window…"])
        #expect(two.map(\.target) == [.display(id: 1), .display(id: 2), .window])
    }

    @Test func theShareModeIsSavedAndReadBack() {
        let store = UserDefaults(suiteName: "dev.jarvis.app.share-mode-tests")!
        store.removePersistentDomain(forName: "dev.jarvis.app.share-mode-tests")
        #expect(ShareKind.saved(in: store) == .screen, "whole screen unless the user chose otherwise")
        store.set("window", forKey: ShareKind.defaultsKey)
        #expect(ShareKind.saved(in: store) == .window)
    }

    @Test func aWholeScreenShareIsNamedSentAsScreenAndPausesForDeniedApps() async {
        let h = Harness()
        h.effects.displays = [ShareDisplay(id: 1, name: "Built-in"), ShareDisplay(id: 2, name: "LG")]
        h.effects.shareResult = ShareInfo(label: "Whole screen", width: 3024, height: 1964, kind: .screen)
        await h.live()
        #expect(h.m.shareChoices.count == 3)
        await h.m.startSharing(.display(id: 2))
        #expect(h.effects.shareTargets == [.display(id: 2)])
        #expect(h.m.shareKind == .screen && h.m.shareTitle == "Whole screen")
        #expect(h.effects.sent.last == .mediaState(MediaState(mic: "on", screen: "on", camera: "off", w: 3024, h: 1964, share: "screen")))
        h.m.sharePaused("1Password")
        #expect(h.m.sharePausedFor == "1Password" && h.m.shareTitle == "Whole screen · paused")
        h.m.sharePaused(nil)
        #expect(h.m.shareTitle == "Whole screen")
        h.m.sharePaused("1Password")
        h.m.stopSharing()
        #expect(h.m.sharePausedFor == nil && h.m.shareTitle == nil)
        #expect(h.effects.sent.last == .mediaState(MediaState(mic: "on", screen: "off", camera: "off")))
        // A window share is never paused, and keeps the window's name.
        h.effects.shareResult = ShareInfo(label: "Notes", width: 1512, height: 982)
        await h.m.startSharing()
        h.m.sharePaused("1Password")
        #expect(h.m.sharePausedFor == nil && h.m.shareTitle == "Notes window")
    }

    @Test func snapshotIsQueuedOnlyForTheSameSocketAndShare() async throws {
        let h = Harness()
        await h.live()
        await h.m.startSharing()
        #expect(h.effects.sent.last == .mediaState(MediaState(mic: "on", screen: "on", camera: "off", w: 1512, h: 982, share: "window")))
        h.receive(#"{"type":"snapshot.request","id":1,"source":"screen"}"#)
        let (id, ticket) = try #require(h.effects.snapshotRequests.last)
        h.m.snapshotTaken(id: id, ticket: ticket, result: .success(Data([1])))
        #expect(h.effects.queuedSnapshots == [1])

        h.receive(#"{"type":"snapshot.request","id":2,"source":"screen"}"#)
        h.receive(#"{"type":"snapshot.cancel","id":2}"#)
        let second = try #require(h.effects.snapshotRequests.last)
        h.m.snapshotTaken(id: second.0, ticket: second.1, result: .success(Data([1])))
        #expect(h.effects.queuedSnapshots == [1], "cancelled while encoding")

        h.receive(#"{"type":"snapshot.request","id":3,"source":"screen"}"#)
        let third = try #require(h.effects.snapshotRequests.last)
        h.open(welcome(resumed: true))
        h.m.snapshotTaken(id: third.0, ticket: third.1, result: .success(Data([1])))
        #expect(!h.effects.queuedSnapshots.contains(3), "the socket it was for is gone")

        h.receive(#"{"type":"snapshot.request","id":4,"source":"screen"}"#)
        let fourth = try #require(h.effects.snapshotRequests.last)
        h.m.snapshotTaken(id: fourth.0, ticket: fourth.1, result: .failure(Capture.SnapshotError.tooLarge(1)))
        #expect(h.effects.sent.last == .snapshotFailed(SnapshotFailed(id: 4, reason: "capture_failed")))
    }

    @Test func stoppingTheShareFailsPendingSnapshots() async throws {
        let h = Harness()
        await h.live()
        await h.m.startSharing()
        h.receive(#"{"type":"snapshot.request","id":5,"source":"screen"}"#)
        h.m.stopSharing()
        #expect(h.effects.calls.contains("closeShare"))
        #expect(h.effects.sent.contains(.snapshotFailed(SnapshotFailed(id: 5, reason: "not_sharing"))))
        #expect(h.effects.sent.last == .mediaState(MediaState(mic: "on", screen: "off", camera: "off")))
    }

    @Test func cancelledPickerSharesNothing() async {
        let h = Harness()
        await h.live()
        h.effects.shareResult = nil
        await h.m.startSharing()
        #expect(h.m.share == .off)
    }

    @Test func endSessionReleasesEverythingLiveStopFirst() async {
        let h = Harness()
        await h.live()
        await h.m.startSharing()
        await h.m.startCamera()
        #expect(h.m.camera == .on(label: "FaceTime HD Camera"))
        h.effects.sent = []
        await h.m.stop()
        #expect(h.effects.sentTypes() == ["live.stop", "media.state"])
        #expect(h.effects.sent.last == .mediaState(MediaState(mic: "muted", screen: "off", camera: "off")))
        #expect(h.effects.calls.suffix(1) == ["stopAudio"])
        #expect(h.effects.calls.contains("closeShare") && h.effects.calls.contains("closeCamera"))
    }

    @Test func cameraWithoutVisionWarns() async {
        let h = Harness()
        h.open(welcome(video: "none"))
        await h.m.start()
        await h.m.startCamera()
        #expect(h.m.notice?.contains("cannot see images") == true)
    }

    @Test func zeroPaceDropsQueuedFrames() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"capture.pace","screen_fps":0,"camera_fps":0.5,"heartbeat_s":30}"#)
        #expect(h.effects.calls.suffix(2) == ["pace 0.0", "drop screen"])
    }

    @Test func memoryPanel() {
        let h = Harness()
        h.open()
        h.m.toggleMemory()
        #expect(h.effects.sent.last == .memoryList && h.m.memory.loading)
        #expect(h.m.memory.status(connected: true) == "Loading...")
        h.receive(#"{"type":"memory.items","items":[{"memory_id":"m-1","text":"Prefers metric units.","source":"user_speech","created":"2026-12-18T21:04:05Z"}]}"#)
        #expect(h.m.memory.status(connected: true) == "1 fact")
        h.m.deleteMemory("m-1")
        #expect(h.effects.sent.last == .memoryDelete(MemoryRef(memoryId: "m-1")))
        h.receive(#"{"type":"error","code":"memory_off","message":"memory is off","fatal":false}"#)
        #expect(h.m.memory.status(connected: true) == "memory is off" && h.m.memory.deleting.isEmpty)
        h.receive(#"{"type":"memory.added","memory_id":"m-2","text":"Likes tea.","source":"user_speech"}"#)
        #expect(h.m.transcript.last?.text == "remembered: Likes tea.")
        #expect(h.effects.sent.last == .memoryList, "the open panel asks again")
    }

    @Test func notConnectedActionsSayWhy() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"task","job_id":"job-3","phase":"started","text":"g","cost_usd":0}"#)
        h.effects.connected = false
        h.m.stopJob()
        #expect(h.m.notice == "Not connected to the brain: the job was not stopped.")
        #expect(h.m.job?.stopping == false)
    }

    @Test func typedTextIsShownOnceSent() async {
        let h = Harness()
        await h.live()
        #expect(h.m.sendText("  hello  "))
        #expect(h.effects.sent.last == .text(TextInput(text: "hello")))
        #expect(h.m.transcript.last?.role == .typed && h.m.transcript.last?.text == "hello")
        #expect(!h.m.sendText("   "))
    }

    @Test func wakeOnlyInStandby() {
        let h = Harness()
        h.open()
        h.m.wake(reason: "click")
        #expect(!h.effects.sentTypes().contains("wake"))
        h.receive(#"{"type":"state","live":"standby","worker":"idle","halted":false}"#)
        h.m.wake(reason: "space")
        #expect(h.effects.sent.last == .wake(Reason(reason: "space")))
    }

    @Test func clientCallsAreRefused() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"client.call","call_id":"cc-1","name":"ax_table","args":{},"deadline_s":10}"#)
        guard case .clientResult(let result) = h.effects.sent.last else {
            Issue.record("no client.result")
            return
        }
        #expect(result.callId == "cc-1" && !result.ok && result.output == .null)
    }

    @Test func fatalErrorAndFailedLink() async {
        let h = Harness()
        await h.live()
        await h.m.startSharing()
        h.receive(#"{"type":"error","code":"protocol_version","message":"v2","fatal":true}"#)
        #expect(h.m.notice?.contains("fatal error (protocol_version)") == true)
        h.m.linkChanged(.failed("Lost the connection to the brain for 60 s."))
        #expect(h.m.share == .off && h.m.stateLabel == "offline")
        #expect(h.m.notice == "Lost the connection to the brain for 60 s.")
    }

    @Test func questionsAreAnsweredByTyping() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"question","question_id":"q-4","job_id":"job-3","text":"Which branch?","expires_ms":30000}"#)
        h.m.answerQuestion("q-4", text: " main ")
        #expect(h.effects.sent.last == .questionReply(QuestionReply(questionId: "q-4", text: "main", via: "typed")))
        h.receive(#"{"type":"question.closed","question_id":"q-4","outcome":"answered"}"#)
        #expect(h.m.questions.isEmpty)
    }
}

@Suite struct DisplayTests {
    @Test func usageText() {
        let usage = Usage(usdSession: 0.42, usdHour: 2.5, usdToday: 1.37, capHourUsd: 3, capDayUsd: 0, estimated: true)
        let view = Display.usage(usage)
        #expect(view.text == "est. session $0.42 · hour $2.50 of $3.00 · today $1.37 (no cap)")
        #expect(view.level == .warn)
        #expect(Display.usage(Usage(usdSession: 0, usdHour: 0, usdToday: 10, capHourUsd: 0, capDayUsd: 10, estimated: false)).level == .over)
    }

    @Test func createdTime() {
        #expect(Display.created("2026-12-18T21:04:05Z") == "2026-12-18 21:04 UTC")
        #expect(Display.created("yesterday") == "yesterday")
    }

    @Test func capQuestion() {
        let day = Usage(usdSession: 0, usdHour: 1, usdToday: 10, capHourUsd: 3, capDayUsd: 10, estimated: true)
        #expect(Display.capQuestion(day).contains("daily cost limit of $10.00"))
        #expect(Display.capQuestion(nil).hasPrefix("Jarvis stopped at a cost limit."))
    }
}

/// Seeing and steering what a control job does: the app it works in, the cards, the approvals, Jarvis's
/// own cursor, and Interrupt.
@MainActor
@Suite struct ControlAndInterruptTests {
    private let backgroundWaiting = #"{"type":"task","job_id":"job-9","phase":"waiting","text":"add milk","cost_usd":0,"access":"control","app":"Notes"}"#
    private let backgroundCard = #"""
    {"type":"confirm.request","confirm_id":"c-14","job_id":"job-9","action":"worker.control","detail":"add milk","question":"Allow Jarvis to work in Notes?","tier":"click","expires_ms":60000,"options":["once","session"]}
    """#
    private let backgroundStarted = #"{"type":"task","job_id":"job-9","phase":"started","text":"add milk","cost_usd":0,"access":"control","app":"Notes","approval":"click"}"#
    private let cursorBegin = #"""
    {"type":"cursor","job_id":"job-9","phase":"begin","mode":"background","x":812.0,"y":344.0,"label":"click at 512, 300","window":{"id":4711,"app":"Notes","bundle_id":"com.apple.Notes","x":300.0,"y":80.0,"w":900.0,"h":640.0}}
    """#

    @Test func backgroundCardOffersAllowForThisSession() {
        let h = Harness()
        h.open()
        h.receive(backgroundWaiting)
        #expect(h.m.job?.stateText == "Waiting for your OK in Notes")
        h.receive(backgroundCard)
        let card = h.m.confirms[0]
        #expect(card.offersSession && card.allowLabel == "Allow once")
        #expect(card.title == "Work in Notes with my own pointer?")
        h.clock += 1
        h.m.answerConfirm("c-14", yes: true, via: "click", forSession: true)
        #expect(h.effects.sent.last == .confirmReply(ConfirmReply(confirmId: "c-14", yes: true, via: "click", remember: "session")))
        #expect(h.m.confirms[0].status(now: h.clock) == "Allowed for this session: starting...")
        h.receive(backgroundStarted)
        #expect(h.m.job?.stateText == "Working in Notes" && h.m.job?.app == "Notes" && h.m.job?.approvalText == nil)
        #expect(h.m.controlBanner == "Jarvis is working in Notes with its own cursor. Press STOP or say: Jarvis, stop.")
    }

    @Test func allowForTheSessionNeedsTheCardToOfferIt() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"confirm.request","confirm_id":"c-7","job_id":"job-7","action":"worker.control","detail":"g","question":"Allow?","tier":"click","expires_ms":60000}"#)
        h.clock += 1
        h.m.answerConfirm("c-7", yes: true, via: "click", forSession: true)
        h.m.answerConfirm("c-7", yes: false, via: "click", forSession: true)
        #expect(!h.effects.sentTypes().contains("confirm.reply"))
        #expect(h.m.confirms[0].allowLabel == "Allow control" && !h.m.confirms[0].offersSession)
    }

    @Test func jobAllowedWithoutAClickSaysHow() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"task","job_id":"job-10","phase":"started","text":"g","cost_usd":0,"access":"control","app":"Notes","approval":"session"}"#)
        #expect(h.m.job?.approvalText == "allowed for this session")
        h.open(welcome(resumed: true, jobs: #"[{"job_id":"job-10","state":"running","elapsed_s":3,"access":"control","app":"Notes"}]"#))
        #expect(h.m.job?.app == "Notes" && h.m.job?.approval == "session", "a reconnect keeps what the summary lacks")
    }

    @Test func approvalsAreShownAndTakenBack() {
        let h = Harness()
        h.open(welcome(approvals: #"[{"access":"control","until":"brain_stop","text":"work in Notes in the background with its own cursor","app":"Notes"}]"#))
        #expect(h.m.approvals == [Approval(access: "control", until: "brain_stop", text: "work in Notes in the background with its own cursor", app: "Notes")])
        h.m.revokeApprovals(access: "control")
        #expect(h.effects.sent.last == .approvalRevoke(ApprovalRevoke(access: "control")))
        h.receive(#"{"type":"approvals","approvals":[]}"#)
        #expect(h.m.approvals.isEmpty)
        h.receive(#"{"type":"approvals","approvals":[{"access":"write","until":"setting","text":"change files in /work"}]}"#)
        h.open(welcome(session: "s-2"))
        #expect(h.m.approvals.isEmpty, "a welcome without the list means none")
        h.receive(#"{"type":"approvals","approvals":[{"access":"write","until":"setting","text":"change files in /work"}]}"#)
        h.m.brainProcessChanged(.stopped("exit 1"))
        #expect(h.m.approvals.isEmpty, "a brain that stopped holds no approvals")
    }

    @Test func approvalsGroupByAccessLevelForTakeBack() {
        let groups = ApprovalGroup.groups([
            Approval(access: "control", until: "brain_stop", text: "work in Notes", app: "Notes"),
            Approval(access: "write", until: "setting", text: "change files in /work"),
            Approval(access: "control", until: "brain_stop", text: "work in Safari", app: "Safari"),
        ])
        #expect(groups.map(\.access) == ["control", "write"])
        #expect(groups[0].lines == ["work in Notes", "work in Safari"] && groups[0].takeBackLabel == "Take back (apps)")
        #expect(groups[1].lines == ["change files in /work (by setting)"] && groups[1].takeBackLabel == "Take back (files)")
    }

    @Test func cursorFollowsTheRunningControlJobAndEndsWithIt() throws {
        let h = Harness()
        h.open()
        h.receive(backgroundStarted)
        h.receive(cursorBegin)
        let begun = try #require(h.m.cursor)
        #expect(begun.x == 812 && begun.y == 344 && begun.mode == "background" && begun.text == "click at 512, 300")
        #expect(begun.window?.app == "Notes" && begun.window?.w == 900 && begun.outcome == nil)
        #expect(h.effects.cursors.last == begun)
        h.receive(#"{"type":"cursor","job_id":"job-9","phase":"end","mode":"background","x":812.0,"y":344.0,"label":"click at 512, 300","outcome":"refused"}"#)
        #expect(h.m.cursor?.text == "click at 512, 300 (refused)")
        h.receive(#"{"type":"task","job_id":"job-9","phase":"done","text":"added","cost_usd":0.1}"#)
        #expect(h.m.cursor == nil && h.effects.cursors.last == .some(nil))
        let drawn = h.effects.cursors.count
        h.receive(cursorBegin)
        #expect(h.m.cursor == nil && h.effects.cursors.count == drawn, "a late cursor of an ended job draws nothing")
    }

    @Test func cursorOnlyForTheRunningControlJob() {
        let h = Harness()
        h.open()
        h.receive(#"{"type":"task","job_id":"job-9","phase":"started","text":"g","cost_usd":0,"access":"read"}"#)
        h.receive(cursorBegin)
        #expect(h.m.cursor == nil)
        h.receive(backgroundWaiting)
        h.receive(cursorBegin)
        #expect(h.m.cursor == nil, "not before the user allowed the job")
        #expect(h.effects.cursors.isEmpty)
    }

    @Test func cursorHidesWhenTheSocketGoesOrStopIsPressed() {
        let h = Harness()
        h.open()
        h.receive(backgroundStarted)
        h.receive(cursorBegin)
        h.m.socketLost()
        #expect(h.m.cursor == nil)
        h.open(welcome(resumed: true, jobs: #"[{"job_id":"job-9","state":"running","elapsed_s":3,"access":"control","app":"Notes"}]"#))
        h.receive(cursorBegin)
        #expect(h.m.cursor != nil)
        h.m.halt(reason: "stop button")
        #expect(h.m.cursor == nil && h.effects.cursors.last == .some(nil))
        h.receive(cursorBegin)
        #expect(h.m.cursor == nil, "an action posted just before STOP draws nothing")
    }

    @Test func pointerLabelOnlyInBackgroundMode() {
        let h = Harness()
        h.open()
        h.receive(backgroundStarted)
        h.receive(cursorBegin)
        #expect(h.m.cursor?.showsLabel == true)
        h.receive(#"{"type":"cursor","job_id":"job-9","phase":"begin","mode":"drive","x":10,"y":20,"label":"click at 10, 20"}"#)
        #expect(h.m.cursor?.showsLabel == false && h.m.cursor?.window == nil)
    }

    @Test func interruptOnlyWhileJarvisSpeaks() async {
        let h = Harness()
        await h.live()
        #expect(!h.m.canInterrupt)
        h.m.interrupt()
        #expect(!h.effects.sentTypes().contains("interrupt"))
        h.receive(#"{"type":"state","live":"speaking","worker":"idle","halted":false}"#)
        #expect(h.m.canInterrupt)
        h.m.interrupt()
        #expect(h.effects.sent.last == .interrupt)
        #expect(!h.effects.calls.contains("silenceVoice"), "the brain's audio.flush silences the voice, with the played time right")
        h.m.halt(reason: "stop button")
        #expect(!h.m.canInterrupt)
    }
}

/// What the capsule, the console, the meter, the scope and the transcript's margin show.
@MainActor
@Suite struct PresentationTests {
    @Test func capsuleFollowsTheSession() async {
        let h = Harness()
        #expect(h.m.capsule == .paused("Starting…", action: nil))
        h.open()
        #expect(h.m.capsule == .paused("Not listening.", action: .start))
        await h.live()
        #expect(h.m.capsule == .listening && h.m.capsule.mood == .listening)
        h.receive(#"{"type":"state","live":"thinking","worker":"idle","halted":false}"#)
        #expect(h.m.capsule == .standby("Thinking…"))
        h.receive(#"{"type":"transcript","role":"model","text":"Friday has two things","final":false,"turn":2}"#)
        h.receive(#"{"type":"state","live":"speaking","worker":"idle","halted":false}"#)
        #expect(h.m.capsule == .speaking(caption: "Friday has two things") && h.m.capsule.mood == .speaking)
        h.receive(#"{"type":"state","live":"standby","worker":"idle","halted":false}"#)
        #expect(h.m.capsule == .standby("Standby. Say something."))
        h.m.halt(reason: "test")
        #expect(h.m.capsule == .paused("Stopped. Nothing runs.", action: .resume))
    }

    @Test func aRunningJobShowsItsAppAndStepUnlessJarvisSpeaks() async {
        let h = Harness()
        await h.live()
        h.receive(#"{"type":"task","job_id":"job-9","phase":"started","text":"add milk","cost_usd":0,"access":"control","app":"Notes","approval":"click"}"#)
        #expect(h.m.capsule == .working(jobId: "job-9", app: "Notes", step: "add milk", startedAt: 1000, elapsedS: 0, stopping: false))
        h.receive(#"{"type":"task","job_id":"job-9","phase":"note","text":"Type 4 characters","cost_usd":0}"#)
        guard case .working(_, _, let step, _, _, _) = h.m.capsule else { Issue.record("not working"); return }
        #expect(step == "Type 4 characters")
        h.receive(#"{"type":"state","live":"speaking","worker":"running","halted":false}"#)
        #expect(h.m.capsule.mood == .speaking, "speech comes before the job")
    }

    @Test func anOpenCardComesFirstAndCountsDown() async {
        let h = Harness()
        await h.live()
        h.receive(#"{"type":"task","job_id":"job-9","phase":"waiting","text":"add milk","cost_usd":0,"access":"control","app":"Notes"}"#)
        h.receive(#"{"type":"confirm.request","confirm_id":"c-1","job_id":"job-9","action":"worker.control","detail":"g","question":"Allow Jarvis to work in Notes?","tier":"click","expires_ms":60000,"options":["once","session"]}"#)
        guard case .asking(let card) = h.m.capsule else { Issue.record("not asking"); return }
        #expect(card.title == "Work in Notes with my own pointer?" && h.m.capsule.mood == .asking)
        #expect(TimeText.countdown(card, now: h.clock) == "60 s" && TimeText.countdownFraction(card, now: h.clock) == 1)
        #expect(TimeText.countdown(card, now: h.clock + 15.2) == "45 s")
        #expect(TimeText.countdownFraction(card, now: h.clock + 30) == 0.5)
        #expect(TimeText.countdownFraction(card, now: h.clock + 99) == 0)
        h.clock += 1
        h.m.answerConfirm("c-1", yes: false, via: "click")
        #expect(h.m.capsule.mood != .asking, "an answered card leaves the capsule")
    }

    @Test func eachKindHasOneWordWithoutItsText() {
        let card = ConfirmCard(
            id: "c-1", jobId: nil, action: "worker.control", question: "May I?", deadline: 60, openedAt: 0,
            armedAt: 0, dryRun: false, app: "Notes", offersSession: false
        )
        let names = [
            CapsuleState.standby("Thinking…"), .listening, .speaking(caption: "Friday has two things"),
            .working(jobId: "job-9", app: "Notes", step: "add milk", startedAt: 0, elapsedS: 0, stopping: false),
            .asking(card), .paused("Not listening.", action: .start),
        ].map(\.kindName)
        #expect(names == ["standby", "listening", "speaking", "working", "asking", "paused"])
    }

    @Test func pausedStatesOfferTheirOneAction() {
        let h = Harness()
        h.m.brainProcessChanged(.stopped("python missing"))
        #expect(h.m.capsule == .paused("I am not running.", action: .restartBrain))
        let g = Harness()
        g.m.linkChanged(.failed("gone"))
        #expect(g.m.capsule == .paused("I lost the connection to my brain.", action: .reconnect))
    }

    @Test func captionKeepsTheNewestWords() {
        #expect(Caption.live("  Four,\n and  more ") == "Four, and more")
        let long = "Friday has two things: a design review at ten and lunch with Sam at half past twelve."
        let cut = Caption.live(long, maxCharacters: 40)
        #expect(cut == "…and lunch with Sam at half past twelve.")
        #expect(Caption.live(long, maxCharacters: 38) == "…lunch with Sam at half past twelve.", "a cut word is dropped")
        #expect(cut.count <= 40)
        #expect(Caption.live(String(repeating: "x", count: 80), maxCharacters: 10) == "…" + String(repeating: "x", count: 9), "one long word is cut anyway")
    }

    @Test func timesUseMinutesAndHours() {
        #expect(TimeText.elapsed(42) == "0:42")
        #expect(TimeText.elapsed(725) == "12:05")
        #expect(TimeText.elapsed(3723) == "1:02:03")
        #expect(TimeText.elapsed(-3) == "0:00")
    }

    @Test func meterUsesOnlyWhatTheBrainSends() {
        let reading = MeterReading(Usage(usdSession: 0.4, usdHour: 0.8, usdToday: 3.2, capHourUsd: 0, capDayUsd: 5, estimated: false))
        #expect(reading.percentText == "64%")
        #expect(reading.today.text == "$3.20 of $5.00" && reading.hour.text == "$0.80, no cap")
        #expect(reading.hour.fraction == nil && reading.today.fraction == 0.64)
        #expect(Meter.litSegments(reading.today.fraction, count: 48) == 30)
        let none = MeterReading(Usage(usdSession: 0, usdHour: 0, usdToday: 0.01, capHourUsd: 0, capDayUsd: 0, estimated: true))
        #expect(none.percentText == "no cap" && none.today.text == "est. $0.01, no cap")
        #expect(Meter.litSegments(nil) == 0 && Meter.litSegments(0) == 0)
        #expect(Meter.litSegments(0.001, count: 48) == 1, "anything spent lights one segment")
        #expect(Meter.litSegments(1.7, count: 48) == 48)
        #expect(MeterReading(Usage(usdSession: 0, usdHour: 0, usdToday: 6, capHourUsd: 0, capDayUsd: 5, estimated: false)).percentText == "120%")
    }

    @Test func meterShowsTheBoardsRowsFromTheBrainsSplit() throws {
        let json = #"{"type":"usage","usd_session":0.42,"usd_hour":0.42,"usd_today":1.37,"usd_today_by_role":{"voice":0.9,"talk":0.02,"worker":0.4,"vision":0.05},"cap_hour_usd":3,"cap_day_usd":10,"estimated":true}"#
        guard case .usage(let usage) = try MessageCoding.decode(json) else { Issue.record("not a usage message"); return }
        let reading = MeterReading(usage)
        let roles = try #require(reading.roles)
        #expect(roles.map(\.title) == ["Voice", "Jobs", "Apps", "Looking"], "the board's four rows, Apps at $0.00 though the brain left it out")
        #expect(roles.map(\.text) == ["$0.92", "$0.40", "$0.00", "$0.05"], "Voice is voice and talk")
        #expect(abs(roles[0].share - 0.92 / 1.37) < 1e-9 && roles[2].share == 0)
        #expect(roles.map(\.segments).reduce(0, +) == Meter.litSegments(reading.today.fraction), "the runs fill exactly the lit share")
        #expect(roles[2].segments == 0)

        let extra = MeterReading(Usage(usdSession: 0, usdHour: 0, usdToday: 1, capHourUsd: 0, capDayUsd: 0, estimated: false,
                                       usdTodayByRole: ["voice": 0.5, "summary": 0.2, "unknown": 0.2, "radio": 0.1]))
        #expect(extra.roles?.map(\.title) == ["Voice", "Jobs", "Apps", "Looking", "Memory", "Earlier today", "Radio"], "rows not on the board come after, only above zero")
        #expect(extra.roles?.allSatisfy { $0.segments == 0 } == true, "no day cap: nothing lit")
        #expect(MeterReading(Usage(usdSession: 0, usdHour: 0, usdToday: 0, capHourUsd: 0, capDayUsd: 5, estimated: false, usdTodayByRole: [:])).roles?.map(\.text) == ["$0.00", "$0.00", "$0.00", "$0.00"])
        let older = MeterReading(Usage(usdSession: 0, usdHour: 0, usdToday: 3.2, capHourUsd: 0, capDayUsd: 5, estimated: false))
        #expect(older.roles == nil, "no split from the brain: the totals stay, nothing made up")
    }

    @Test func meterBeforeAnyUsageShowsNothingSpent() {
        let capped = MeterReading.beforeUsage(dayCap: 5)
        #expect(capped.percentText == "0%" && capped.todayText == "$0.00 of $5.00")
        #expect(capped.roles?.map(\.title) == ["Voice", "Jobs", "Apps", "Looking"])
        #expect(capped.roles?.map(\.text) == ["$0.00", "$0.00", "$0.00", "$0.00"] && capped.roles?.map(\.segments) == [0, 0, 0, 0])
        #expect(Meter.litSegments(capped.today.fraction) == 0, "the ring is empty")
        let uncapped = MeterReading.beforeUsage(dayCap: 0)
        #expect(uncapped.percentText == "no cap" && uncapped.todayText == "$0.00, no cap")
        let unknown = MeterReading.beforeUsage(dayCap: nil)
        #expect(!unknown.capKnown && unknown.percentText == "$0.00" && unknown.todayText == "Nothing spent yet")
        #expect(unknown.accessibilityLabel == "Nothing spent yet today.")
        #expect(MeterReading(Usage(usdSession: 0, usdHour: 0, usdToday: 1, capHourUsd: 0, capDayUsd: 0, estimated: false)).capKnown, "the brain's usage always has its cap")
        #expect(DayCap.stored(5) == 5 && DayCap.stored(0) == 0)
        #expect(DayCap.stored(nil) == nil && DayCap.stored(-1) == nil && DayCap.stored(.infinity) == nil && DayCap.stored(.nan) == nil)
    }

    @Test func theScopeIsIdleWithoutAControlJob() async {
        let h = Harness()
        await h.live()
        #expect(ScopeReading.card(h.m) == ScopeReading.idle)
        #expect(ScopeReading.idle.phase == .idle && ScopeReading.idle.steps.isEmpty)
        h.receive(#"{"type":"task","job_id":"job-1","phase":"started","text":"read","cost_usd":0,"access":"read"}"#)
        #expect(ScopeReading.card(h.m) == ScopeReading.idle, "a job that uses no app leaves the scope idle")
    }

    @Test func theOrbStartsASessionOnlyWhenNoneRuns() async {
        let h = Harness()
        #expect(!h.m.canStart, "not before the brain is connected")
        #expect(ConsoleHeading.of(h.m, orbStarts: true) == ConsoleHeading(label: "Paused", line: "Starting…"))
        h.open()
        #expect(h.m.canStart && h.m.orbStarts)
        #expect(ConsoleHeading.of(h.m, orbStarts: true) == ConsoleHeading(label: "Paused", line: ConsoleHeading.orbStartsLine))
        #expect(ConsoleHeading.of(h.m) == ConsoleHeading(label: "Paused", line: "Not listening."), "where the orb is no button")
        h.receive(#"{"type":"state","live":"listening","worker":"idle","halted":false}"#)
        await h.m.start()
        #expect(!h.m.canStart && !h.m.orbStarts, "a session runs")
        #expect(ConsoleHeading.of(h.m, orbStarts: true) == ConsoleHeading.of(h.m))
    }

    private func cursor(_ phase: String, x: Double, y: Double, label: String = "click", mode: String = "background", window: Bool = true) -> String {
        let frame = window ? #","window":{"id":1,"app":"Notes","bundle_id":"com.apple.Notes","x":300.0,"y":80.0,"w":900.0,"h":640.0}"# : ""
        return #"{"type":"cursor","job_id":"job-9","phase":"\#(phase)","mode":"\#(mode)","x":\#(x),"y":\#(y),"label":"\#(label)""# + frame + "}"
    }

    private func frame(_ step: Int, job: String = "job-9") -> String {
        #"{"type":"job.frame","job_id":"\#(job)","step":\#(step),"media_type":"image/jpeg","data":"/9j/4AAQ","area":{"x":300.0,"y":80.0,"w":900.0,"h":640.0}}"#
    }

    @Test func scopeKeepsTheStepsAndFramesOfTheCurrentJob() async throws {
        let h = Harness()
        await h.live()
        #expect(ScopeReading.reading(h.m) == nil, "no control job, no scope")
        h.receive(#"{"type":"task","job_id":"job-9","phase":"started","text":"add milk","cost_usd":0,"access":"control","app":"Notes","approval":"click"}"#)
        #expect(ScopeReading.reading(h.m) == ScopeReading(phase: .working, title: "Working in Notes", line: "Getting ready."))
        h.receive(frame(1))
        h.receive(frame(1, job: "job-8"))
        #expect(h.m.scopeFrames.map(\.step) == [1], "a frame of another job is dropped")
        #expect(h.m.scopeFrames[0].data == Data([0xFF, 0xD8, 0xFF, 0xE0, 0x00, 0x10]), "the JPEG bytes, decoded from base64")
        h.receive(cursor("begin", x: 750, y: 400, label: "click at 450, 320"))
        let one = try #require(ScopeReading.reading(h.m))
        #expect(one.line == "Click at 450, 320" && one.steps == [ScopeStep(x: 750, y: 400, label: "click at 450, 320", frame: 1)])
        #expect(one.frame(of: one.steps[0])?.step == 1)
        h.receive(cursor("end", x: 750, y: 400, label: "click at 450, 320"))
        #expect(h.m.scopeSteps[0].outcome == "done")
        h.receive(frame(2))
        h.receive(cursor("begin", x: 800, y: 300, label: "type 4 characters"))
        h.receive(#"{"type":"cursor","job_id":"job-9","phase":"end","mode":"background","x":800.0,"y":300.0,"label":"type 4 characters","outcome":"refused"}"#)
        #expect(ScopeReading.reading(h.m)?.line == "Type 4 characters (refused)")
        #expect(h.m.scopeSteps.map(\.frame) == [1, 2] && h.m.scopeSteps.map(\.kind) == ["click", "type"])
        // The job ends: its steps stay to look back at, and frames that come late are dropped.
        h.receive(#"{"type":"task","job_id":"job-9","phase":"done","text":"done","cost_usd":0}"#)
        h.receive(frame(3))
        let done = try #require(ScopeReading.reading(h.m))
        #expect(done.phase == .done && done.title == "Done in Notes" && done.frames.count == 2)
        // The next job frees them.
        h.receive(#"{"type":"task","job_id":"job-10","phase":"started","text":"next","cost_usd":0,"access":"control","app":"Mail","approval":"click"}"#)
        #expect(h.m.scopeSteps.isEmpty && h.m.scopeFrames.isEmpty, "a new job starts with no steps and no frames")
    }

    @Test func aStepSaysWhatItWasForAndKeepsItsPicture() async throws {
        let h = Harness()
        await h.live()
        h.receive(#"{"type":"transcript","role":"user","text":"Send it to Ana.","final":true,"turn":1}"#)
        h.receive(#"{"type":"task","job_id":"job-9","phase":"started","text":"act","cost_usd":0,"access":"control","approval":"click"}"#)
        h.receive(frame(1))
        h.receive(#"{"type":"cursor","job_id":"job-9","phase":"begin","mode":"drive","x":10,"y":20,"label":"click at 5, 10","about":"“Send” (button); expected: the message goes out"}"#)
        for step in 2...40 { h.receive(frame(step)) }  // Jarvis looks again every two seconds
        #expect(h.m.scopeFrames.map(\.step) == [1, 40], "the step's picture and the newest look")
        let step = try #require(h.m.scopeSteps.first)
        #expect(step.title == "Click “Send” (button)" && step.expected == "the message goes out")
        #expect(step.asked == "Send it to Ana." && step.number == 1 && step.kind == "click")
        #expect(ScopeStep(x: 0, y: 0, label: "press cmd+s", about: "expected: it is saved").title == "Press cmd+s")
    }

    @Test func orbBlockSaysWhatTheBoardSays() async {
        let h = Harness()
        await h.live()
        #expect(ConsoleHeading.of(h.m) == ConsoleHeading(label: "Listening", line: ""), "nothing said yet")
        h.receive(#"{"type":"transcript","role":"user","text":"Add milk to my shopping list.","final":false,"turn":1}"#)
        #expect(ConsoleHeading.of(h.m) == ConsoleHeading(label: "Listening", line: "Add milk to my shopping list."), "your words")
        h.receive(#"{"type":"state","live":"standby","worker":"idle","halted":false}"#)
        #expect(ConsoleHeading.of(h.m) == ConsoleHeading(label: "Standby", line: "Say something and I wake up."))
        h.receive(#"{"type":"transcript","role":"model","text":"Friday has two things.","final":false,"turn":2}"#)
        h.receive(#"{"type":"state","live":"speaking","worker":"idle","halted":false}"#)
        #expect(ConsoleHeading.of(h.m) == ConsoleHeading(label: "Speaking", line: "Friday has two things."))
        h.receive(#"{"type":"state","live":"listening","worker":"running","halted":false}"#)
        h.receive(#"{"type":"task","job_id":"job-9","phase":"started","text":"add milk","cost_usd":0,"access":"control","app":"Notes","approval":"click"}"#)
        h.receive(#"{"type":"task","job_id":"job-9","phase":"note","text":"Typing in Notes with my own pointer.","cost_usd":0}"#)
        #expect(ConsoleHeading.of(h.m) == ConsoleHeading(label: "Working", line: "Typing in Notes with my own pointer."))
    }

    @Test func levelsMapDecibelsAndHistoryKeepsTheLast() {
        #expect(AudioLevel.level(rms: 0) == 0)
        #expect(AudioLevel.level(rms: 0.0005) == 0, "below -60 dBFS is 0")
        #expect(AudioLevel.level(rms: 0.001) < 1e-6, "-60 dBFS is the floor")
        #expect(AudioLevel.level(rms: 1) == 1)
        #expect(abs(AudioLevel.level(rms: 0.01) - 0.4167) < 0.001, "-40 dBFS")
        #expect(AudioLevel.follow(0, toward: 1) == 0.6 && abs(AudioLevel.follow(1, toward: 0) - 0.85) < 1e-9)
        var history = LevelHistory(count: 3)
        history.push(0.5)
        history.push(2)
        #expect(history.levels == [0, 0.5, 1])
    }

    @Test func jobsSitBesideTheLineTheyStartedAfter() {
        let a = TranscriptLine(id: "a", role: .user, text: "hi", final: true, cut: false)
        let b = TranscriptLine(id: "b", role: .model, text: "hello", final: true, cut: false)
        func job(_ id: String) -> JobView {
            JobView(id: id, state: .done, access: "read", dryRun: false, goal: "g", notes: [], startedAt: 0, elapsedS: 1)
        }
        let blocks = TranscriptBlock.blocks([a, b], jobs: [job("j1"), job("j2"), job("j3")], anchors: ["j1": "a", "j2": "gone"])
        #expect(blocks.map { $0.line?.id } == [nil, "a", "b"])
        #expect(blocks[0].jobs.map(\.id) == ["j2", "j3"], "jobs without a kept line come first")
        #expect(blocks[1].jobs.map(\.id) == ["j1"] && blocks[2].jobs.isEmpty)
    }
}

@MainActor
@Suite struct LocalModelsTests {
    static let settings = #"""
    {"type":"settings","revision":4,"values":{"roles":{"voice":{"provider":"openai","model":"gpt-realtime-2.1","voice":"marin"},
     "talk":{"provider":"openai","model":"gpt-6-luna"},"control":{"provider":"anthropic","model":"claude-sonnet-5-5"}},"limits":{"offline":false}},
     "catalog":{"presets":[{"id":"on_this_mac","label":"All on this Mac","note":"n","approval":"each","limits":{"offline":true},
       "roles":{"talk":{"provider":"local","model":"qwen3.5-4b-selfjev"},"control":{"provider":"local","model":"qwen3-vl:4b-instruct"}}}],
      "local":{"models":[{"kind":"llm","id":"qwen3.5-4b-selfjev","label":"Qwen3.5-4B","size_mb":3291,"note":"n","default":true,"state":"missing","selectable":true}]}}}
    """#

    @Test func thePresetTakesApprovalsBackThenAppliesItsRolesAndOfflineMode() throws {
        let h = Harness()
        h.open()
        h.receive(Self.settings)
        h.effects.sent = []
        h.m.usePreset("on_this_mac")
        #expect(h.effects.sentTypes() == ["approval.revoke", "settings.apply"])
        #expect(h.effects.sent.first == .approvalRevoke(ApprovalRevoke(access: nil)))
        guard case .settingsApply(let apply) = h.effects.sent.last else { Issue.record("no settings.apply"); return }
        #expect(apply["base_revision"] == .number(4) && apply["confirmed"] == .bool(false))
        #expect(apply["values"]?["roles"]?["talk"]?["model"]?.stringValue == "qwen3.5-4b-selfjev")
        #expect(apply["values"]?["limits"]?["offline"] == .bool(true))
        // A confirmation is accepted with the same values and its id.
        h.receive(#"{"type":"settings.result","status":"confirm","confirm_id":"c-9","lines":["Offline mode turns on."]}"#)
        #expect(h.m.settingsConfirm?.lines == ["Offline mode turns on."])
        h.m.confirmSettings()
        guard case .settingsApply(let yes) = h.effects.sent.last else { Issue.record("no confirmed apply"); return }
        #expect(yes["confirm_id"] == .string("c-9") && yes["values"] == apply["values"])
    }

    @Test func usingTheModelLeavesControlAndDownloadAsks() throws {
        let h = Harness()
        h.open()
        h.receive(Self.settings)
        h.effects.sent = []
        let model = try #require(h.m.brainStatus?.models.first)
        h.m.useModel(model)
        guard case .settingsApply(let apply) = h.effects.sent.last else { Issue.record("no settings.apply"); return }
        #expect(apply["values"]?["roles"]?["talk"]?["provider"]?.stringValue == "local")
        #expect(apply["values"]?["roles"]?["control"]?["provider"]?.stringValue == "anthropic")
        h.m.downloadModel(model.id)
        #expect(h.effects.sent.last == .modelDownload(ModelRef(id: model.id)))
        h.receive(#"{"type":"model.progress","id":"qwen3.5-4b-selfjev","state":"failed","message":"Offline mode is on."}"#)
        #expect(h.m.downloads[model.id]?.message == "Offline mode is on.")
        h.m.cancelDownload(model.id)
        #expect(h.effects.sent.last == .modelCancel(ModelRef(id: model.id)))
        h.receive(#"{"type":"model.progress","id":"qwen3.5-4b-selfjev","state":"cancelled"}"#)
        #expect(h.m.downloads[model.id]?.state == "cancelled")
    }

    @Test func settingsSayWhatIsInUseAndWhere() throws {
        func status(_ voice: String, _ worker: String) throws -> BrainStatus {
            let json = #"{"values":{"roles":{"voice":{"provider":"\#(voice)","model":"v"},"talk":{"provider":"local","model":"t"},"worker":{"provider":"\#(worker)","model":"w"}},"limits":{"offline":false}},"catalog":{"providers":[{"id":"openai","label":"OpenAI","short":"OpenAI"}],"presets":[{"id":"all","label":"All OpenAI","roles":{"voice":{"provider":"openai","model":"v"},"worker":{"provider":"openai","model":"w"}},"limits":{"offline":false}}]}}"#
            return BrainStatus(try JSONDecoder().decode(JSONValue.self, from: Data(json.utf8)))
        }
        let online = try status("openai", "openai")
        #expect(online.inUseNow.map(\.role) == ["voice", "worker"], "the talk model waits for a voice on this Mac")
        #expect(online.inUseNow.allSatisfy { $0.place == "OpenAI" && !$0.onThisMac } && online.currentPreset?.id == "all")
        let mixed = try status("local", "openai")
        #expect(mixed.inUseNow.map(\.place) == ["This Mac", "This Mac", "OpenAI"] && mixed.currentPreset == nil)
    }

    @Test func theDecisionLineIsNeverSilent() throws {
        func status(_ running: String, _ local: String, role: String = #"{"provider":"local","model":"selfjev-4b-vision"}"#) throws -> BrainStatus {
            let json = #"{"type":"settings","values":{"roles":{"decision":"# + role + #"}},"running":["# + running + #"],"catalog":{"local":{"decision":"# + local + "}}}"
            return BrainStatus(try JSONDecoder().decode(JSONValue.self, from: Data(json.utf8)))
        }
        let unavailable = #"{"role":"decision","state":"unavailable","provider":"local","model":"selfjev-4b-vision","reason":"heuristic fallback: no answer within 8 s"}"#
        #expect(try status(unavailable, #"{"adapter":true}"#).decisionLine?.text == "Decisions run on the heuristic fallback: no answer within 8 s.")
        let problem = try status("", #"{"adapter":false,"problem":"the mlx-vlm package is not installed"}"#).decisionLine
        #expect(problem?.text == "Decisions run on the heuristic fallback: SelfJev cannot load: the mlx-vlm package is not installed" && problem?.ready == false)
        #expect(try status("", #"{"adapter":false}"#).decisionLine?.text == "Decisions run on Qwen3.5-4B without the SelfJev adapter until you download it.")
        #expect(try status("", #"{"adapter":true}"#).decisionLine?.ready == true)
        let cloud = try status("", #"{"adapter":true}"#, role: #"{"provider":"openai","model":"gpt-6-luna"}"#).decisionLine
        #expect(cloud?.text == "Decisions: openai:gpt-6-luna, checked when Jarvis acts in apps.")
    }

    /// OpenAI everywhere, with an OpenAI key only.
    private static let mix = #"""
    {"type":"settings","revision":1,"values":{"roles":{"voice":{"provider":"openai","model":"gpt-realtime-2.1","voice":"marin"},
      "talk":{"provider":"local","model":"small"},"worker":{"provider":"openai","model":"sol"},"control":{"provider":"openai","model":"terra"},
      "decision":{"provider":"openai","model":"luna"}},"limits":{"offline":false}},
     "catalog":{"providers":[{"id":"openrouter","label":"OpenRouter","short":"OpenRouter"}],
      "choices":[{"role":"decision","provider":"openrouter","available":true,"credential_found":false},
        {"role":"control","provider":"xai","available":false,"credential_found":true},{"role":"talk","provider":"xai","available":false,"credential_found":true}],
      "models":[{"role":"voice","provider":"gemini","id":"live","label":"live"},{"role":"decision","provider":"openrouter","id":"jev","label":"jev"},
        {"role":"talk","provider":"openai","id":"luna","label":"luna"},{"role":"worker","provider":"xai","id":"grok","label":"grok"},{"role":"control","provider":"openai","id":"terra","label":"terra"},
        {"role":"control","provider":"xai","id":"grok","label":"grok"}],
      "voices":[{"provider":"gemini","id":"Zephyr"},{"provider":"openai","id":"marin"}],
      "local":{"models":[{"kind":"speech","id":"asr","label":"ASR","state":"missing"},{"kind":"speech","id":"apple-speech","label":"Apple","state":"builtin"},
        {"kind":"voice","id":"tts","label":"TTS","state":"installed"}]}}}
    """#

    @Test func eachPartIsItsOwnChoiceAndAMissingKeyIsAskedFor() throws {
        let h = Harness()
        h.open()
        h.receive(Self.mix)
        let status = try #require(h.m.brainStatus)
        func model(_ part: ModelPart, _ provider: String) throws -> CloudModel {
            try #require(status.cloudModels(part).first { $0.provider == provider }?.models.first)
        }
        /// "provider:model" of every role after the last settings.apply.
        func roles() throws -> [String: String] {
            guard case .settingsApply(let apply) = h.effects.sent.last, case .object(let roles)? = apply["values"]?["roles"] else { return [:] }
            return roles.mapValues { "\($0["provider"]?.stringValue ?? ""):\($0["model"]?.stringValue ?? "")" }
        }
        // Jev with a live OpenAI voice is a fine mix; without its key the app asks for that key.
        let jev = ModelChoice.cloud(.decision, try model(.decision, "openrouter"))
        #expect(h.m.missingKey(for: jev) == "openrouter")
        h.m.choose(jev)
        #expect(try roles() == ["voice": "openai:gpt-realtime-2.1", "talk": "local:small", "worker": "openai:sol", "control": "openai:terra", "decision": "openrouter:jev"])
        // A live voice covers both speech rows, with a voice of its own; nothing else moves.
        let live = ModelChoice.cloud(.voice, try model(.speech, "gemini"))
        #expect(h.m.missingKey(for: live) == nil)
        h.m.choose(live)
        #expect(try roles() == ["voice": "gemini:live", "talk": "local:small", "worker": "openai:sol", "control": "openai:terra", "decision": "openai:luna"])
        guard case .settingsApply(let apply) = h.effects.sent.last else { return }
        #expect(apply["values"]?["roles"]?["voice"]?["voice"] == .string("Zephyr"))
        // The agent takes its helpers along where the provider can do them; the decision model stays.
        h.m.choose(.cloud(.agent, try model(.agent, "xai")))
        #expect(try roles() == ["voice": "openai:gpt-realtime-2.1", "talk": "local:small", "worker": "xai:grok", "control": "openai:terra", "decision": "openai:luna"])
        // One agent model for jobs, apps and small text; memory notes are a choice of their own.
        let kimi = CloudModel(provider: "openai", model: "any", label: "any", hint: nil)
        h.m.choose(.cloud(.agent, kimi))
        #expect(try roles()["worker"] == "openai:any")
        #expect(try roles()["control"] == "openai:any", "a model outside the brain's list counts too")
        h.m.choose(.cloud(.memory, kimi))
        #expect(try roles()["summary"] == "openai:any")
        #expect(try roles()["worker"] == "openai:sol")
        // A voice of this Mac takes speech to text off the live model too, and the agent's provider answers.
        h.m.useModel(try #require(status.models.first { $0.id == "tts" }))
        #expect(try roles() == ["voice": "local:apple-speech", "talk": "openai:luna", "worker": "openai:sol", "control": "openai:terra", "decision": "openai:luna"])
        // In use without its key: said, with whose key it is.
        h.receive(Self.mix.replacingOccurrences(of: #""decision":{"provider":"openai","model":"luna"}"#, with: #""decision":{"provider":"openrouter","model":"jev"}"#))
        #expect(h.m.brainStatus?.now(.decision)?.missingKey == "openrouter")
        #expect(h.m.brainStatus?.keyNotice == "No OpenRouter key. Needed for: decisions.")
    }

    @Test func openRouterListsWhatEachPartCanUse() throws {
        func model(_ id: String, _ input: String, _ output: String, tools: Bool = false, _ prompt: String = "0.000002", _ answer: String = "0.00001") -> String {
            #"{"id":"\#(id)","name":"Name \#(id)","architecture":{"input_modalities":[\#(input)],"output_modalities":["\#(output)"]},"supported_parameters":[\#(tools ? #""tools""# : "")],"pricing":{"prompt":"\#(prompt)","completion":"\#(answer)"}}"#
        }
        let list = try OpenRouterModel.read(Data(("{\"data\":[" + [
            model("a/sees", #""text","image""#, "text", tools: true), model("a/blind", #""text""#, "text", tools: true),
            model("a/jev", #""text","image""#, "decisions", "0.000000021", "0"), model("a/free:free", #""text""#, "text", "0", "0"),
            model("a/sees:batch", #""text","image""#, "text", tools: true), model("~a/latest", #""text","image""#, "text", tools: true),
        ].joined(separator: ",") + "]}").utf8))
        func ids(_ part: ModelPart) -> [String] { list.filter { $0.fits(part) }.map(\.id) }
        #expect(ids(.agent) == ["a/sees"] && ids(.decision) == ["a/jev"] && ids(.memory) == ["a/sees", "a/blind", "a/free:free"])
        #expect(ids(.voice).isEmpty)
        #expect(list.map(\.price) == ["$2 in, $10 out per 1M tokens", "$2 in, $10 out per 1M tokens", "$0.021 per 1M tokens", "free"])
        #expect(list[0].matches("SEES name") && !list[0].matches("sees jev"))
    }

    @Test func usingSelfJevSetsTheDecisionRole() throws {
        let h = Harness()
        h.open()
        h.receive(Self.settings)
        h.effects.sent = []
        let selfJev = LocalModel(kind: "decision", id: "selfjev-4b-vision", label: "SelfJev-4B Vision", sizeMB: 230, note: "", recommended: true,
                                 state: "installed", selectable: true, command: nil)
        h.m.useModel(selfJev)
        guard case .settingsApply(let apply) = h.effects.sent.last else { Issue.record("no settings.apply"); return }
        #expect(apply["values"]?["roles"]?["decision"] == .object(["provider": .string("local"), "model": .string("selfjev-4b-vision")]))
        #expect(apply["values"]?["roles"]?["talk"]?["provider"]?.stringValue == "openai")
    }
}
