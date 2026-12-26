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

    @Test func unheardRepliesAndRepeatedFragmentsDoNotClutterTheConversation() {
        let view = TranscriptTextView.make()
        let start = Self.line("a", .user, "Can you")
        view.show([start, Self.line("b", .model, "Unheard words")])
        view.show([
            start, Self.line("b", .model, "", cut: true), Self.line("c", .user, "Can you"),
            Self.line("d", .user, "Can you"), Self.line("e", .user, "Open my calendar."),
            Self.line("f", .model, "I see", cut: true), Self.line("g", .user, "Yes."), Self.line("h", .user, "Yes."),
        ])
        view.selectAll(nil)
        #expect(view.copied(view.selectedRange()) == "You: Can you\n\nYou: Open my calendar.\n\nJarvis: I see (interrupted)\n\nYou: Yes.\n\nYou: Yes.")
    }

    @Test func aSelectionFollowsItsTurnUntilItRollsOutOfTheTranscript() {
        let view = TranscriptTextView.make()
        let turns = [Self.line("a", .user, "One"), Self.line("b", .model, "Two"), Self.line("c", .user, "Three")]
        view.show(turns)
        view.setSelectedRange((view.string as NSString).range(of: "Two"))
        view.show(Array(turns.dropFirst()))
        #expect(view.copied(view.selectedRange()) == "Two")
        view.show(Array(turns.dropFirst(2)))
        #expect(view.selectedRange().length == 0)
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
        #expect(view.copied(NSRange(location: 0, length: view.string.utf16.count)) == "You: Hello there\n\nJarvis: Hi, how are you?\n\nYou: Fine")
        #expect(view.height(width: 400) > 0)
        view.show([])
        #expect(view.string.isEmpty)
    }
}

@MainActor @Suite struct TranscriptFinderTests {
    @Test func searchIgnoresDecorationsAndKeepsSelectionAndClipboardText() throws {
        let view = TranscriptTextView.make()
        let finder = TranscriptFinder()
        finder.view = view
        view.show([
            TranscriptTextTests.line("q", .typed, "☕️ café?"),
            TranscriptTextTests.line("a", .model, "CAFÉ\ncafe"),
        ])
        let selection = (view.string as NSString).range(of: "☕️")
        view.setSelectedRange(selection)
        finder.query = "Jarvis"
        #expect(finder.matches.isEmpty)
        finder.query = "typed"
        #expect(finder.matches.isEmpty)
        finder.query = " cafe "
        #expect(finder.matches.count == 3)
        #expect(finder.matches.first == (view.string as NSString).range(of: "café"))
        finder.advance(-1)
        #expect(finder.index == 2)
        finder.advance(1)
        #expect(finder.index == 0)
        let pasteboard = NSPasteboard.withUniqueName()
        defer { pasteboard.releaseGlobally() }
        #expect(finder.copy(to: pasteboard))
        #expect(pasteboard.string(forType: .string) == "You: ☕️ café?\n\nJarvis: CAFÉ\ncafe")
        #expect(view.selectedRange() == selection)
        finder.close()
        #expect(finder.matches.isEmpty && finder.query.isEmpty)
    }

    @Test func partialReplacementsClampTheActiveResult() {
        let view = TranscriptTextView.make()
        let finder = TranscriptFinder()
        finder.view = view
        view.show([TranscriptTextTests.line("a", .model, "one one")])
        finder.query = "one"
        finder.advance(1)
        #expect(finder.index == 1)
        view.show([TranscriptTextTests.line("a", .model, "one", cut: true)])
        finder.refresh()
        #expect(finder.matches.count == 1 && finder.index == 0)
        view.show([])
        finder.refresh()
        finder.advance(1)
        #expect(finder.matches.isEmpty)
    }
}
