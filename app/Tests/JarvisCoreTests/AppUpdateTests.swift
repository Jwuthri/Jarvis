import Foundation
@testable import JarvisCore
import Testing

@Suite struct AppUpdateTests {
    @Test func findsInstallsAndNeverDropsLocalWork() throws {
        let root = FileManager.default.temporaryDirectory.appending(path: "jarvis-update-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: root) }
        let github = root.appending(path: "github"), mac = root.appending(path: "mac")
        try FileManager.default.createDirectory(at: github.appending(path: "app/scripts"), withIntermediateDirectories: true)
        func git(_ arguments: String..., in folder: URL) throws -> String {
            try AppUpdate.run("git", ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"] + arguments, in: folder)
        }
        func commit(_ title: String, _ script: String) throws {
            let file = github.appending(path: "app/scripts/build-app.sh")
            try "#!/bin/sh\n\(script)\n".write(to: file, atomically: true, encoding: .utf8)
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: file.path)
            _ = try git("add", ".", in: github)
            _ = try git("commit", "-qm", title, in: github)
        }
        _ = try git("init", "-q", "-b", "main", in: github)
        try commit("one", "true")
        _ = try git("clone", "-q", github.path, mac.path, in: root)
        let built = try git("rev-parse", "HEAD", in: mac)
        #expect(try AppUpdate.check(repository: mac, built: built) == [])

        try commit("two", #"printf '%s' "$1" > built"#)
        #expect(try AppUpdate.check(repository: mac, built: built) == ["two"])
        #expect(try AppUpdate.check(repository: mac, built: nil) == ["two"], "an app that does not know its commit goes by the folder")
        let local = mac.appending(path: "app/build/Jarvis.app")
        let installed = URL(fileURLWithPath: "/Applications/Jarvis.app", isDirectory: true)
        let marker = mac.appending(path: "built")
        #expect(try AppUpdate.install(repository: mac, built: built, currentApp: local) == local)
        #expect(try String(contentsOf: marker, encoding: .utf8) == "--local")
        #expect(try AppUpdate.install(repository: mac, built: built, currentApp: installed) == installed)
        #expect(try String(contentsOf: marker, encoding: .utf8) == "--install")
        #expect(try AppUpdate.check(repository: mac, built: built) == ["two"], "pulled but not in this app yet")
        #expect(try AppUpdate.check(repository: mac, built: try git("rev-parse", "HEAD", in: mac)) == [])

        // A local edit in the way stops the update and stays; a failed build says why.
        try commit("three", "echo no compiler; exit 1")
        _ = try AppUpdate.check(repository: mac, built: built)
        let script = mac.appending(path: "app/scripts/build-app.sh")
        try "mine".write(to: script, atomically: true, encoding: .utf8)
        #expect(throws: AppUpdate.Failure.self) { try AppUpdate.install(repository: mac, built: built) }
        #expect(try String(contentsOf: script, encoding: .utf8) == "mine")
        _ = try git("checkout", "--", ".", in: mac)
        #expect(throws: AppUpdate.Failure(description: "no compiler")) { try AppUpdate.install(repository: mac, built: built) }

        _ = try git("checkout", "-qb", "other", in: mac)
        #expect(throws: AppUpdate.Failure.self) { try AppUpdate.check(repository: mac, built: built) }
    }
}
