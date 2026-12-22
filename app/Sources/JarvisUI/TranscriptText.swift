import AppKit
import JarvisCore
import SwiftUI

/// The lines of the conversation as one text, so a drag selects as many of them as the user wants.
/// SwiftUI's own selection stops at the end of each Text.
struct TranscriptText: NSViewRepresentable {
    let lines: [TranscriptLine]
    /// Where each line starts, from the top, for the notes beside them.
    var tops: Binding<[String: CGFloat]>?
    var selecting: Binding<Bool>?

    func makeNSView(context: Context) -> TranscriptTextView { TranscriptTextView.make() }

    func updateNSView(_ view: TranscriptTextView, context: Context) {
        view.onSelect = { [selecting] now in if selecting?.wrappedValue != now { selecting?.wrappedValue = now } }
        view.onTops = { [tops] now in if let tops, tops.wrappedValue != now { tops.wrappedValue = now } }
        view.show(lines)
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: TranscriptTextView, context: Context) -> CGSize? {
        let width = min(proposal.width ?? 640, 640)
        guard width > 0, width.isFinite else { return nil }
        return CGSize(width: width, height: nsView.height(width: width))
    }
}

final class TranscriptTextView: NSTextView {
    static let lineID = NSAttributedString.Key("jarvis.line")
    static let dash = NSAttributedString.Key("jarvis.dash")
    var onSelect: (Bool) -> Void = { _ in }
    var onTops: ([String: CGFloat]) -> Void = { _ in }
    /// How often the tops were read: the test that the layout comes to rest counts it.
    private(set) var told = 0
    private var lines: [TranscriptLine] = []
    /// The heights measured for the text shown now, by width: SwiftUI asks for several widths in every pass.
    private var heights: [CGFloat: CGFloat] = [:]

    static func make() -> TranscriptTextView {
        let container = NSTextContainer(size: NSSize(width: 640, height: CGFloat.greatestFiniteMagnitude))
        container.lineFragmentPadding = 0
        let layout = NSLayoutManager()
        layout.addTextContainer(container)
        let storage = NSTextStorage()
        storage.addLayoutManager(layout)
        // The view keeps its container, which keeps the rest only weakly: TextKit 1 needs the storage held.
        let view = TranscriptTextView(frame: .zero, textContainer: container)
        view.storage = storage
        view.isEditable = false
        view.isSelectable = true
        view.drawsBackground = false
        view.textContainerInset = .zero
        view.isVerticallyResizable = false
        view.setAccessibilityLabel("Conversation")
        return view
    }

    private var storage: NSTextStorage?

    /// Shows ``new``, replacing only from the first line that changed, so a selection above it stays.
    func show(_ new: [TranscriptLine]) {
        guard new != lines, let storage else { return }
        let same = zip(lines, new).prefix { $0 == $1 }.count
        // A line's paragraph ends with the break before the next one, so the last line that stays is written again too.
        let keep = max(0, min(same, lines.count - 1, new.count - 1))
        var start = 0
        for line in lines.prefix(keep) { start += Self.text(line, last: false).length }
        let added = NSMutableAttributedString()
        for (index, line) in new.enumerated().dropFirst(keep) { added.append(Self.text(line, last: index == new.count - 1)) }
        let selected = selectedRange()
        storage.replaceCharacters(in: NSRange(location: start, length: storage.length - start), with: added)
        if selected.length > 0, NSMaxRange(selected) <= storage.length { setSelectedRange(selected) }
        lines = new
        heights = [:]
        needsLayout = true
    }

    func height(width: CGFloat) -> CGFloat {
        if let known = heights[width] { return known }
        guard let textContainer, let layoutManager else { return 0 }
        let shown = textContainer.size.width
        fit(width)
        layoutManager.ensureLayout(for: textContainer)
        let height = ceil(layoutManager.usedRect(for: textContainer).height)
        heights[width] = height
        if frame.width > 0 { fit(shown) }
        return height
    }

    private func fit(_ width: CGFloat) {
        guard let textContainer, textContainer.size.width != width else { return }
        textContainer.size = NSSize(width: width, height: .greatestFiniteMagnitude)
    }

    /// Only here, at the width the text is shown at, are the tops told: told while SwiftUI measures, those of one
    /// width and then of another laid out the board again without end.
    override func layout() {
        fit(frame.width)
        super.layout()
        let now = tops()
        DispatchQueue.main.async { [weak self] in self?.onTops(now) }
    }

    func tops() -> [String: CGFloat] {
        told += 1
        guard let storage, let layoutManager, let textContainer else { return [:] }
        var tops: [String: CGFloat] = [:]
        storage.enumerateAttribute(Self.lineID, in: NSRange(location: 0, length: storage.length)) { id, range, _ in
            guard let id = id as? String else { return }
            let glyphs = layoutManager.glyphRange(forCharacterRange: NSRange(location: range.location, length: 1), actualCharacterRange: nil)
            tops[id] = layoutManager.boundingRect(forGlyphRange: glyphs, in: textContainer).minY.rounded()
        }
        return tops
    }

    // MARK: Copy

    /// What a copy of ``range`` holds: part of one line as it is; more lines, each with who said it.
    func copied(_ range: NSRange) -> String {
        guard let storage, range.length > 0 else { return "" }
        var parts: [(TranscriptLine, String)] = []
        storage.enumerateAttribute(Self.lineID, in: range) { id, part, _ in
            guard let line = self.lines.first(where: { $0.id == id as? String }) else { return }
            var text = ""
            storage.enumerateAttribute(Self.dash, in: part) { dash, piece, _ in
                if dash == nil { text += (storage.string as NSString).substring(with: piece) }
            }
            text = text.trimmingCharacters(in: .newlines)
            if !text.isEmpty { parts.append((line, text)) }
        }
        guard parts.count > 1 else { return parts.first?.1 ?? "" }
        return parts.map { line, text in
            switch line.role {
            case .user, .typed: "You: \(text)"
            case .model: "Jarvis: \(text)"
            case .system: text
            }
        }.joined(separator: "\n\n")
    }

    override var writablePasteboardTypes: [NSPasteboard.PasteboardType] { [.string] }

    override func writeSelection(to pasteboard: NSPasteboard, type: NSPasteboard.PasteboardType) -> Bool {
        type == .string && pasteboard.setString(copied(selectedRange()), forType: .string)
    }

    override func setSelectedRanges(_ ranges: [NSValue], affinity: NSSelectionAffinity, stillSelecting: Bool) {
        super.setSelectedRanges(ranges, affinity: affinity, stillSelecting: stillSelecting)
        onSelect(selectedRange().length > 0)
    }

    // MARK: Looks

    private static func text(_ line: TranscriptLine, last: Bool) -> NSAttributedString {
        let paragraph = NSMutableParagraphStyle()
        paragraph.paragraphSpacing = 22
        var look: [NSAttributedString.Key: Any] = [lineID: line.id, .paragraphStyle: paragraph]
        let secondary = NSColor(Palette.secondary)
        let result = NSMutableAttributedString()
        func add(_ text: String, _ more: [NSAttributedString.Key: Any] = [:]) {
            result.append(NSAttributedString(string: text, attributes: look.merging(more) { $1 }))
        }
        // A break inside a line keeps its paragraph together (U+2028), so only lines are 22 points apart.
        let said = line.text.replacingOccurrences(of: "\n", with: "\u{2028}")
        switch line.role {
        case .user, .typed:
            paragraph.headIndent = 22
            paragraph.tabStops = [NSTextTab(textAlignment: .left, location: 22)]
            look[.font] = NSFont.systemFont(ofSize: 14)
            look[.foregroundColor] = secondary.withAlphaComponent(line.final ? 1 : 0.7)
            add("—\t", [dash: true])
            add(line.noWords ? "(no words heard)" : said)
            if line.role == .typed { add("  typed", [.font: NSFont.systemFont(ofSize: 11, weight: .semibold), dash: true]) }
        case .model:
            paragraph.lineSpacing = 3
            look[.font] = NSFont.systemFont(ofSize: 22, weight: .semibold)
            look[.kern] = -0.33
            look[.foregroundColor] = NSColor(Palette.text).withAlphaComponent(line.speaking ? 0.75 : 1)
            add(said)
            if line.cut { add(said.isEmpty ? "(interrupted)" : " (interrupted)", [.foregroundColor: secondary]) }
        case .system:
            look[.font] = NSFont.systemFont(ofSize: 12)
            look[.foregroundColor] = secondary
            add(said)
        }
        if !last { add("\n") }
        return result
    }
}

/// The notes of the margin, each beside its line, or under the note before it when that one is longer.
struct MarginNotes: Layout {
    let tops: [CGFloat]
    private let gap: CGFloat = 14

    private func places(_ subviews: Subviews, width: CGFloat?) -> [(y: CGFloat, height: CGFloat)] {
        var bottom: CGFloat = 0
        return subviews.enumerated().map { index, view in
            let height = view.sizeThatFits(ProposedViewSize(width: width, height: nil)).height
            let y = max(index < tops.count ? tops[index] : 0, bottom)
            bottom = y + height + gap
            return (y, height)
        }
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let last = places(subviews, width: proposal.width).last
        return CGSize(width: proposal.width ?? 220, height: last.map { $0.y + $0.height } ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (view, place) in zip(subviews, places(subviews, width: bounds.width)) {
            view.place(at: CGPoint(x: bounds.minX, y: bounds.minY + place.y), proposal: ProposedViewSize(width: bounds.width, height: place.height))
        }
    }
}
