import Foundation

/// One model of OpenRouter's public list (https://openrouter.ai/api/v1/models). Reading it needs no key and sends nothing about the user.
public struct OpenRouterModel: Sendable, Equatable, Identifiable {
    public static let list = URL(string: "https://openrouter.ai/api/v1/models?output_modalities=all")!

    public let id: String
    public let name: String
    let input: Set<String>
    let output: Set<String>
    let tools: Bool
    /// USD per token.
    let promptPrice: Double?
    let answerPrice: Double?

    /// The models of an answer of ``list``, in its order (newest first). Aliases ("~…-latest") are left out: the brain takes
    /// fixed ids only. So are the ":batch" ones, which answer hours later.
    public static func read(_ data: Data) throws -> [OpenRouterModel] {
        struct Answer: Decodable {
            struct Model: Decodable {
                struct Architecture: Decodable {
                    let input_modalities: [String]?
                    let output_modalities: [String]?
                }
                let id: String
                let name: String?
                let architecture: Architecture?
                let supported_parameters: [String]?
                let pricing: [String: JSONValue]?
            }
            let data: [Model]
        }
        return try JSONDecoder().decode(Answer.self, from: data).data.compactMap { model in
            guard model.id.wholeMatch(of: /[A-Za-z0-9][A-Za-z0-9._:\/@-]{0,127}/) != nil, !model.id.hasSuffix(":batch") else { return nil }
            func price(_ key: String) -> Double? { model.pricing?[key]?.stringValue.flatMap(Double.init) }
            return OpenRouterModel(
                id: model.id, name: model.name ?? model.id, input: Set(model.architecture?.input_modalities ?? []),
                output: Set(model.architecture?.output_modalities ?? []), tools: model.supported_parameters?.contains("tools") ?? false,
                promptPrice: price("prompt"), answerPrice: price("completion")
            )
        }
    }

    /// Whether the model can do the work of ``part``: the agent calls tools and looks at screenshots, a decision model answers
    /// typed questions about them, and notes only need text.
    public func fits(_ part: ModelPart) -> Bool {
        switch part {
        case .agent: tools && input.contains("image") && output == ["text"]
        case .memory: input.contains("text") && output == ["text"]
        case .decision: input.contains("image") && output == ["decisions"]
        case .speech, .voice: false
        }
    }

    /// Whether every word of ``query`` is in the name or the id.
    public func matches(_ query: String) -> Bool {
        query.split(separator: " ").allSatisfy { "\(id) \(name)".localizedCaseInsensitiveContains($0) }
    }

    /// "$2 in, $10 out per 1M tokens", or "free".
    public var price: String? {
        // OpenRouter's router models have no price of their own (-1).
        guard let promptPrice, promptPrice >= 0 else { return nil }
        func dollars(_ perToken: Double) -> String {
            "$" + (perToken * 1_000_000).formatted(.number.precision(.fractionLength(0...3)).locale(Locale(identifier: "en_US")))
        }
        let answer = answerPrice ?? 0
        if promptPrice == 0, answer == 0 { return "free" }
        return answer > 0 ? "\(dollars(promptPrice)) in, \(dollars(answer)) out per 1M tokens" : "\(dollars(promptPrice)) per 1M tokens"
    }

    public var cloud: CloudModel { CloudModel(provider: "openrouter", model: id, label: id, hint: price) }
}
