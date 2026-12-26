import Foundation
import Observation

public struct HistoryRequest: Codable, Equatable, Sendable {
    public var request = UUID().uuidString
    public var action: String
    public var chat: String?
    public var query: String?
    public var offset: Int?
    public var title: String?
}

public struct ChatSummary: Codable, Equatable, Sendable, Identifiable {
    public let id: String
    public let title: String
    public let updated: Double
    public let count: Int
    public let pictures: Bool
}

public struct ArchivedLine: Codable, Equatable, Sendable {
    let id: String
    let text: String
    let role: String
    let cut: Bool
    let image: Data?
}

public struct HistoryResult: Codable, Equatable, Sendable {
    let request: String
    let action: String
    let chat: String?
    let items: [ChatSummary]?
    let more: Bool?
    let line: ArchivedLine?
    let error: String?
}

/// A switch is applied only after the archive has delivered the entire requested conversation.
public struct SavedChat: Sendable {
    public let id: String
    let lines: [TranscriptLine]
}

@MainActor @Observable
public final class ChatHistory {
    public private(set) var items: [ChatSummary] = []
    public private(set) var more = false
    public private(set) var error: String?
    public private(set) var query = ""
    public private(set) var pending: HistoryRequest?
    public private(set) var selection: SavedChat?
    @ObservationIgnored private var buffer: [TranscriptLine] = []

    public var busy: Bool { pending != nil && pending?.action != "list" }

    func begin(_ request: HistoryRequest) {
        pending = request
        error = nil
        buffer = []
        selection = nil
        if request.action == "list" {
            query = request.query ?? ""
            if request.offset == nil { items = []; more = false }
        }
    }

    public func cancel() {
        pending = nil
        selection = nil
        buffer = []
        error = nil
    }

    func clear() {
        cancel()
        query = ""
        items = []
        more = false
    }

    func fail(_ text: String) {
        cancel()
        error = text
    }

    /// Returns true if a mutation needs a new index. Late results from a previous search are ignored.
    func receive(_ result: HistoryResult) -> Bool {
        guard let request = pending, request.request == result.request else { return false }
        if result.action == "error" {
            fail(result.error ?? "Unable to access history.")
            return false
        }
        guard request.chat == result.chat else { return false }
        if result.action == "line", request.action == "open", let row = result.line,
           let role = TranscriptLine.Role(rawValue: row.role), role != .system,
           buffer.count < SessionModel.transcriptMaxLines {
            let picture = row.image.flatMap { $0.count <= 2 * 1024 * 1024 && $0.starts(with: [0xff, 0xd8, 0xff]) ? $0 : nil }
            buffer.append(TranscriptLine(id: "archive:" + row.id, role: role, text: row.text, final: true, cut: row.cut, image: picture))
            return false
        }
        guard result.action == request.action else { return false }
        pending = nil
        switch result.action {
        case "list":
            if request.offset == nil { items = [] }
            for item in result.items ?? [] where !items.contains(where: { $0.id == item.id }) { items.append(item) }
            more = result.more == true
        case "open":
            if let id = result.chat { selection = SavedChat(id: id, lines: buffer) }
            buffer = []
        case "rename", "delete": return true
        default: break
        }
        return false
    }
}
