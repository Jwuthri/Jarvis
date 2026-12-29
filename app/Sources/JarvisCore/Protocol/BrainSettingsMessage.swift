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

    /// The settings.apply that uses ``model`` where it belongs: a speech model as the voice on this Mac, a
    /// voice as its voice, an answer model for the agent, or only for ``part`` memory. nil for a model with no setting.
    public func applyUsing(_ model: LocalModel, for part: ModelPart? = nil) -> ClientMessage? {
        var values = raw["values"] ?? .object([:])
        switch model.kind {
        case "speech":
            values = voiceOnThisMac(values).setting(["roles", "voice", "model"], .string(model.id))
        case "voice":
            values = voiceOnThisMac(values).setting(["roles", "voice", "voice"], .string(model.id))
        case "decision":
            values = values.setting(["roles", "decision", "provider"], .string("local"))
            values = values.setting(["roles", "decision", "model"], .string(model.id))
        case "llm":
            // Apps need a model that sees and calls tools: with any other, control stays where it is, and the row says so.
            let controls = raw["catalog"]?["models"]?.arrayValue?.contains {
                $0["role"]?.stringValue == "control" && $0["provider"]?.stringValue == "local" && $0["id"]?.stringValue == model.id
            } ?? false
            let roles = part == .memory ? ["summary"] : ["worker", "vision", "talk"] + (controls ? ["control"] : [])
            for role in roles {
                values = values.setting(["roles", role, "provider"], .string("local"))
                values = values.setting(["roles", role, "model"], .string(model.id))
            }
        default:
            return nil
        }
        return apply(values)
    }

    /// The settings.apply of a preset of the catalogue: its roles and its offline limit over the values in force.
    public func applyPreset(_ id: String) -> ClientMessage? {
        guard let preset = raw["catalog"]?["presets"]?.arrayValue?.first(where: { $0["id"]?.stringValue == id }),
              case .object(let roles)? = preset["roles"] else { return nil }
        var values = raw["values"] ?? .object([:])
        for (role, fields) in roles {
            guard case .object(let fields) = fields else { continue }
            for (key, value) in fields { values = values.setting(["roles", role, key], value) }
        }
        if let offline = preset["limits"]?["offline"] { values = values.setting(["limits", "offline"], offline) }
        return apply(values)
    }

    /// A settings.apply of ``values`` from this message's revision; confirmed with ``confirmId`` when given.
    public func apply(_ values: JSONValue, confirmId: String? = nil) -> ClientMessage {
        var object: [String: JSONValue] = [
            "type": .string("settings.apply"), "values": values,
            "base_revision": raw["revision"] ?? .number(0), "confirmed": .bool(confirmId != nil),
        ]
        if let confirmId { object["confirm_id"] = .string(confirmId) }
        return .settingsApply(.object(object))
    }
}

/// One model of this Mac in the download lists of Settings (catalog.local.models).
public struct LocalModel: Sendable, Equatable, Identifiable {
    /// "speech", "voice", "llm" or "decision"; a kind Settings does not title is listed after these under its own name.
    public let kind: String
    public let id: String
    public let label: String
    public let sizeMB: Int
    public let note: String
    public let recommended: Bool
    /// "builtin", "installed", "missing" or "downloading".
    public let state: String
    public let selectable: Bool
    public let command: String?
    public let bytes: Int?

    public init(kind: String, id: String, label: String, sizeMB: Int, note: String, recommended: Bool, state: String,
                selectable: Bool, command: String?, bytes: Int? = nil) {
        self.kind = kind
        self.id = id
        self.label = label
        self.sizeMB = sizeMB
        self.note = note
        self.recommended = recommended
        self.state = state
        self.selectable = selectable
        self.command = command
        self.bytes = bytes
    }

    /// "1.0 GB", "481 MB", or nil when nothing downloads.
    public var sizeText: String? { Self.size(bytes: sizeMB * 1_000_000) }

    public static func size(bytes: Int) -> String? {
        guard bytes > 0 else { return nil }
        let mb = Double(bytes) / 1_000_000
        return mb >= 1000 ? String(format: "%.1f GB", mb / 1000) : "\(Int(mb.rounded())) MB"
    }

    /// The list titles of Settings, in order.
    public static let titles: [(kind: String, title: String)] = [
        ("speech", "Speech to text"), ("voice", "Text to speech"), ("llm", "Answers, zoom and jobs"), ("decision", "Decision model"),
    ]

    /// The lists to show for ``models``: the titled kinds first, then any other kind the brain sends, in its order.
    public static func kinds(of models: [LocalModel]) -> [(kind: String, title: String)] {
        var out = titles.filter { title in models.contains { $0.kind == title.kind } }
        for model in models where !out.contains(where: { $0.kind == model.kind }) {
            out.append((model.kind, model.kind.prefix(1).uppercased() + model.kind.dropFirst()))
        }
        return out
    }

    /// The approval a preset of the catalogue asks for ("each"), or nil.
    public static func presetApproval(_ id: String, in raw: JSONValue?) -> String? {
        raw?["catalog"]?["presets"]?.arrayValue?.first { $0["id"]?.stringValue == id }?["approval"]?.stringValue
    }
}

extension JSONValue {
    /// A copy with ``value`` at ``path``, objects made where missing.
    public func setting(_ path: [String], _ value: JSONValue) -> JSONValue {
        guard let key = path.first else { return value }
        var object: [String: JSONValue] = if case .object(let o) = self { o } else { [:] }
        object[key] = (object[key] ?? .null).setting(Array(path.dropFirst()), value)
        return .object(object)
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
    /// The models of this Mac Settings lists for download.
    public let models: [LocalModel]
    /// SelfJev on this Mac (catalog.local.decision): why its engine cannot load, and whether the adapter is here.
    public let selfJevProblem: String?
    public let selfJevAdapter: Bool?
    /// The values of one role in force.
    public struct RoleValues: Sendable, Equatable {
        public let provider: String?
        public let model: String?
        public let voice: String?
    }

    /// One preset of the catalogue: a choice for every role at once, such as "All OpenAI".
    public struct Preset: Sendable, Equatable, Identifiable {
        public let id: String
        public let label: String
        public let note: String
        let roles: [String: RoleValues]
        let offline: Bool?
    }

    /// The presets, in the brain's order.
    public let presets: [Preset]
    /// The display name of each provider, by id.
    public let providerLabels: [String: String]
    /// The online models of each role a provider can do, in the brain's order: the first of a provider is its default.
    public let cloud: [String: [CloudModel]]
    /// The providers without a key, by role.
    let withoutKey: [String: Set<String>]
    /// The voice names of each provider, default first.
    public let voices: [String: [String]]
    /// The role values in force, by role.
    public let roles: [String: RoleValues]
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
        models = local?["models"]?.arrayValue?.compactMap(Self.localModel) ?? []
        selfJevProblem = local?["decision"]?["problem"]?.stringValue
        selfJevAdapter = local?["decision"]?["adapter"]?.boolValue
        roles = Self.roleValues(raw["values"]?["roles"])
        presets = raw["catalog"]?["presets"]?.arrayValue?.compactMap { preset in
            guard let id = preset["id"]?.stringValue, let label = preset["label"]?.stringValue else { return nil }
            return Preset(id: id, label: label, note: preset["note"]?.stringValue ?? "", roles: Self.roleValues(preset["roles"]),
                          offline: preset["limits"]?["offline"]?.boolValue)
        } ?? []
        providerLabels = (raw["catalog"]?["providers"]?.arrayValue ?? []).reduce(into: [:]) { labels, provider in
            if let id = provider["id"]?.stringValue { labels[id] = provider["short"]?.stringValue ?? provider["label"]?.stringValue }
        }
        var unavailable: Set<String> = []
        withoutKey = (raw["catalog"]?["choices"]?.arrayValue ?? []).reduce(into: [:]) { missing, choice in
            guard let role = choice["role"]?.stringValue, let provider = choice["provider"]?.stringValue else { return }
            if choice["available"]?.boolValue == false { unavailable.insert("\(role):\(provider)") }
            if choice["credential_found"]?.boolValue == false { missing[role, default: []].insert(provider) }
        }
        cloud = (raw["catalog"]?["models"]?.arrayValue ?? []).reduce(into: [:]) { cloud, model in
            guard let role = model["role"]?.stringValue, let provider = model["provider"]?.stringValue, provider != "local",
                  let id = model["id"]?.stringValue, !unavailable.contains("\(role):\(provider)") else { return }
            cloud[role, default: []].append(CloudModel(provider: provider, model: id, label: model["label"]?.stringValue ?? id, hint: model["hint"]?.stringValue))
        }
        voices = (raw["catalog"]?["voices"]?.arrayValue ?? []).reduce(into: [:]) { voices, voice in
            if let provider = voice["provider"]?.stringValue, let id = voice["id"]?.stringValue { voices[provider, default: []].append(id) }
        }
        running = raw["running"]?.arrayValue?.compactMap(Self.role) ?? []
        egress = raw["egress"].flatMap(Self.egress)
        offline = raw["values"]?["limits"]?["offline"]?.boolValue
        language = raw["values"]?["language"]?.stringValue
    }

    private static func roleValues(_ value: JSONValue?) -> [String: RoleValues] {
        guard case .object(let roles)? = value else { return [:] }
        return roles.mapValues { RoleValues(provider: $0["provider"]?.stringValue, model: $0["model"]?.stringValue, voice: $0["voice"]?.stringValue) }
    }

    /// The preset whose every choice is in force, or nil for a mix of the user's own.
    public var currentPreset: Preset? {
        presets.first { preset in
            (preset.offline == nil || preset.offline == (offline ?? false)) && !preset.roles.isEmpty
                && preset.roles.allSatisfy { role, chosen in roles[role]?.provider == chosen.provider && roles[role]?.model == chosen.model
                    && (chosen.voice == nil || roles[role]?.voice == chosen.voice) }
        }
    }

    /// One line of "In use now": what a part of Jarvis runs on.
    public struct InUse: Sendable, Equatable, Identifiable {
        public let role: String
        public let title: String
        public let model: String
        /// "OpenAI", or "This Mac".
        public let place: String
        public let onThisMac: Bool
        /// Why it does not run as chosen, in the brain's words.
        public let problem: String?
        /// The provider, when its key is missing.
        public let missingKey: String?

        public var id: String { role }
    }

    /// The roles as the app names them, in its order.
    static let parts = [("voice", "Voice"), ("talk", "Answers"), ("decision", "Decisions"), ("control", "Using your apps"),
                        ("vision", "Looking closely"), ("worker", "Agent"), ("summary", "Memory notes")]

    /// What each part of Jarvis runs on now. The talk model counts only with a voice on this Mac: an online
    /// voice thinks for itself. A part that is off is left out, except apps: the choice waits for them.
    public var inUseNow: [InUse] {
        Self.parts.compactMap { role, title in
            guard let chosen = roles[role], let provider = chosen.provider, let model = chosen.model else { return nil }
            if role == "talk", roles["voice"]?.provider != "local" { return nil }
            let entry = running.first { $0.role == role }
            let label = label(ofProvider: provider)
            var problem = entry?.state == "unavailable" ? entry?.reason ?? "It cannot run now." : nil
            if role == "decision", let line = decisionLine, !line.ready { problem = line.text }
            let noKey = lacksKey(role: role, provider: provider)
            if noKey {
                problem = "No \(label) key, so this cannot run." + (role == "decision" ? " Until you add one, a simple offline check answers and asks you more often." : "")
            }
            return InUse(role: role, title: title, model: models.first { $0.id == model }?.label ?? model, place: label,
                         onThisMac: provider == "local", problem: problem,
                         missingKey: noKey ? provider : nil)
        }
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

    private static func localModel(_ value: JSONValue) -> LocalModel? {
        guard let kind = value["kind"]?.stringValue, let id = value["id"]?.stringValue, let label = value["label"]?.stringValue,
              let state = value["state"]?.stringValue else { return nil }
        return LocalModel(
            kind: kind, id: id, label: label, sizeMB: value["size_mb"]?.intValue ?? 0, note: value["note"]?.stringValue ?? "",
            recommended: value["default"]?.boolValue ?? false, state: state, selectable: value["selectable"]?.boolValue ?? false,
            command: value["command"]?.stringValue, bytes: value["bytes"]?.intValue
        )
    }

    /// Whether the settings in force use ``model``: the voice on this Mac for speech and voices, the agent (or memory) for answers.
    public func inUse(_ model: LocalModel, for part: ModelPart? = nil) -> Bool {
        let voice = roles["voice"]
        switch model.kind {
        case "speech": return voice?.provider == "local" && voice?.model == model.id
        case "voice": return voice?.provider == "local" && voice?.voice == model.id
        case "decision": return roles["decision"]?.provider == "local" && roles["decision"]?.model == model.id
        case "llm":
            let role = roles[part == .memory ? "summary" : "worker"]
            return role?.provider == "local" && role?.model == model.id
        default: return false
        }
    }

    /// What answers Jarvis's quick decisions, in one sentence, and whether that is the model chosen. Never nil
    /// while a decision model is set: the heuristic fallback is always said, with the brain's reason.
    public var decisionLine: (text: String, ready: Bool)? {
        let entry = running.first { $0.role == "decision" }
        if let entry, entry.state == "unavailable" {
            let reason = (entry.reason ?? "the chosen model cannot run").replacingOccurrences(of: "heuristic fallback: ", with: "")
            return ("Decisions run on the heuristic fallback: \(reason).", false)
        }
        guard let chosen = roles["decision"] ?? entry.map({ RoleValues(provider: $0.provider, model: $0.model, voice: nil) }) else { return nil }
        let name = [chosen.provider, chosen.model].compactMap { $0 }.joined(separator: ":")
        guard chosen.provider == "local" else {
            return entry?.state == "ready" ? ("Decisions: \(name).", true) : ("Decisions: \(name), checked when Jarvis acts in apps.", true)
        }
        if let problem = selfJevProblem {
            return ("Decisions run on the heuristic fallback: SelfJev cannot load: \(problem)", false)
        }
        if selfJevAdapter == false {
            return ("Decisions run on Qwen3.5-4B without the SelfJev adapter until you download it.", false)
        }
        return ("Decisions run on SelfJev-4B Vision on this Mac.", true)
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
        case "decision": "Decision model"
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

    public var intValue: Int? {
        if case .number(let number) = self { return Int(exactly: number.rounded()) }
        return nil
    }

    public var boolValue: Bool? {
        if case .bool(let bool) = self { return bool }
        return nil
    }
}
