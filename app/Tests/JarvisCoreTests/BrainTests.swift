import Foundation
import Testing
@testable import JarvisCore

@Suite struct BrainLaunchTests {
    private let repo = URL(fileURLWithPath: "/work/Jarvis")

    private func files(_ paths: String...) -> (String) -> Bool { { Set(paths).contains($0) } }

    @Test func findsTheRepositoryAboveTheBundle() throws {
        let bundle = URL(fileURLWithPath: "/work/Jarvis/app/build/Jarvis.app")
        let found = try BrainLaunch.repository(configured: nil, bundle: bundle, isFile: files("/work/Jarvis/brain/jarvis/__main__.py"))
        #expect(found.path == "/work/Jarvis")
    }

    @Test func configuredFolderWins() throws {
        let bundle = URL(fileURLWithPath: "/Applications/Jarvis.app")
        let found = try BrainLaunch.repository(configured: "/work/Jarvis/", bundle: bundle, isFile: files("/work/Jarvis/brain/jarvis/__main__.py"))
        #expect(found.path == "/work/Jarvis")
        #expect(throws: BrainLaunch.Problem.notARepository("/elsewhere")) {
            try BrainLaunch.repository(configured: "/elsewhere", bundle: bundle, isFile: files())
        }
    }

    @Test func noRepositoryIsExplained() {
        #expect(throws: BrainLaunch.Problem.self) {
            try BrainLaunch.repository(configured: nil, bundle: URL(fileURLWithPath: "/Applications/Jarvis.app"), isFile: files())
        }
    }

    @Test func pythonMustExist() throws {
        #expect(try BrainLaunch.pythonExecutable(repository: repo, isFile: files("/work/Jarvis/.venv/bin/python")).path == "/work/Jarvis/.venv/bin/python")
        #expect(throws: BrainLaunch.Problem.noPython("/work/Jarvis/.venv/bin/python")) {
            try BrainLaunch.pythonExecutable(repository: repo, isFile: files())
        }
    }

    @Test func argumentsAndEnvironment() {
        let settings = BrainSettings(repository: nil, backend: "fake", extraArguments: ["--write-root", "/work/x"])
        // Control off and the echo guard for speakers by default; the user's extra options come last.
        #expect(BrainLaunch.arguments(settings) == [
            "-m", "jarvis", "serve", "--backend", "fake", "--port", "0", "--permission-mode", "auto", "--no-control", "--echo-guard", "auto", "--write-root", "/work/x",
        ])
        let env = BrainLaunch.environment(inherited: ["PATH": "/usr/bin", "PYTHONPATH": "/extra"], repository: repo)
        #expect(env["PYTHONPATH"] == "/work/Jarvis/brain:/extra")
        #expect(env["PYTHONUNBUFFERED"] == "1")
        #expect(env["PATH"] == "/usr/bin")
        #expect(BrainLaunch.environment(inherited: [:], repository: repo)["PYTHONPATH"] == "/work/Jarvis/brain")
    }

    @Test func controlChoiceArguments() {
        func arguments(_ control: String) -> [String] {
            let settings = BrainSettings.load(defaults: ["JarvisBackend": "fake", "JarvisControl": control], infoPlist: [:])
            let args = BrainLaunch.arguments(settings).dropFirst(7)
            #expect(Array(args.prefix(2)) == ["--permission-mode", "auto"])
            return Array(args.dropFirst(2).dropLast(2))
        }
        #expect(arguments("off") == ["--no-control"])
        #expect(arguments("dry-run") == ["--allow-control", "--control-mode", "dry-run"])
        #expect(arguments("background") == ["--allow-control", "--control-mode", "background", "--control-route", "auto"])
        #expect(arguments("drive").prefix(3) == ["--allow-control", "--control-mode", "drive"])
        #expect(arguments("everything") == ["--no-control"], "a value this version does not know turns control off")
    }

    @Test func letterChoicesBecomeStartFlags() {
        func arguments(_ defaults: [String: Any]) -> [String] {
            BrainLaunch.arguments(BrainSettings.load(defaults: defaults, infoPlist: [:])).dropFirst(7).filter { $0 != "--voice-from-app" }
        }
        #expect(arguments([:]) == ["--permission-mode", "auto", "--no-control", "--echo-guard", "auto"], "memory and the cap stay with the brain's settings")
        #expect(arguments(["JarvisControl": "background", "JarvisPermissionMode": "safe", "JarvisControlApproval": "each"]).prefix(7) == ["--permission-mode", "safe", "--allow-control", "--control-mode", "background", "--control-approval", "each"])
        #expect(arguments(["JarvisControl": "drive", "JarvisPermissionMode": "safe", "JarvisControlApproval": "session"]).prefix(7) == ["--permission-mode", "safe", "--allow-control", "--control-mode", "drive", "--control-approval", "session"], "the real mouse can ask once per session")
        #expect(arguments(["JarvisMemory": false]).suffix(1) == ["--no-memory"])
        #expect(arguments(["JarvisDayCap": 5.0]).suffix(2) == ["--cap-day-usd", "5"])
        #expect(arguments(["JarvisDayCap": 0.0]).suffix(2) == ["--cap-day-usd", "0"], "0 is no cap")
        #expect(arguments(["JarvisDayCap": -1.0]) == ["--permission-mode", "auto", "--no-control", "--echo-guard", "auto"], "a bad cap is left to the brain")
        #expect(DayCap.words(5) == "$5 a day" && DayCap.words(2.5) == "$2.50 a day" && DayCap.words(0) == nil)
        #expect(VoiceBackend.allCases.map(\.rawValue) == ["openai", "gemini", "xai", "local", "fake"])
    }

    @Test func permissionModeIsIndependentOfRoutingAndAccess() {
        let safe = BrainSettings.load(defaults: ["JarvisControl": "drive", "JarvisPermissionMode": "unknown"], infoPlist: [:])
        #expect(safe.permissionMode == .safe)
        #expect(BrainLaunch.arguments(safe).joined(separator: " ").contains("--permission-mode safe"))
        #expect(BrainSettings.load(defaults: [:], infoPlist: [:]).permissionMode == .auto)
        for choice in ControlChoice.allCases {
            let settings = BrainSettings.load(defaults: [
                "JarvisControl": choice.rawValue, "JarvisPermissionMode": "auto", "JarvisControlRoute": "fast"
            ], infoPlist: [:])
            let args = BrainLaunch.arguments(settings)
            #expect(settings.permissionMode == .auto)
            #expect(args.joined(separator: " ").contains("--permission-mode auto"))
            #expect(!args.contains("--control-approval"))
            #expect(args.contains("--no-control") == (choice == .off))
            #expect(args.contains("fast") == (choice == .drive || choice == .background))
        }
    }

    @Test func routeChoiceBecomesAStartFlagWhereJarvisActs() {
        func arguments(_ defaults: [String: Any]) -> [String] {
            Array(BrainLaunch.arguments(BrainSettings.load(defaults: defaults, infoPlist: [:])).dropFirst(7).dropLast(2))
        }
        #expect(arguments(["JarvisControl": "drive", "JarvisControlRoute": "agent"]).suffix(2) == ["--control-route", "agent"])
        #expect(arguments(["JarvisControl": "background", "JarvisControlRoute": "nonsense"]).suffix(2) == ["--control-route", "auto"])
        #expect(!arguments(["JarvisControl": "dry-run", "JarvisControlRoute": "fast"]).contains("--control-route"))
        #expect(RouteChoice.allCases.map(\.title) == ["Automatic", "Always fast", "Always full agent"])
    }

    @Test func echoChoiceArguments() {
        func arguments(_ echo: String?) -> [String] {
            let defaults: [String: Any] = echo.map { ["JarvisEchoGuard": $0] } ?? [:]
            return Array(BrainLaunch.arguments(BrainSettings.load(defaults: defaults, infoPlist: [:])).suffix(2))
        }
        #expect(arguments(nil) == ["--echo-guard", "auto"])
        #expect(arguments("auto") == ["--echo-guard", "auto"])
        #expect(arguments("half-duplex") == ["--echo-guard", "half-duplex"])
        #expect(arguments("off") == ["--echo-guard", "off"])
        #expect(arguments("loud") == ["--echo-guard", "auto"])
        #expect(EchoChoice.allCases.map(\.title) == ["Speakers", "No talk-over", "Headset"])
        #expect(ControlChoice.allCases.map(\.title) == ["Off", "Dry run", "Background", "My mouse"])
    }

    @Test func oldMouseSwitchMigratesOnce() {
        #expect(BrainSettings.migratedControl(defaults: ["JarvisDriveControl": true]) == .drive)
        #expect(BrainSettings.migratedControl(defaults: ["JarvisDriveControl": false]) == .off)
        #expect(BrainSettings.migratedControl(defaults: ["JarvisDriveControl": true, "JarvisControl": "background"]) == nil)
        #expect(BrainSettings.migratedControl(defaults: [:]) == nil)
    }

    @Test func gainControlIsOffUnlessTurnedOn() {
        #expect(!VoiceSettings.agcEnabled(defaults: [:]))
        #expect(VoiceSettings.agcEnabled(defaults: ["JarvisVoiceAGC": true]))
        #expect(!VoiceSettings.agcEnabled(defaults: ["JarvisVoiceAGC": false]))
    }

    @Test func brainLogKeepsThisRunAndThePreviousOne() throws {
        let home = FileManager.default.temporaryDirectory.appending(path: "jarvis-log-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: home) }
        let file = BrainLaunch.logFile(home: home)
        #expect(file.path.hasSuffix("/Library/Logs/Jarvis/brain.log"))
        let previous = BrainLaunch.previousLogFile(file)
        #expect(previous.lastPathComponent == "brain.previous.log")

        for run in 1...3 {
            let handle = try BrainLaunch.startLog(at: file)
            try handle.write(contentsOf: Data("run \(run)\n".utf8))
            try handle.close()
        }
        #expect(try String(contentsOf: file, encoding: .utf8) == "run 3\n")
        #expect(try String(contentsOf: previous, encoding: .utf8) == "run 2\n")
        let mode = try FileManager.default.attributesOfItem(atPath: file.path)[.posixPermissions] as? Int
        #expect(mode == 0o600, "the log is the user's only")
    }

    @Test func readsTheAddressLine() {
        #expect(BrainLaunch.address(fromLine: "Open http://localhost:8791/#t=abc-DEF_123\n") == BrainAddress(port: 8791, token: "abc-DEF_123"))
        #expect(BrainLaunch.address(fromLine: "2026 INFO jarvis: listening on 127.0.0.1:8791") == nil)
        #expect(BrainLaunch.address(fromLine: "Open http://localhost:0/#t=abc") == nil)
        #expect(BrainLaunch.address(fromLine: "Open http://localhost:80/#t=") == nil)
        #expect(BrainLaunch.address(fromLine: "Open http://localhost:80/?t=abc") == nil)
    }

    @Test func addressGivesHostAndOriginTheBrainAccepts() {
        let address = BrainAddress(port: 50123, token: "secret")
        #expect(address.sessionURL.absoluteString == "ws://127.0.0.1:50123/v1/session")
        #expect(address.origin == "http://127.0.0.1:50123")
        #expect(!"\(address)".contains("secret"), "the token never appears in logs")
    }

    @Test func settingsPrecedence() {
        let plist: [String: Any] = ["JarvisRepository": "/built/here"]
        var settings = BrainSettings.load(defaults: [:], infoPlist: plist)
        #expect(settings == BrainSettings(repository: "/built/here", backend: "openai", extraArguments: []))
        settings = BrainSettings.load(defaults: ["JarvisRepository": "/mine", "JarvisBackend": "fake", "JarvisBrainArguments": ["--no-memory"]], infoPlist: plist)
        #expect(settings == BrainSettings(repository: "/mine", backend: "fake", extraArguments: ["--no-memory"]))
    }

    @Test func restartPolicy() {
        var policy = RestartPolicy()
        #expect(policy.restartDelay(now: 0, wasReady: false) == nil, "a brain that never started is not restarted")
        #expect(policy.restartDelay(now: 0, wasReady: true) == 1)
        #expect(policy.restartDelay(now: 1, wasReady: true) == 2)
        #expect(policy.restartDelay(now: 2, wasReady: true) == 4)
        #expect(policy.restartDelay(now: 3, wasReady: true) == nil, "three restarts per minute at most")
        #expect(policy.restartDelay(now: 70, wasReady: true) == 1, "the window slides")
        policy.reset()
        #expect(policy.restartDelay(now: 71, wasReady: true) == 1)
    }

    @Test func explainsFixableReasons() {
        let busy = BrainLaunch.explain("exited with code 1: ERROR jarvis: the brain cannot start: another Jarvis brain uses the state folder /x")
        #expect(busy.contains("pkill -f \"jarvis serve\""))
        #expect(BrainLaunch.explain("exited with code 1: ModuleNotFoundError: No module named 'websockets'").contains("pip install -r requirements.txt"))
        #expect(BrainLaunch.explain("was killed by signal 9") == "was killed by signal 9")
    }

    @Test func logTail() {
        var tail = LogTail(capacity: 2)
        tail.append("a\nb ERROR boom\nc")
        #expect(tail.lines == ["a", "b ERROR boom"])
        tail.append("d\n")
        #expect(tail.lines == ["b ERROR boom", "cd"])
        #expect(tail.reason == "b ERROR boom")
    }
}

@Suite struct LinkPolicyTests {
    @Test func helloOfTheMacClient() throws {
        let text = try MessageCoding.encode(LinkPolicy.hello(token: "tok", sessionId: "s-1"))
        let object = try #require(try JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any])
        #expect(object["type"] as? String == "hello")
        #expect(object["v"] as? Int == 1)
        #expect(object["session_id"] as? String == "s-1")
        #expect(object["mic_rates"] as? [Int] == [16000, 24000])
        let client = try #require(object["client"] as? [String: Any])
        #expect(client["kind"] as? String == "mac")
        #expect((client["tools"] as? [Any])?.isEmpty == true)
    }

    @Test func backoffThenGiveUpAfterSixtySeconds() {
        var policy = LinkPolicy()
        var now = 0.0
        var delays: [Double] = []
        while case .retry(let delay) = policy.afterClose(code: 1006, reason: "", now: now) {
            delays.append(delay)
            now += delay
        }
        #expect(Array(delays.prefix(5)) == [0.5, 1, 2, 4, 5])
        #expect(now <= 60 && now > 50)
        #expect(policy.afterClose(code: nil, reason: "", now: now) == .fail("Lost the connection to the brain for 60 s."))
    }

    @Test func welcomeResetsTheWindow() {
        var policy = LinkPolicy()
        _ = policy.afterClose(code: 1006, reason: "", now: 0)
        _ = policy.afterClose(code: 1006, reason: "", now: 1)
        policy.welcomed()
        #expect(policy.afterClose(code: 1006, reason: "", now: 100) == .retry(after: 0.5))
    }

    @Test func fatalCodesDoNotRetry() {
        var policy = LinkPolicy()
        guard case .fail(let text) = policy.afterClose(code: 4403, reason: "Origin x", now: 0) else {
            Issue.record("4403 must fail")
            return
        }
        #expect(text.contains("(brain said: Origin x)"))
        for code in [4400, 4401, 4409] {
            if case .retry = policy.afterClose(code: code, reason: "", now: 0) { Issue.record("\(code) must fail") }
        }
    }
}

@Suite struct ProviderKeyTests {
    private let openai = ProviderKey.all.first { $0.id == "openai" }!
    private let gemini = ProviderKey.all.first { $0.id == "gemini" }!

    @Test func variablesThePackagesRead() {
        #expect(ProviderKey.all.map(\.variable) == ["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY"])
        #expect(Set(ProviderKey.all.map(\.id)).count == 5)
    }

    @Test func status() {
        #expect(openai.status(saved: true, environment: [:]) == .saved)
        #expect(openai.status(saved: false, environment: ["OPENAI_API_KEY": "x"]) == .fromEnvironment)
        #expect(openai.status(saved: false, environment: ["OPENAI_API_KEY": ""]) == .missing)
        #expect(gemini.status(saved: false, environment: ["GOOGLE_API_KEY": "x"]) == .fromEnvironment)
        #expect(openai.status(saved: true, environment: ["OPENAI_API_KEY": "x"]) == .saved)
    }

    @Test func savedKeysGoIntoTheBrainEnvironment() {
        let environment = ProviderKey.environment(
            inherited: ["PATH": "/usr/bin", "OPENAI_API_KEY": "from-shell", "XAI_API_KEY": "kept"],
            saved: ["OPENAI_API_KEY": "from-keychain", "ANTHROPIC_API_KEY": "", "UNRELATED": "ignored"]
        )
        #expect(environment == ["PATH": "/usr/bin", "OPENAI_API_KEY": "from-keychain", "XAI_API_KEY": "kept"])
    }

    @Test func entryIsCleanedWithoutQuotingIt() throws {
        #expect(try ProviderKey.cleaned("  abc-123\n") == "abc-123")
        #expect(throws: ProviderKey.EntryProblem.empty) { try ProviderKey.cleaned(" \n") }
        #expect(throws: ProviderKey.EntryProblem.hasWhitespace) { try ProviderKey.cleaned("abc 123") }
        #expect(throws: ProviderKey.EntryProblem.tooLong) { try ProviderKey.cleaned(String(repeating: "a", count: 5000)) }
    }
}
