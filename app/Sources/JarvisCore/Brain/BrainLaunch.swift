import Foundation

/// How the app starts the Python brain: where the repository is, the exact command, and how to read the
/// address the brain prints. Pure, so it is tested without starting anything.
public enum BrainLaunch {
    /// The file that marks a Jarvis repository.
    static let marker = "brain/jarvis/__main__.py"
    static let python = ".venv/bin/python"

    public enum Problem: Error, Equatable, CustomStringConvertible {
        case repositoryNotFound(searched: [String])
        case notARepository(String)
        case noPython(String)

        public var description: String {
            switch self {
            case .repositoryNotFound(let searched):
                "The Jarvis repository was not found (looked above \(searched.joined(separator: ", "))). "
                    + "Build the app with app/scripts/build-app.sh inside the repository, or set its folder with: "
                    + "defaults write \(BrainSettings.defaultsDomain) \(BrainSettings.repositoryKey) /path/to/Jarvis"
            case .notARepository(let path):
                "\(path) is not a Jarvis repository (it has no \(marker))."
            case .noPython(let path):
                "No Python environment at \(path). Create it in the repository: python3 -m venv .venv, "
                    + "then .venv/bin/pip install -r requirements.txt"
            }
        }
    }

    /// The repository: the configured folder when one is set, else the first folder above the app
    /// bundle that holds the brain.
    public static func repository(configured: String?, bundle: URL, isFile: (String) -> Bool) throws -> URL {
        if let configured, !configured.isEmpty {
            let url = URL(fileURLWithPath: configured, isDirectory: true).standardizedFileURL
            guard isFile(url.appendingPathComponent(marker).path) else { throw Problem.notARepository(url.path) }
            return url
        }
        var folder = bundle.standardizedFileURL.deletingLastPathComponent()
        while folder.path != "/" {
            if isFile(folder.appendingPathComponent(marker).path) { return folder }
            folder = folder.deletingLastPathComponent()
        }
        throw Problem.repositoryNotFound(searched: [bundle.deletingLastPathComponent().path])
    }

    /// The repository's Python, which must exist.
    public static func pythonExecutable(repository: URL, isFile: (String) -> Bool) throws -> URL {
        let url = repository.appendingPathComponent(python)
        guard isFile(url.path) else { throw Problem.noPython(url.path) }
        return url
    }

    /// The brain's arguments. Port 0 lets the brain pick a free port; it prints the one it bound.
    public static func arguments(_ settings: BrainSettings) -> [String] {
        var arguments = ["-m", "jarvis", "serve", "--backend", settings.backend, "--port", "0"]
        arguments += localVoiceArguments(settings)
        arguments += ["--permission-mode", settings.permissionMode.rawValue]
        arguments += settings.control.arguments(ask: settings.permissionMode == .safe ? settings.ask : nil)
        if settings.control == .background || settings.control == .drive { arguments += ["--control-route", settings.route.rawValue] }
        arguments += settings.echo.arguments
        if !settings.memory { arguments.append("--no-memory") }
        if let cap = settings.dayCap { arguments += ["--cap-day-usd", DayCap.flag(cap)] }
        if settings.offline { arguments.append("--offline") } else if settings.offlineChosen { arguments.append("--no-offline") }
        arguments += settings.extraArguments
        return arguments
    }

    /// The voice on this Mac: its speech model, Apple's until the user picks another. The helper inside the app is
    /// always named, so Apple speech can be picked later; without one the brain reports that none is set.
    /// --voice-from-app: Settings may change these while the brain runs (BrainSettings.remember keeps the change).
    static func localVoiceArguments(_ settings: BrainSettings) -> [String] {
        guard settings.backend != VoiceBackend.fake.rawValue else { return [] }
        let model = settings.backend == VoiceBackend.local.rawValue ? ["--model", settings.localSpeech] : []
        return model + (settings.speechHelper.map { ["--speech-helper", $0] } ?? []) + ["--voice-from-app"]
    }

    /// The Apple speech helper inside the app bundle, or nil when the bundle holds none (a build without it).
    public static func speechHelper(bundle: URL, isExecutable: (String) -> Bool) -> String? {
        let path = bundle.appending(path: "Contents/Helpers/jarvis-speech", directoryHint: .notDirectory).path
        return isExecutable(path) ? path : nil
    }

    /// The brain's environment: the app's own (the provider packages find their credentials there; the
    /// app never reads them), with the repository's brain folder first on PYTHONPATH and unbuffered output.
    public static func environment(inherited: [String: String], repository: URL) -> [String: String] {
        var environment = inherited
        let brain = repository.appendingPathComponent("brain").path
        if let existing = inherited["PYTHONPATH"], !existing.isEmpty {
            environment["PYTHONPATH"] = brain + ":" + existing
        } else {
            environment["PYTHONPATH"] = brain
        }
        environment["PYTHONUNBUFFERED"] = "1"
        return environment
    }

    /// The reason a brain stopped, with what to do for the causes a user can fix.
    public static func explain(_ reason: String) -> String {
        if reason.contains("another Jarvis brain uses the state folder") {
            return reason + " An earlier brain is probably still running (left over after Jarvis crashed or was "
                + "force-quit). Quit it with: pkill -f \"jarvis serve\", then click Restart brain."
        }
        if reason.contains("No module named") {
            return reason + " The Python environment lacks a package: run .venv/bin/pip install -r requirements.txt in the repository."
        }
        return reason
    }

    /// The brain's address from its start-up line "Open http://localhost:PORT/#t=TOKEN", or nil for any
    /// other line.
    public static func address(fromLine line: String) -> BrainAddress? {
        let prefix = "Open http://localhost:"
        guard line.hasPrefix(prefix) else { return nil }
        let rest = line.dropFirst(prefix.count).trimmingCharacters(in: .whitespacesAndNewlines)
        guard let slash = rest.firstIndex(of: "/"), let port = Int(rest[..<slash]), (1...65535).contains(port) else { return nil }
        let tail = rest[slash...]
        guard tail.hasPrefix("/#t=") else { return nil }
        let token = String(tail.dropFirst(4))
        guard !token.isEmpty, token.count <= 256, !token.contains(where: \.isWhitespace) else { return nil }
        return BrainAddress(port: port, token: token)
    }
}

/// Where the brain listens and the token its hello needs. The token is a secret: never log it.
public struct BrainAddress: Sendable, Equatable, CustomStringConvertible {
    public var port: Int
    public var token: String

    public init(port: Int, token: String) {
        self.port = port
        self.token = token
    }

    public var sessionURL: URL { URL(string: "ws://127.0.0.1:\(port)/v1/session")! }
    /// The brain accepts a socket only with Origin equal to "http://" + Host.
    public var origin: String { "http://127.0.0.1:\(port)" }

    public var description: String { "127.0.0.1:\(port)" }
}

/// What the brain is started with. Until the settings screen exists these come from the app's defaults
/// (`defaults write <domain> <key> <value>`); the control and echo choices are set in Settings.
public struct BrainSettings: Sendable, Equatable {
    public static let defaultsDomain = "dev.jarvis.app"
    public static let repositoryKey = "JarvisRepository"
    public static let backendKey = "JarvisBackend"
    public static let extraArgumentsKey = "JarvisBrainArguments"
    public static let controlKey = "JarvisControl"
    public static let echoKey = "JarvisEchoGuard"
    public static let permissionModeKey = "JarvisPermissionMode"
    public static let askKey = "JarvisControlApproval"
    /// How a request in an app is carried out (--control-route).
    public static let routeKey = "JarvisControlRoute"
    public static let memoryKey = "JarvisMemory"
    public static let dayCapKey = "JarvisDayCap"
    /// Set once the user agreed to the letter of the first launch.
    public static let agreedKey = "JarvisAgreed"
    /// Offline mode: the brain connects only to programs on this Mac.
    public static let offlineKey = "JarvisOffline"
    /// The speech model of the voice on this Mac, as the brain last ran it.
    public static let localSpeechKey = "JarvisLocalSpeech"
    /// The switch "Let Jarvis use the mouse and keyboard" of earlier versions (true meant drive).
    public static let legacyDriveControlKey = "JarvisDriveControl"

    public var repository: String?
    public var backend: String
    public var extraArguments: [String]
    public var control: ControlChoice
    public var echo: EchoChoice
    public var permissionMode: PermissionMode = .defaultMode
    /// How often a control job asks in Safe mode.
    public var ask: AskChoice
    /// Quick steps by the voice, a full control job, or the decision model's choice.
    public var route: RouteChoice = .auto
    /// False passes --no-memory; true leaves memory to the brain's settings file (on by default).
    public var memory: Bool
    /// The daily spending cap in USD (0: no cap), or nil to leave it to the brain's settings file.
    public var dayCap: Double?
    /// Offline mode (--offline): every model on this Mac, and the brain refuses other connections.
    public var offline: Bool
    /// The Apple speech helper inside the app, for the voice on this Mac; nil when the app has none.
    public var speechHelper: String?
    /// The speech model of the voice on this Mac.
    public var localSpeech = "qwen3-asr-0.6b"
    /// Whether the user chose offline on or off here; else the brain's settings file decides.
    public var offlineChosen = false

    public init(
        repository: String?, backend: String, extraArguments: [String], control: ControlChoice = .off, echo: EchoChoice = .speakers,
        ask: AskChoice = .session, memory: Bool = true, dayCap: Double? = nil, offline: Bool = false, speechHelper: String? = nil
    ) {
        self.repository = repository
        self.backend = backend
        self.extraArguments = extraArguments
        self.control = control
        self.echo = echo
        self.ask = ask
        self.memory = memory
        self.dayCap = dayCap
        self.offline = offline
        self.speechHelper = speechHelper
    }

    /// Read the settings: the user's defaults first, then the repository folder the build script wrote
    /// into Info.plist, then local speech as the backend (the web page's start script uses it too). A control
    /// or echo value this version does not know reads as the safest choice (control off, speakers).
    public static func load(defaults: [String: Any], infoPlist: [String: Any], speechHelper: String? = nil) -> BrainSettings {
        let repository = (defaults[repositoryKey] as? String) ?? (infoPlist[repositoryKey] as? String)
        let backend = (defaults[backendKey] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "local"
        let extra = defaults[extraArgumentsKey] as? [String] ?? []
        let control = (defaults[controlKey] as? String).flatMap(ControlChoice.init(rawValue:)) ?? .off
        let echo = (defaults[echoKey] as? String).flatMap(EchoChoice.init(rawValue:)) ?? .speakers
        let ask = (defaults[askKey] as? String).flatMap(AskChoice.init(rawValue:)) ?? .session
        let memory = defaults[memoryKey] as? Bool ?? true
        let dayCap = DayCap.stored(defaults[dayCapKey] as? Double)
        var settings = BrainSettings(
            repository: repository, backend: backend, extraArguments: extra, control: control, echo: echo,
            ask: ask, memory: memory, dayCap: dayCap, offline: defaults[offlineKey] as? Bool ?? false, speechHelper: speechHelper
        )
        settings.localSpeech = defaults[localSpeechKey] as? String ?? settings.localSpeech
        settings.offlineChosen = defaults[offlineKey] is Bool
        if let storedMode = defaults[permissionModeKey] {
            settings.permissionMode = (storedMode as? String).flatMap(PermissionMode.init(rawValue:)) ?? .safe
        }
        settings.route = (defaults[routeKey] as? String).flatMap(RouteChoice.init(rawValue:)) ?? .auto
        return settings
    }

    /// Keep the voice and offline mode the brain runs now for the next start: "Use" and the presets change them
    /// in the brain. True when something changed.
    @discardableResult
    public static func remember(_ status: BrainStatus, in defaults: UserDefaults) -> Bool {
        let now = load(defaults: defaults.dictionaryRepresentation(), infoPlist: [:])
        guard now.backend != VoiceBackend.fake.rawValue, let voice = status.roles["voice"],
              let provider = voice.provider, VoiceBackend(rawValue: provider) != nil else { return false }
        let speech = provider == VoiceBackend.local.rawValue ? voice.model ?? now.localSpeech : now.localSpeech
        let offline = status.offline ?? now.offline
        guard provider != now.backend || speech != now.localSpeech || offline != now.offline else { return false }
        defaults.set(provider, forKey: backendKey)
        defaults.set(speech, forKey: localSpeechKey)
        defaults.set(offline, forKey: offlineKey)
        return true
    }

    /// The control choice to write when the defaults still hold only the old switch, else nil. The app
    /// writes it and removes the old key once, at launch.
    public static func migratedControl(defaults: [String: Any]) -> ControlChoice? {
        guard defaults[controlKey] == nil, let drive = defaults[legacyDriveControlKey] as? Bool else { return nil }
        return drive ? .drive : .off
    }
}

/// How Jarvis may use this Mac's apps.
public enum ControlChoice: String, Sendable, CaseIterable, Identifiable {
    /// No mouse-and-keyboard jobs, whatever the brain's settings file says.
    case off
    /// Control jobs see the screen and say what they would do; nothing is clicked or typed.
    case dryRun = "dry-run"
    /// One app at a time with Jarvis’s own cursor. The user keeps their mouse and keyboard.
    case background
    /// The real mouse and keyboard, while the user watches.
    case drive

    public var id: String { rawValue }

    /// The slot's name.
    public var title: String {
        switch self {
        case .off: "Off"
        case .dryRun: "Dry run"
        case .background: "Background"
        case .drive: "My mouse"
        }
    }

    /// The one line under the slots, in Jarvis's voice.
    public var help: String {
        switch self {
        case .off: "I only talk and look. I never touch your apps."
        case .dryRun: "I look at your screen and say what I would do. Nothing is clicked or typed."
        case .background: "I work in one app with my own pointer. Your mouse and keyboard stay yours."
        case .drive: "You watch me work in the app in front. I borrow your pointer for each click and put it back."
        }
    }

    /// The console tray's line for the choice, in the design board's words.
    public var trayHelp: String {
        switch self {
        case .off: "Jarvis talks, looks and reads files. It does not touch your apps."
        case .dryRun: "Jarvis shows where it would click and type. Nothing happens."
        case .background: "Works in one app with its own pointer. Your mouse and keyboard stay yours."
        case .drive: "Works in the app in front where you can watch. It borrows your pointer for each click and puts it back."
        }
    }

    /// Auto has its own flag. Only Safe needs the per-job choice.
    public func arguments(ask: AskChoice?) -> [String] {
        switch self {
        case .off: ["--no-control"]
        case .dryRun: ["--allow-control", "--control-mode", "dry-run"]
        case .background, .drive:
            ["--allow-control", "--control-mode", rawValue] + (ask.map { ["--control-approval", $0.rawValue] } ?? [])
        }
    }
}

/// Applies to the access already enabled for Jarvis.
public enum PermissionMode: String, Sendable, CaseIterable, Identifiable {
    case safe, auto
    public static let defaultMode: PermissionMode = .auto

    public var id: String { rawValue }
    public var title: String { self == .safe ? "Safe" : "Auto" }
    public var help: String {
        switch self {
        case .safe: "Jarvis asks before using apps or changing files and checks again before risky app actions."
        case .auto: "With enabled access, Jarvis can send, delete, edit files and run commands without asking, even if it mishears you. STOP still works."
        }
    }
}

/// How often a control job asks for a click in Safe mode.
public enum AskChoice: String, Sendable, CaseIterable, Identifiable {
    case session
    case each

    public var id: String { rawValue }

    /// The words in the letter: "and I ask ...".
    public var title: String {
        switch self {
        case .session: "once per app, each session"
        case .each: "before every job"
        }
    }
}

/// How Jarvis carries out a request in an app (`--control-route`): its voice acting step by step, or a full
/// control job on the control model for long work.
public enum RouteChoice: String, Sendable, CaseIterable, Identifiable {
    /// The decision model chooses for each request; long ones go to a full control job.
    case auto
    /// The voice always acts itself.
    case fast
    /// Every request goes to a full control job.
    case agent

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .auto: "Automatic"
        case .fast: "Always fast"
        case .agent: "Always full agent"
        }
    }

    public var help: String {
        switch self {
        case .auto: "I act myself for quick things and hand long ones to a full agent."
        case .fast: "I always act myself, step by step. Fastest."
        case .agent: "A full agent does every request. Slower, for long work."
        }
    }
}

/// The voice providers the brain can start with (`--backend`).
public enum VoiceBackend: String, Sendable, CaseIterable, Identifiable {
    case openai, gemini, xai, local, fake

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .openai: "OpenAI"
        case .gemini: "Gemini"
        case .xai: "xAI"
        case .local: "this Mac"
        case .fake: "a test voice"
        }
    }
}

/// The daily spending cap choices of the letter.
public enum DayCap {
    /// The caps offered, in USD; 0 is no cap.
    public static let choices: [Double] = [2, 5, 10, 20, 0]

    /// The cap the user chose, from its defaults value (0 for no cap), or nil when none is stored or the
    /// stored value is not a cap: the cap is then left to the brain's settings file.
    public static func stored(_ value: Double?) -> Double? {
        value.flatMap { $0 >= 0 && $0.isFinite ? $0 : nil }
    }

    /// The value of --cap-day-usd.
    public static func flag(_ usd: Double) -> String {
        usd == usd.rounded() ? String(Int(usd)) : String(format: "%.2f", usd)
    }

    /// The words in the letter: "I stop spending at ...", or nil when there is no cap.
    public static func words(_ usd: Double) -> String? {
        guard usd > 0 else { return nil }
        return usd == usd.rounded() ? "$\(Int(usd)) a day" : String(format: "$%.2f a day", usd)
    }
}

/// Where Jarvis's voice plays, which decides how the brain keeps Jarvis's own echo from interrupting it.
public enum EchoChoice: String, Sendable, CaseIterable, Identifiable {
    /// The brain compares the microphone with the voice it sent and ignores sound that is only echo.
    case speakers = "auto"
    /// The brain does not listen while Jarvis talks.
    case speakersNoTalkingOver = "half-duplex"
    /// No echo to handle.
    case headset = "off"

    public var id: String { rawValue }

    /// The segment's name.
    public var title: String {
        switch self {
        case .speakers: "Speakers"
        case .speakersNoTalkingOver: "No talk-over"
        case .headset: "Headset"
        }
    }

    /// The line under the segments, in Jarvis's voice.
    public var help: String {
        switch self {
        case .speakers: "You can talk over me; I ignore my own echo."
        case .speakersNoTalkingOver: "I do not listen while I talk. Press space to cut me off."
        case .headset: "Every sound from the microphone reaches me."
        }
    }

    public var arguments: [String] { ["--echo-guard", rawValue] }
}

/// When a brain that died is started again. A brain that never printed its address failed at start-up
/// (a missing package, a busy state folder): starting it again would fail the same way, so the user is
/// shown why instead. A brain that ran is restarted at most `maxRestarts` times per `window` seconds.
public struct RestartPolicy: Sendable {
    public let maxRestarts: Int
    public let window: Double
    private var restarts: [Double] = []

    public init(maxRestarts: Int = 3, window: Double = 60) {
        self.maxRestarts = maxRestarts
        self.window = window
    }

    /// The delay before a restart, or nil to give up and show the reason.
    public mutating func restartDelay(now: Double, wasReady: Bool) -> Double? {
        guard wasReady else { return nil }
        restarts.removeAll { now - $0 > window }
        guard restarts.count < maxRestarts else { return nil }
        restarts.append(now)
        return Double(1 << (restarts.count - 1))
    }

    /// A manual restart by the user starts a fresh count.
    public mutating func reset() { restarts.removeAll() }
}

/// The newest lines of the brain's log, to show why it stopped.
extension BrainLaunch {
    /// Where the app writes the brain's log: `~/Library/Logs/Jarvis/brain.log`.
    public static func logFile(home: URL) -> URL {
        home.appending(path: "Library/Logs/Jarvis/brain.log", directoryHint: .notDirectory)
    }

    /// The previous run's log, kept next to `file`.
    public static func previousLogFile(_ file: URL) -> URL {
        file.deletingPathExtension().appendingPathExtension("previous.log")
    }

    /// Start a new log at `file`: the folder is made if needed, the last log becomes the previous one,
    /// and the new file is readable by the user only.
    public static func startLog(at file: URL, fileManager: FileManager = .default) throws -> FileHandle {
        let folder = file.deletingLastPathComponent()
        try fileManager.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let previous = previousLogFile(file)
        if fileManager.fileExists(atPath: file.path) {
            if fileManager.fileExists(atPath: previous.path) { try fileManager.removeItem(at: previous) }
            try fileManager.moveItem(at: file, to: previous)
        }
        guard fileManager.createFile(atPath: file.path, contents: nil, attributes: [.posixPermissions: 0o600]) else {
            throw CocoaError(.fileWriteUnknown, userInfo: [NSFilePathErrorKey: file.path])
        }
        return try FileHandle(forWritingTo: file)
    }
}

public struct LogTail: Sendable {
    public let capacity: Int
    public private(set) var lines: [String] = []
    private var partial = ""

    public init(capacity: Int = 20) { self.capacity = capacity }

    /// Add raw output; complete lines are kept, a trailing partial line waits for its end.
    public mutating func append(_ text: String) {
        partial += text
        while let newline = partial.firstIndex(of: "\n") {
            let line = String(partial[..<newline])
            partial = String(partial[partial.index(after: newline)...])
            if !line.isEmpty { lines.append(line) }
        }
        if lines.count > capacity { lines.removeFirst(lines.count - capacity) }
    }

    /// The last line that reads like an error, else the last line.
    public var reason: String? {
        lines.last { $0.contains("ERROR") || $0.contains("Error") || $0.contains("error:") } ?? lines.last
    }
}
