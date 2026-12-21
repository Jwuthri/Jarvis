import AVFoundation
import JarvisCore
import Observation

/// What the views ask of the app beyond the session model: the brain process, the windows.
@MainActor
public protocol AppCommands: AnyObject {
    func restartBrain()
    func reconnect()
    func showTranscript()
    func showSettings()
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

/// What the views keep between redraws: typed text and which dialog is open. An observable object
/// rather than SwiftUI @State, because @State needs a compiler plugin that only ships with Xcode, and the
/// app builds with the Command Line Tools alone.
@MainActor
@Observable
public final class UIState {
    public var typed = ""
    public var answers: [String: String] = [:]
    public var askCap = false
    public var askUndo = false
    public var memoryToDelete: MemoryItem?
    /// The keys sheet of the agreement.
    public var showKeys = false
    /// The board's height as last laid out, which the main window takes; 0 before its first layout.
    public var boardHeight: CGFloat = 0

    public init() {}
}

extension CapsuleState {
    /// The kind of capsule, the key its morph animates on.
    var kind: String {
        switch self {
        case .standby: "standby"
        case .listening: "listening"
        case .speaking: "speaking"
        case .working: "working"
        case .asking(let card): "asking:\(card.id)"
        case .paused: "paused"
        }
    }
}

/// Carries out a paused capsule's button.
@MainActor
func perform(_ action: CapsuleAction, model: SessionModel, commands: AppCommands, ui: UIState) {
    switch action {
    case .start: Task { await model.start() }
    case .resume: model.resume()
    case .resumeAtCap:
        // Resuming at a cap spends one more allowance, so it is asked in the transcript window.
        ui.askCap = true
        commands.showTranscript()
    case .restartBrain: commands.restartBrain()
    case .reconnect: commands.reconnect()
    // The console takes typing without bringing Jarvis to the front.
    case .answer: commands.openConsole()
    }
}
