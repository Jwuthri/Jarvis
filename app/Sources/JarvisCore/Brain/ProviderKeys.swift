import Foundation

/// The provider keys the app can keep for the brain. A key is stored only in the macOS Keychain and
/// reaches the brain only as an environment variable of the child process, under the name the provider's
/// Python package reads. The app never shows, logs or writes a key, and never sends one on the socket.
public struct ProviderKey: Sendable, Equatable, Identifiable {
    public let id: String
    public let label: String
    /// The variable the brain's environment gets; also the Keychain account name.
    public let variable: String
    /// Variables that count as the key being set in the app's own environment.
    public let environmentNames: [String]

    /// The provider's page where the user makes a key.
    public var page: URL? {
        let page = switch id {
        case "openai": "https://platform.openai.com/api-keys"
        case "anthropic": "https://platform.claude.com/settings/keys"
        case "gemini": "https://aistudio.google.com/apikey"
        case "xai": "https://console.x.ai"
        case "openrouter": "https://openrouter.ai/settings/keys"
        default: ""
        }
        return URL(string: page)
    }

    /// Variable names as the provider packages read them.
    public static let all: [ProviderKey] = [
        ProviderKey(id: "openai", label: "OpenAI", variable: "OPENAI_API_KEY", environmentNames: ["OPENAI_API_KEY"]),
        ProviderKey(id: "anthropic", label: "Anthropic (Claude)", variable: "ANTHROPIC_API_KEY", environmentNames: ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"]),
        ProviderKey(id: "gemini", label: "Google (Gemini)", variable: "GEMINI_API_KEY", environmentNames: ["GEMINI_API_KEY", "GOOGLE_API_KEY"]),
        ProviderKey(id: "xai", label: "xAI (Grok)", variable: "XAI_API_KEY", environmentNames: ["XAI_API_KEY"]),
        ProviderKey(id: "openrouter", label: "OpenRouter", variable: "OPENROUTER_API_KEY", environmentNames: ["OPENROUTER_API_KEY"]),
    ]

    public enum Status: Equatable, Sendable {
        /// Saved in the Keychain; this is the key the brain gets.
        case saved
        /// Not saved, but set in the environment the app was started with; the brain inherits it.
        case fromEnvironment
        case missing

        public var text: String {
            switch self {
            case .saved: "saved"
            case .fromEnvironment: "from the environment"
            case .missing: "missing"
            }
        }
    }

    /// The key's status from whether it is saved and from the app's environment (only presence is read).
    public func status(saved: Bool, environment: [String: String]) -> Status {
        if saved { return .saved }
        if environmentNames.contains(where: { !(environment[$0] ?? "").isEmpty }) { return .fromEnvironment }
        return .missing
    }

    /// The brain's environment: the inherited one, with every saved key set under its variable. A saved
    /// key replaces a value of the same name from the environment, since saving it was the user's choice.
    public static func environment(inherited: [String: String], saved: [String: String]) -> [String: String] {
        var environment = inherited
        for key in all {
            if let value = saved[key.variable], !value.isEmpty { environment[key.variable] = value }
        }
        return environment
    }

    public enum EntryProblem: Error, Equatable, CustomStringConvertible {
        case empty
        case hasWhitespace
        case tooLong

        public var description: String {
            switch self {
            case .empty: "The key is empty."
            case .hasWhitespace: "The key contains spaces or line breaks; paste only the key."
            case .tooLong: "This is too long to be an API key."
            }
        }
    }

    /// The key as typed, trimmed at both ends, or why it cannot be one. It never quotes the text.
    public static func cleaned(_ typed: String) throws -> String {
        let key = typed.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty else { throw EntryProblem.empty }
        guard !key.contains(where: \.isWhitespace) else { throw EntryProblem.hasWhitespace }
        guard key.utf8.count <= 4096 else { throw EntryProblem.tooLong }
        return key
    }
}
