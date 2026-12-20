import Foundation
import JarvisCore
import os

/// The Python brain as a child process: started with an argument list (no shell), its address read from
/// its first output line, restarted when it dies after having run, and stopped on quit. It only ever
/// signals the one process it started.
@MainActor
final class BrainProcess {
    enum Event {
        case starting
        /// The brain printed its address; connect to it.
        case ready(BrainAddress)
        /// The brain died and will be started again.
        case restarting(inSeconds: Double, reason: String)
        /// The brain is not running and will not be started again by itself.
        case stopped(reason: String)
    }

    /// One started child and its pipes. Its fields are read and written on the main thread only; other
    /// threads only carry the reference there.
    private final class Run: @unchecked Sendable {
        let process: Process
        let stdout = Pipe()
        let stderr = Pipe()
        /// Held open for the life of the run; its end tells a brain that watches stdin that the app is gone.
        let stdin = Pipe()
        var ready = false
        var stdoutBuffer = ""
        var tail = LogTail()

        init(process: Process) { self.process = process }
    }

    /// How long the brain gets after SIGTERM before SIGKILL. It may write a session summary on its way out.
    static let stopGraceSeconds = 8.0

    private let log = Logger(subsystem: BrainSettings.defaultsDomain, category: "brain")
    private let onEvent: @MainActor (Event) -> Void
    private var run: Run?
    private var stopping = false
    private var restarts = RestartPolicy()
    private var restartWork: DispatchWorkItem?

    init(onEvent: @escaping @MainActor (Event) -> Void) {
        self.onEvent = onEvent
    }

    /// Start the brain unless it runs. A manual start resets the restart count.
    func start(manual: Bool = false) {
        guard run == nil else { return }
        if manual { restarts.reset() }
        restartWork?.cancel()
        restartWork = nil
        stopping = false
        onEvent(.starting)

        let settings = BrainSettings.load(
            defaults: UserDefaults.standard.dictionaryRepresentation(),
            infoPlist: Bundle.main.infoDictionary ?? [:]
        )
        let fileManager = FileManager.default
        let repository: URL
        let python: URL
        do {
            repository = try BrainLaunch.repository(configured: settings.repository, bundle: Bundle.main.bundleURL, isFile: fileManager.fileExists(atPath:))
            python = try BrainLaunch.pythonExecutable(repository: repository, isFile: fileManager.isExecutableFile(atPath:))
        } catch {
            onEvent(.stopped(reason: "\(error)"))
            return
        }

        let child = Process()
        child.executableURL = python
        child.arguments = BrainLaunch.arguments(settings)
        child.currentDirectoryURL = repository
        child.environment = BrainLaunch.environment(inherited: ProcessInfo.processInfo.environment, repository: repository)
        let current = Run(process: child)
        child.standardOutput = current.stdout
        child.standardError = current.stderr
        child.standardInput = current.stdin
        current.stdout.fileHandleForReading.readabilityHandler = Self.reader { [weak self, weak current] text in
            guard let self, let current, current === self.run else { return }
            self.onStdout(text, run: current)
        }
        current.stderr.fileHandleForReading.readabilityHandler = Self.reader { [weak current] text in
            current?.tail.append(text)
        }
        child.terminationHandler = { [weak self, weak current] finished in
            let status = finished.terminationStatus
            let signalled = finished.terminationReason == .uncaughtSignal
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self, let current, current === self.run else { return }
                    self.onExit(current, status: status, signalled: signalled)
                }
            }
        }
        do {
            try child.run()
        } catch {
            current.stdout.fileHandleForReading.readabilityHandler = nil
            current.stderr.fileHandleForReading.readabilityHandler = nil
            onEvent(.stopped(reason: "Python could not be started: \(error.localizedDescription)"))
            return
        }
        run = current
        log.info("brain started, backend \(settings.backend, privacy: .public)")
    }

    /// Stop the brain: SIGTERM, then SIGKILL after the grace period. Returns once it has exited.
    func stop() async {
        restartWork?.cancel()
        restartWork = nil
        guard let child = run?.process, child.isRunning else { return }
        stopping = true
        child.terminate()
        let deadline = Date().addingTimeInterval(Self.stopGraceSeconds)
        while child.isRunning && Date() < deadline {
            try? await Task.sleep(for: .milliseconds(50))
        }
        if child.isRunning {
            log.error("the brain did not stop within \(Self.stopGraceSeconds) s; killing it")
            kill(child.processIdentifier, SIGKILL)
            while child.isRunning { try? await Task.sleep(for: .milliseconds(20)) }
        }
        run = nil
    }

    /// Stop the brain and wait on this thread, for the last moments of the app.
    func stopNow() {
        restartWork?.cancel()
        guard let child = run?.process, child.isRunning else { return }
        stopping = true
        child.terminate()
        let deadline = Date().addingTimeInterval(Self.stopGraceSeconds)
        while child.isRunning && Date() < deadline { usleep(20_000) }
        if child.isRunning { kill(child.processIdentifier, SIGKILL) }
    }

    // MARK: - Output and exit

    /// A pipe reader that hands text to the main thread in order, and stops at end of file (an empty read
    /// would otherwise call it again and again).
    private nonisolated static func reader(_ deliver: @escaping @MainActor (String) -> Void) -> @Sendable (FileHandle) -> Void {
        { handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            let text = String(decoding: data, as: UTF8.self)
            DispatchQueue.main.async { MainActor.assumeIsolated { deliver(text) } }
        }
    }

    private func onStdout(_ text: String, run current: Run) {
        current.stdoutBuffer += text
        while let newline = current.stdoutBuffer.firstIndex(of: "\n") {
            let line = String(current.stdoutBuffer[..<newline])
            current.stdoutBuffer = String(current.stdoutBuffer[current.stdoutBuffer.index(after: newline)...])
            // No stdout line is logged: the address line carries the token.
            if !current.ready, let address = BrainLaunch.address(fromLine: line) {
                current.ready = true
                log.info("brain ready on \(address.description, privacy: .public)")
                onEvent(.ready(address))
            }
        }
    }

    private func onExit(_ current: Run, status: Int32, signalled: Bool) {
        // The last log lines say why it stopped; they may still be in the pipe. Read them off the main
        // thread (a process the brain started could still hold the pipe), then decide.
        current.stderr.fileHandleForReading.readabilityHandler = nil
        current.stdout.fileHandleForReading.readabilityHandler = nil
        let handle = current.stderr.fileHandleForReading
        DispatchQueue.global(qos: .utility).async {
            let rest = (try? handle.readToEnd()) ?? nil
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    if let rest, !rest.isEmpty { current.tail.append(String(decoding: rest, as: UTF8.self) + "\n") }
                    self.finishExit(current, status: status, signalled: signalled)
                }
            }
        }
    }

    private func finishExit(_ current: Run, status: Int32, signalled: Bool) {
        guard current === run else { return }
        run = nil
        if stopping { return }
        let how = signalled ? "was killed by signal \(status)" : "exited with code \(status)"
        let detail = current.tail.reason.map { "\(how): \($0)" } ?? how
        log.error("brain \(how, privacy: .public)")
        guard let delay = restarts.restartDelay(now: Date().timeIntervalSince1970, wasReady: current.ready) else {
            onEvent(.stopped(reason: detail))
            return
        }
        onEvent(.restarting(inSeconds: delay, reason: detail))
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated { self?.start() }
        }
        restartWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }
}
