import AppKit
import Observation
import SwiftUI

/// Searches the displayed text in memory. Use TextKit's UTF-16 offsets for both matching and
/// highlighting, keeping the person's text selection separate from the search result.
@MainActor @Observable
final class TranscriptFinder {
    @ObservationIgnored weak var view: TranscriptTextView?
    var open = false
    var query = "" { didSet { refresh(reset: true) } }
    private(set) var index = 0
    private(set) var matches: [NSRange] = []

    func close() {
        query = ""
        open = false
    }

    func refresh(reset: Bool = false) {
        guard let view, let storage = view.textStorage else { return }
        let text = storage.string as NSString
        let all = NSRange(location: 0, length: text.length)
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        var results: [NSRange] = []
        if !term.isEmpty {
            // Skip speaker labels and the "typed" mark, just as Copy does.
            storage.enumerateAttribute(TranscriptTextView.decoration, in: all) { decoration, part, _ in
                guard decoration == nil else { return }
                var remaining = part
                while remaining.length > 0 {
                    let hit = text.range(of: term, options: [.caseInsensitive, .diacriticInsensitive], range: remaining)
                    guard hit.location != NSNotFound, hit.length > 0 else { break }
                    results.append(hit)
                    remaining = NSRange(location: NSMaxRange(hit), length: NSMaxRange(part) - NSMaxRange(hit))
                }
            }
        }
        matches = results
        index = reset ? 0 : min(index, max(0, results.count - 1))
        highlight()
    }

    func advance(_ direction: Int) {
        guard !matches.isEmpty else { return }
        index = (index + direction + matches.count) % matches.count
        highlight()
    }

    private func highlight() {
        guard let view, let layout = view.layoutManager else { return }
        layout.removeTemporaryAttribute(.backgroundColor, forCharacterRange: NSRange(location: 0, length: view.string.utf16.count))
        guard matches.indices.contains(index) else { return }
        let range = matches[index]
        layout.addTemporaryAttribute(.backgroundColor, value: NSColor(Palette.accent).withAlphaComponent(0.42), forCharacterRange: range)
        view.scrollRangeToVisible(range)
    }

    @discardableResult
    func copy(to pasteboard: NSPasteboard) -> Bool {
        guard let view else { return false }
        let text = view.copied(NSRange(location: 0, length: view.string.utf16.count))
        guard !text.isEmpty else { return false }
        pasteboard.clearContents()
        return pasteboard.setString(text, forType: .string)
    }
}

struct TranscriptTools: View {
    let finder: TranscriptFinder
    @State private var copied = false

    var body: some View {
        HStack(spacing: 2) {
            IconAction("Find in conversation", symbol: "magnifyingglass") { finder.open = true }
                .keyboardShortcut("f", modifiers: .command)
            IconAction(copied ? "Copied" : "Copy conversation", symbol: copied ? "checkmark" : "doc.on.doc") {
                copied = finder.copy(to: .general)
            }
            .task(id: copied) {
                guard copied else { return }
                try? await Task.sleep(for: .seconds(1.5))
                copied = false
            }
        }
    }
}

struct FindBar: View {
    let finder: TranscriptFinder
    @FocusState private var focused: Bool

    var body: some View {
        @Bindable var finder = finder
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass").foregroundStyle(Palette.secondary)
            TextField("Find in conversation", text: $finder.query)
                .textFieldStyle(.plain).focused($focused)
                .onSubmit { finder.advance(1) }
            if !finder.query.isEmpty {
                Text(finder.matches.isEmpty ? "No matches" : "\(finder.index + 1) of \(finder.matches.count)")
                    .font(Typeface.small).monospacedDigit().foregroundStyle(Palette.secondary)
            }
            Group {
                IconAction("Previous match", symbol: "chevron.up") { finder.advance(-1) }
                    .keyboardShortcut("g", modifiers: [.command, .shift])
                IconAction("Next match", symbol: "chevron.down") { finder.advance(1) }
                    .keyboardShortcut("g", modifiers: .command)
            }
            .disabled(finder.matches.isEmpty)
            Button("Done") { finder.close() }
                .buttonStyle(JarvisButtonStyle(.secondary, height: 28, compact: true))
                .keyboardShortcut(.cancelAction)
        }
        .padding(.horizontal, 12).frame(height: 44).card(radius: Radius.button).padding(.top, 12)
        .onAppear { focused = true }
    }
}
