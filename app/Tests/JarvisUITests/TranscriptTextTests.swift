import AppKit
@testable import JarvisCore
@testable import JarvisUI
import Testing

@MainActor @Suite struct TranscriptTextTests {
    static func line(_ id: String, _ role: TranscriptLine.Role, _ text: String, cut: Bool = false) -> TranscriptLine {
        TranscriptLine(id: id, role: role, text: text, final: true, cut: cut)
    }

    @Test func oneSelectionCopiesManyMessagesWithWhoSaidThem() {
        let view = TranscriptTextView.make()
        let lines = [Self.line("a", .user, "Open my calendar."), Self.line("b", .model, "It is open."), Self.line("c", .typed, "Thanks")]
        view.show(lines)
        view.selectAll(nil)
        #expect(view.copied(view.selectedRange()) == "You: Open my calendar.\n\nJarvis: It is open.\n\nYou: Thanks")
        let board = NSPasteboard(name: .init("jarvis-test"))
        board.declareTypes([.string], owner: nil)
        #expect(view.writeSelection(to: board, type: .string))
        #expect(board.string(forType: .string)?.hasPrefix("You: Open") == true)
        // Part of one message comes without a name.
        let part = (view.string as NSString).range(of: "is open")
        #expect(view.copied(part) == "is open")
    }

    @Test func aSelectionStaysWhileJarvisSpeaks() {
        let view = TranscriptTextView.make()
        var lines = [Self.line("a", .user, "Hello there"), Self.line("b", .model, "Hi")]
        view.show(lines)
        let picked = (view.string as NSString).range(of: "Hello")
        view.setSelectedRange(picked)
        lines[1].text = "Hi, how are you?"
        lines.append(Self.line("c", .user, "Fine"))
        view.show(lines)
        #expect(view.selectedRange() == picked)
        #expect(view.string == "—\tHello there\nHi, how are you?\n—\tFine")
        let tops = view.height(width: 400) > 0 ? view.tops() : [:]
        #expect(tops["a"] == 0 && tops["b"]! > 20 && tops["c"]! > tops["b"]!)
        view.show([])
        #expect(view.string.isEmpty)
    }
}
