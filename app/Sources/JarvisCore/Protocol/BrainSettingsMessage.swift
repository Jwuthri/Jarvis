import Foundation

/// The brain's "settings" message, sent after every welcome. The app keeps it whole (so it encodes back
/// exactly as it came) and reads only the parts it shows: where the work runs on this Mac and what leaves
/// it. A brain without the newer parts sends fewer of them; they read as absent.
public struct BrainSettingsMessage: Sendable, Equatable {
    public let raw: JSONValue
    public let status: BrainStatus

    public init(raw: JSONValue) {
        self.raw = raw
        status = BrainStatus(raw)
    }
}

/// What the brain reports about the programs on this Mac, the roles it runs and what leaves the Mac.
/// Only the brain's words: the app does not probe anything itself.
public struct BrainStatus: Sendable, Equatable {
    /// The model server on this Mac (Ollama, LM Studio or another).
    public struct Server: Sendable, Equatable {
        public let url: String
        public let reachable: Bool
        /// "ollama", "lmstudio", "other", or nil when unknown.
        public let kind: String?
        public let version: String?
        public let models: [String]
        /// Models the brain refuses because they run outside this Mac.
        public let refused: [String]
        public let reason: String?
    }

    /// One speech-to-text engine of the local voice.
    public struct SpeechEngine: Sendable, Equatable, Identifiable {
        public let engine: String
        public let ready: Bool
        public let reason: String?

        public var id: String { engine }
    }

    /// What runs now for one role.
    public struct Role: Sendable, Equatable, Identifiable {
        public let role: String
        /// "ready", "off" or "unavailable".
        public let state: String
        public let provider: String?
        public let model: String?
        public let reason: String?

        public var id: String { role }
    }

    /// Where data goes, in the brain's words.
    public struct Egress: Sendable, Equatable {
        public let offline: Bool
        public let nothingLeaves: Bool
        public let lines: [String]
    }

    public let server: Server?
    public let speech: [SpeechEngine]
    public let running: [Role]
    public let egress: Egress?
    /// values.limits.offline: whether the brain runs in offline mode.
    public let offline: Bool?
    /// values.language, such as "en-US".
    public let language: String?

    public init(_ raw: JSONValue) {
        let local = raw["catalog"]?["local"]
        server = local?["server"].flatMap(Self.server)
        speech = local?["speech"]?.arrayValue?.compactMap(Self.speechEngine) ?? []
        running = raw["running"]?.arrayValue?.compactMap(Self.role) ?? []
        egress = raw["egress"].flatMap(Self.egress)
        offline = raw["values"]?["limits"]?["offline"]?.boolValue
        language = raw["values"]?["language"]?.stringValue
    }

    private static func server(_ value: JSONValue) -> Server? {
        guard let url = value["url"]?.stringValue, let reachable = value["reachable"]?.boolValue else { return nil }
        return Server(
            url: url, reachable: reachable, kind: value["kind"]?.stringValue, version: value["version"]?.stringValue,
            models: value["models"]?.arrayValue?.compactMap(\.stringValue) ?? [],
            refused: value["refused"]?.arrayValue?.compactMap(\.stringValue) ?? [],
            reason: value["reason"]?.stringValue
        )
    }

    private static func speechEngine(_ value: JSONValue) -> SpeechEngine? {
        guard let engine = value["engine"]?.stringValue, let ready = value["ready"]?.boolValue else { return nil }
        return SpeechEngine(engine: engine, ready: ready, reason: value["reason"]?.stringValue)
    }

    private static func role(_ value: JSONValue) -> Role? {
        guard let role = value["role"]?.stringValue, let state = value["state"]?.stringValue else { return nil }
        return Role(role: role, state: state, provider: value["provider"]?.stringValue, model: value["model"]?.stringValue, reason: value["reason"]?.stringValue)
    }

    private static func egress(_ value: JSONValue) -> Egress? {
        guard let offline = value["offline"]?.boolValue, let nothing = value["nothing_leaves"]?.boolValue,
              let lines = value["lines"]?.arrayValue?.compactMap(\.stringValue) else { return nil }
        return Egress(offline: offline, nothingLeaves: nothing, lines: lines)
    }

    // MARK: - Words

    /// The heading over the egress lines: "nothing" only when the brain says nothing leaves.
    public var egressHeading: String? {
        guard let egress else { return nil }
        guard egress.nothingLeaves else { return "What leaves your Mac:" }
        return egress.offline
            ? "What leaves your Mac: nothing (offline mode: the brain refuses other connections)"
            : "What leaves your Mac: nothing"
    }

    /// One line for the model server, or nil when the brain reports none.
    public var serverLine: String? {
        guard let server else { return nil }
        let place = Self.hostPort(server.url)
        guard server.reachable else {
            return server.reason ?? "No model server answers at \(place)."
        }
        let name = switch server.kind {
        case "ollama": server.version.map { "Ollama \($0)" } ?? "Ollama"
        case "lmstudio": "LM Studio"
        default: "A model server"
        }
        let count = server.models.count == 1 ? "1 model" : "\(server.models.count) models"
        return "\(name) at \(place): \(count)."
    }

    /// The refused models, or nil when none.
    public var refusedLine: String? {
        guard let server, !server.refused.isEmpty else { return nil }
        let count = server.refused.count == 1 ? "1 model that runs" : "\(server.refused.count) models that run"
        return "Refused \(count) outside this Mac: \(server.refused.joined(separator: ", "))."
    }

    /// The speech engine of the Mac app's local voice.
    public var appleSpeech: SpeechEngine? { speech.first { $0.engine == "apple-speech" } }

    /// The roles that do not run although chosen, with the brain's reason.
    public var unavailableRoles: [Role] { running.filter { $0.state == "unavailable" } }

    /// The roles that send their data to a provider not on this Mac: what keeps offline mode from starting.
    public var rolesOffThisMac: [Role] {
        running.filter { $0.state != "off" && $0.provider != nil && $0.provider != "local" && $0.provider != "fake" }
    }

    /// The display name of a role.
    public static func roleTitle(_ role: String) -> String {
        switch role {
        case "voice": "Voice"
        case "vision": "Zoom"
        case "worker": "Jobs"
        case "control": "Apps"
        case "summary": "Memory"
        case "talk": "Talk"
        default: role
        }
    }

    /// "127.0.0.1:11434" from "http://127.0.0.1:11434/v1", or the text as given when it is not a URL.
    static func hostPort(_ url: String) -> String {
        guard let components = URLComponents(string: url), let host = components.host else { return url }
        return components.port.map { "\(host):\($0)" } ?? host
    }
}

extension JSONValue {
    public subscript(key: String) -> JSONValue? {
        if case .object(let object) = self { return object[key] }
        return nil
    }

    public var arrayValue: [JSONValue]? {
        if case .array(let array) = self { return array }
        return nil
    }

    public var stringValue: String? {
        if case .string(let string) = self { return string }
        return nil
    }

    public var boolValue: Bool? {
        if case .bool(let bool) = self { return bool }
        return nil
    }
}
