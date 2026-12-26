import Foundation

/// "Look for updates": the app is built from its repository, so an update is new commits on GitHub's main,
/// pulled and built here. Every call blocks; run them off the main thread.
public enum AppUpdate {
    /// Info.plist: the commit the app was built from, written by build-app.sh.
    public static let commitKey = "JarvisCommit"

    public struct Failure: Error, Equatable, CustomStringConvertible {
        public let description: String
    }

    /// The titles of the commits on GitHub's main that this app was not built from, newest first; empty when it is up to date.
    public static func check(repository: URL, built: String?) throws -> [String] {
        let branch = try run("git", ["symbolic-ref", "--short", "HEAD"], in: repository)
        guard branch == "main" else { throw Failure(description: "Jarvis's folder is on the branch \(branch). Updates come from main.") }
        // Gives up after 20 s without data.
        _ = try run("git", ["-c", "http.lowSpeedLimit=1", "-c", "http.lowSpeedTime=20", "fetch", "--quiet", "origin", "main"], in: repository)
        return try run("git", ["log", "--format=%s", "\(base(repository, built))..origin/main"], in: repository)
            .split(separator: "\n").map(String.init)
    }

    /// Pull what ``check`` found and build the app. The running app is replaced only when the build worked.
    /// - Returns: the new app.
    public static func install(repository: URL, built: String?, currentApp: URL = Bundle.main.bundleURL) throws -> URL {
        // Never merges or drops local work: git refuses when the folder has changes of its own in the way.
        let from = base(repository, built)
        _ = try run("git", ["merge", "--quiet", "--ff-only", "origin/main"], in: repository)
        if try !run("git", ["diff", "--name-only", from, "HEAD", "--", "requirements.txt"], in: repository).isEmpty {
            _ = try run(".venv/bin/python", ["-m", "pip", "install", "--quiet", "-r", "requirements.txt"], in: repository)
        }
        // Keep an installed copy in Applications across updates, including the subsequent relaunch.
        let installed = currentApp.standardizedFileURL.path == "/Applications/Jarvis.app"
        _ = try run("app/scripts/build-app.sh", [installed ? "--install" : "--local"], in: repository)
        return installed ? currentApp : repository.appending(path: "app/build/Jarvis.app")
    }

    /// The commit to compare with: the one the app was built from, or the folder's when that is unknown.
    private static func base(_ repository: URL, _ built: String?) -> String {
        guard let built, (try? run("git", ["cat-file", "-e", "\(built)^{commit}"], in: repository)) != nil else { return "HEAD" }
        return built
    }

    /// The output of a command, or a ``Failure`` with its last lines.
    @discardableResult
    static func run(_ command: String, _ arguments: [String], in folder: URL) throws -> String {
        let process = Process()
        process.executableURL = URL(filePath: "/usr/bin/env")
        process.arguments = [command] + arguments
        process.currentDirectoryURL = folder
        // Never waits for a password nobody can type.
        process.environment = ProcessInfo.processInfo.environment.merging(["GIT_TERMINAL_PROMPT": "0"]) { $1 }
        process.standardInput = FileHandle.nullDevice
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let output = String(decoding: pipe.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            throw Failure(description: output.isEmpty ? "\(command) failed." : output.split(separator: "\n").suffix(6).joined(separator: "\n"))
        }
        return output
    }
}
