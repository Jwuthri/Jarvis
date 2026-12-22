import AppKit
import JarvisCore
import Observation

/// "Look for updates…" in the menu bar: says what is new, and with the user's click updates and restarts Jarvis.
@MainActor
@Observable
final class Updater {
    enum State { case idle, looking, updating }
    private(set) var state = State.idle

    var title: String {
        switch state {
        case .idle: "Look for Updates…"
        case .looking: "Looking for Updates…"
        case .updating: "Updating…"
        }
    }

    func look(offline: Bool) async {
        guard state == .idle else { return }
        defer { state = .idle }
        guard !offline else {
            tell("Offline mode is on", "Turn it off in Settings > Privacy to look for updates.")
            return
        }
        state = .looking
        do {
            let settings = BrainSettings.load(defaults: UserDefaults.standard.dictionaryRepresentation(), infoPlist: Bundle.main.infoDictionary ?? [:])
            let repository = try BrainLaunch.repository(configured: settings.repository, bundle: Bundle.main.bundleURL, isFile: FileManager.default.fileExists(atPath:))
            let built = Bundle.main.object(forInfoDictionaryKey: AppUpdate.commitKey) as? String
            let news = try await Task.detached { try AppUpdate.check(repository: repository, built: built) }.value
            guard !news.isEmpty else {
                tell("Jarvis is up to date", "")
                return
            }
            let more = news.count > 5 ? "\n…and \(news.count - 5) more" : ""
            guard tell(
                "An update is ready",
                news.prefix(5).map { "• \($0)" }.joined(separator: "\n") + more
                    + "\n\nIt takes a few minutes. Jarvis then restarts by itself, which ends a conversation.",
                buttons: ["Update and Restart", "Later"]
            ) else { return }
            state = .updating
            let app = try await Task.detached { try AppUpdate.install(repository: repository, built: built) }.value
            try reopen(app)
        } catch {
            tell(state == .updating ? "The update did not work" : "Could not look for updates", "\(error)")
        }
    }

    /// Quit, and open ``app`` once this process is gone.
    private func reopen(_ app: URL) throws {
        let wait = Process()
        wait.executableURL = URL(filePath: "/bin/sh")
        wait.arguments = ["-c", #"while kill -0 "$1" 2>/dev/null; do sleep 0.2; done; exec open "$2""#, "sh", "\(ProcessInfo.processInfo.processIdentifier)", app.path]
        try wait.run()
        NSApp.terminate(nil)
    }

    /// True when the first button was pressed.
    @discardableResult
    private func tell(_ title: String, _ text: String, buttons: [String] = ["OK"]) -> Bool {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = text
        buttons.forEach { alert.addButton(withTitle: $0) }
        NSApp.activate()
        return alert.runModal() == .alertFirstButtonReturn
    }
}
