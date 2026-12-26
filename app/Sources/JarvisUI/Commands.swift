import AVFoundation
import JarvisCore
import Observation

/// What the views ask of the app beyond the session model: the brain process, the windows.
@MainActor
public protocol AppCommands: AnyObject {
    func newChat(temporary: Bool)
    func changePermissionMode(_ mode: PermissionMode)
    func restartBrain()
    func reconnect()
    func showSettings()
    /// Settings, asking for the key of ``provider``.
    func showKey(_ provider: String)
    /// The main window, the one that opens at launch.
    func showMainWindow()
    func showDiagnostics()
    func toggleConsole()
    func openConsole()
    func closeConsole()
    /// The camera session, for the preview.
    var cameraSession: AVCaptureSession? { get }
}

/// The microphone and playback levels, sampled from the audio path about 20 times a second while a
/// session runs.
@MainActor
@Observable
public final class LiveLevels {
    /// 0...1, smoothed.
    public private(set) var mic = 0.0
    public private(set) var voice = 0.0
    public private(set) var micHistory = LevelHistory()

    public init() {}

    /// One sample of both levels, as RMS of the last audio.
    public func update(micRMS: Float, voiceRMS: Float) {
        mic = AudioLevel.follow(mic, toward: AudioLevel.level(rms: micRMS))
        voice = AudioLevel.follow(voice, toward: AudioLevel.level(rms: voiceRMS))
        micHistory.push(mic)
    }

    public func reset() {
        mic = 0
        voice = 0
        micHistory = LevelHistory()
    }

    /// The level the orb follows: the microphone while listening, the voice while speaking.
    public func level(for mood: OrbMood) -> Double {
        switch mood {
        case .listening: mic
        case .speaking: voice
        default: 0
        }
    }
}

/// Drafts, search and dialog state shared across views.
@MainActor
@Observable
public final class UIState {
    let finder = TranscriptFinder()
    var picture: Data?
    var loadingPicture: UUID?
    var preview: ChatPreview?
    public var typed = ""
    /// The saved choice, independent of any edits still open in Settings.
    public var permissionMode: PermissionMode = .defaultMode
    var historyOpen = false
    static let capsuleClosedKey = "JarvisCapsuleClosed"
    /// The user closed the bar under the menu bar; it stays closed, also after a restart, until the menu brings it back.
    public var capsuleClosed = UserDefaults.standard.bool(forKey: capsuleClosedKey) {
        didSet { UserDefaults.standard.set(capsuleClosed, forKey: Self.capsuleClosedKey) }
    }

    /// A closed bar still comes up for a question, which a job waits on.
    public func showsCapsule(_ state: CapsuleState) -> Bool { !capsuleClosed || state.needsAnswer }

    public func clearChat() {
        FrameImages.cache.removeAllObjects()
        finder.close()
        finder.view = nil
        historyOpen = false
        loadingPicture = nil
        picture = nil
        preview = nil
        typed = ""
        answers = [:]
        memoryToDelete = nil
        askUndo = false
        askCap = false
    }
    public var answers: [String: String] = [:]
    public var askCap = false
    public var askUndo = false
    public var memoryToDelete: MemoryItem?
    /// The keys sheet of the agreement.
    public var showKeys = false
    /// The provider whose key Settings asks for, and the choice that waits for it.
    public var keyEntry: KeyEntry?

    public init() {}
}

/// A provider's key to ask for; ``choice`` is applied once it is saved.
public struct KeyEntry: Identifiable, Sendable, Equatable {
    public let provider: String
    public let choice: ModelChoice?

    public var id: String { provider }

    public init(provider: String, choice: ModelChoice? = nil) {
        self.provider = provider
        self.choice = choice
    }
}

extension CapsuleState {
    /// Something waits for the user's answer.
    var needsAnswer: Bool {
        switch self {
        case .asking, .paused(_, action: .answer): true
        default: false
        }
    }

    /// The kind of capsule, the key its morph animates on; each question has its own, so a new one morphs in.
    var kind: String {
        if case .asking(let card) = self { return "\(kindName):\(card.id)" }
        return kindName
    }
}

/// Carries out a paused capsule's button.
@MainActor
func perform(_ action: CapsuleAction, model: SessionModel, commands: AppCommands, ui: UIState) {
    switch action {
    case .start: Task { await model.start() }
    case .resume: model.resume()
    case .resumeAtCap:
        // Resuming at a cap spends one more allowance, so it is asked in the main window.
        ui.askCap = true
        commands.showMainWindow()
    case .restartBrain: commands.restartBrain()
    case .reconnect: commands.reconnect()
    // The console takes typing without bringing Jarvis to the front.
    case .answer: commands.openConsole()
    }
}
