import Foundation

/// The four choices of Settings > Models. Each is its own: only the two speech parts go together, because one
/// live voice model hears and speaks, and the voice on this Mac needs both.
public enum ModelPart: String, CaseIterable, Identifiable, Sendable {
    case speech, voice, agent, decision

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .speech: "Speech to text"
        case .voice: "Text to speech"
        case .agent: "Agent"
        case .decision: "Decisions"
        }
    }

    /// The role of the brain's settings the part is read from.
    public var role: String {
        switch self {
        case .speech, .voice: "voice"
        case .agent: "worker"
        case .decision: "decision"
        }
    }

    /// The kind of the models of this Mac that fit it (LocalModel.kind).
    public var localKind: String { self == .agent ? "llm" : rawValue }
}

/// A model of an online provider, from the brain's catalogue.
public struct CloudModel: Sendable, Equatable, Identifiable {
    public let provider: String
    public let model: String
    public let label: String
    public let hint: String?

    public var id: String { "\(provider):\(model)" }
}

/// A choice in Settings that may need a provider's key first.
public enum ModelChoice: Sendable, Equatable {
    case cloud(ModelPart, CloudModel)
    case preset(String)
}

/// What one part runs on now.
public struct PartInUse: Sendable, Equatable {
    public let model: String
    /// "OpenAI", or "This Mac".
    public let place: String
    public let onThisMac: Bool
    /// Why it does not run as chosen.
    public let problem: String?
    /// The provider whose key is missing, when that is why.
    public let missingKey: String?
}

extension BrainSettingsMessage {
    /// The roles that go to the agent's provider with it: jobs keep the model picked, these take that provider's default.
    static let agentRoles = ["control", "vision", "summary", "talk"]

    /// The settings.apply of a choice, or nil when the brain's catalogue does not have it.
    public func apply(_ choice: ModelChoice) -> ClientMessage? {
        switch choice {
        case .preset(let id): applyPreset(id)
        case .cloud(let part, let model): applyCloud(part, model)
        }
    }

    private func applyCloud(_ part: ModelPart, _ model: CloudModel) -> ClientMessage {
        var values = (raw["values"] ?? .object([:])).setting(["limits", "offline"], .bool(false))
        let role = part.role
        let before = status.roles[role]?.provider
        values = values.setting(["roles", role, "provider"], .string(model.provider)).setting(["roles", role, "model"], .string(model.model))
        switch part {
        case .speech, .voice:
            if before != model.provider, let voice = status.voices[model.provider]?.first {
                values = values.setting(["roles", role, "voice"], .string(voice))
            }
        case .agent:
            for other in Self.agentRoles where status.roles[other]?.provider != model.provider {
                values = following(model.provider, role: other, in: values)
            }
        case .decision:
            break
        }
        return apply(values)
    }

    /// ``role`` on the provider's default model; unchanged when the provider cannot do it (control on xAI).
    private func following(_ provider: String, role: String, in values: JSONValue) -> JSONValue {
        guard status.cloud[role] != nil, let model = status.cloud[role]?.first(where: { $0.provider == provider }) else { return values }
        return values.setting(["roles", role, "provider"], .string(provider)).setting(["roles", role, "model"], .string(model.model))
    }

    /// The values with the voice on this Mac. Coming from a live voice, both speech parts and the talk model
    /// start: the first of each that is here, and the talk model of the agent's provider.
    func voiceOnThisMac(_ values: JSONValue) -> JSONValue {
        guard status.roles["voice"]?.provider != "local" else { return values }
        func here(_ kind: String, _ fallback: String) -> JSONValue {
            .string(status.models.first { $0.kind == kind && $0.state != "missing" && $0.state != "downloading" }?.id ?? fallback)
        }
        var out = values.setting(["roles", "voice", "provider"], .string("local"))
            .setting(["roles", "voice", "model"], here("speech", "apple-speech"))
            .setting(["roles", "voice", "voice"], here("voice", "default"))
        if let agent = status.roles["worker"], let provider = agent.provider, provider != status.roles["talk"]?.provider {
            if provider == "local", let model = agent.model {
                out = out.setting(["roles", "talk", "provider"], .string("local")).setting(["roles", "talk", "model"], .string(model))
            } else {
                out = following(provider, role: "talk", in: out)
            }
        }
        return out
    }

    /// The providers without a key that ``message`` would start to use, in the order of the roles.
    public func missingKeys(in message: ClientMessage) -> [String] {
        guard case .settingsApply(let raw) = message, let roles = raw["values"]?["roles"] else { return [] }
        let localVoice = roles["voice"]?["provider"]?.stringValue == "local"
        var missing: [String] = []
        for (role, _) in BrainStatus.parts where role != "talk" || localVoice {
            let now = status.roles[role]
            guard let provider = roles[role]?["provider"]?.stringValue, status.lacksKey(role: role, provider: provider),
                  provider != now?.provider || roles[role]?["model"]?.stringValue != now?.model else { continue }
            if !missing.contains(provider) { missing.append(provider) }
        }
        return missing
    }
}

extension BrainStatus {
    /// Whether the brain found no key for ``provider``. False when it did not say.
    public func lacksKey(role: String, provider: String) -> Bool { withoutKey[role]?.contains(provider) ?? false }

    public func label(ofProvider id: String) -> String { id == "local" ? "This Mac" : providerLabels[id] ?? id }

    /// What ``part`` runs on now, or nil before the brain says.
    public func now(_ part: ModelPart) -> PartInUse? {
        guard let entry = inUseNow.first(where: { $0.role == part.role }), let chosen = roles[part.role] else { return nil }
        var name = entry.model
        if part == .voice, let voice = chosen.voice {
            name = entry.onThisMac ? models.first { $0.kind == "voice" && $0.id == voice }?.label ?? voice : "\(entry.model), \(voice)"
        }
        return PartInUse(model: name, place: entry.place, onThisMac: entry.onThisMac, problem: entry.problem, missingKey: entry.missingKey)
    }

    /// The other parts of the agent: they follow it to a new provider, and are only shown.
    public var agentDetails: [InUse] { inUseNow.filter { BrainSettingsMessage.agentRoles.contains($0.role) } }

    /// The online models of ``part``, by provider in the brain's order.
    public func cloudModels(_ part: ModelPart) -> [(provider: String, models: [CloudModel])] {
        var groups: [(provider: String, models: [CloudModel])] = []
        for model in cloud[part.role] ?? [] {
            if groups.last?.provider == model.provider { groups[groups.count - 1].models.append(model) } else { groups.append((model.provider, [model])) }
        }
        return groups
    }

    /// The parts in use whose provider has no key, by provider: what the app asks for.
    public var keysNeeded: [(provider: String, titles: [String])] {
        var needed: [(provider: String, titles: [String])] = []
        for part in inUseNow {
            guard let provider = part.missingKey else { continue }
            if let index = needed.firstIndex(where: { $0.provider == provider }) { needed[index].titles.append(part.title) } else { needed.append((provider, [part.title])) }
        }
        return needed
    }

    /// One sentence for the first missing key, for the main window.
    public var keyNotice: String? {
        keysNeeded.first.map { "No \(label(ofProvider: $0.provider)) key. Needed for: \($0.titles.joined(separator: ", ").lowercased())." }
    }
}
