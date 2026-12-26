import AppKit
import JarvisCore
import SwiftUI

/// The lines of the conversation as one text, so a drag selects as many of them as the user wants.
/// SwiftUI's own selection stops at the end of each Text.
struct TranscriptText: NSViewRepresentable {
    let lines: [TranscriptLine]
    let finder: TranscriptFinder
    var selecting: Binding<Bool>?
    var preview: (ChatPreview) -> Void = { _ in }

    func makeNSView(context: Context) -> TranscriptTextView { TranscriptTextView.make() }

    func updateNSView(_ view: TranscriptTextView, context: Context) {
        view.onSelect = { [selecting] now in if selecting?.wrappedValue != now { selecting?.wrappedValue = now } }
        finder.view = view
        view.preview = preview
        if view.show(lines), finder.open {
            DispatchQueue.main.async { finder.refresh() }
        }
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: TranscriptTextView, context: Context) -> CGSize? {
        let width = min(proposal.width ?? 680, 760)
        guard width > 0, width.isFinite else { return nil }
        return CGSize(width: width, height: nsView.height(width: width))
    }
}

final class TranscriptTextView: NSTextView, NSTextViewDelegate {
    var preview: (ChatPreview) -> Void = { _ in }
    static let lineID = NSAttributedString.Key("jarvis.line")
    static let decoration = NSAttributedString.Key("jarvis.decoration")
    var onSelect: (Bool) -> Void = { _ in }
    private(set) var layoutCount = 0
    private var lines: [TranscriptLine] = []
    // UTF-16 offsets of the displayed lines. A streaming update should only typeset the tail.
    private var starts: [Int] = []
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
        view.delegate = view
        view.linkTextAttributes = [.foregroundColor: NSColor(Palette.accent), .cursor: NSCursor.pointingHand]
        view.isEditable = false
        view.isSelectable = true
        view.drawsBackground = false
        view.textContainerInset = .zero
        view.isVerticallyResizable = false
        view.setAccessibilityLabel("Conversation")
        return view
    }

    private var storage: NSTextStorage?

    private func openImage(at index: Int) {
        guard let storage, index >= 0, index < storage.length,
              let id = storage.attribute(Self.lineID, at: index, effectiveRange: nil) as? String,
              let line = lines.first(where: { $0.id == id }), let data = line.image else { return }
        preview(ChatPreview(data: data, screenshot: line.role == .model ? line.text : nil))
    }

    func textView(_ textView: NSTextView, clickedOnLink link: Any, at charIndex: Int) -> Bool {
        openImage(at: charIndex)
        return true
    }

    func textView(_ textView: NSTextView, clickedOn cell: any NSTextAttachmentCellProtocol, in cellFrame: NSRect, at charIndex: Int) {
        openImage(at: charIndex)
    }

    /// Shows ``new``, replacing only from the first line that changed, so a selection above it stays.
    @discardableResult func show(_ incoming: [TranscriptLine]) -> Bool {
        // Keep the actual turns in the model. A reply cut before its first word has nothing to display
        // or copy. An unfinished spoken fragment sometimes arrives as several consecutive final turns.
        var new: [TranscriptLine] = []
        for line in incoming {
            if line.cut && line.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { continue }
            if line.role == .user, line.final, let last = new.last, last.role == .user, last.final,
               line.text == last.text, line.text.last?.isLetter == true,
               (2...4).contains(line.text.split(whereSeparator: \.isWhitespace).count) { continue }
            new.append(line)
        }
        guard new != lines, let storage else { return false }
        let same = zip(lines, new).prefix { $0 == $1 }.count
        // The rolling transcript can drop old lines. Follow a selection with its turn, never onto
        // unrelated words that happen to be at the same offsets.
        let selected = selectedRange()
        let anchor = selected.length > 0 ? starts.lastIndex(where: { $0 <= selected.location }) : nil
        let offset = anchor.map { selected.location - starts[$0] }
        let original = selected.length > 0 ? (storage.string as NSString).substring(with: selected) : nil
        // A line's paragraph ends with the break before the next one, so the last line that stays is written again too.
        let keep = max(0, min(same, lines.count - 1, new.count - 1))
        let start = starts.isEmpty ? 0 : starts[keep]
        starts.removeLast(starts.count - keep)
        let added = NSMutableAttributedString()
        for (index, line) in new.enumerated().dropFirst(keep) {
            starts.append(start + added.length)
            added.append(Self.text(line, last: index == new.count - 1))
        }
        storage.replaceCharacters(in: NSRange(location: start, length: storage.length - start), with: added)
        if let anchor, let offset, let original {
            var range = NSRange(location: 0, length: 0)
            if let index = new.firstIndex(where: { $0.id == lines[anchor].id }) {
                let moved = NSRange(location: starts[index] + offset, length: selected.length)
                if NSMaxRange(moved) <= storage.length, (storage.string as NSString).substring(with: moved) == original {
                    range = moved
                }
            }
            setSelectedRange(range)
        }
        lines = new
        heights = [:]
        needsLayout = true
        return true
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

    override func layout() {
        fit(frame.width)
        super.layout()
        layoutCount += 1
    }

    // MARK: Copy

    /// What a copy of ``range`` holds: part of one line as it is; more lines, each with who said it.
    func copied(_ range: NSRange) -> String {
        guard let storage, range.length > 0 else { return "" }
        var parts: [(TranscriptLine, String)] = []
        storage.enumerateAttribute(Self.lineID, in: range) { id, part, _ in
            guard let line = self.lines.first(where: { $0.id == id as? String }) else { return }
            var text = ""
            storage.enumerateAttribute(Self.decoration, in: part) { decoration, piece, _ in
                if decoration == nil { text += (storage.string as NSString).substring(with: piece) }
            }
            text = text.trimmingCharacters(in: .newlines).replacingOccurrences(of: "\u{2028}", with: "\n")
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
        paragraph.paragraphSpacing = 24
        paragraph.lineSpacing = 4
        var look: [NSAttributedString.Key: Any] = [lineID: line.id, .paragraphStyle: paragraph]
        let secondary = NSColor(Palette.secondary)
        let result = NSMutableAttributedString()
        func add(_ text: String, _ more: [NSAttributedString.Key: Any] = [:]) {
            result.append(NSAttributedString(string: text, attributes: look.merging(more) { $1 }))
        }
        // A break inside a line keeps its paragraph together (U+2028), so only turns get paragraph spacing.
        let said = line.text.replacingOccurrences(of: "\n", with: "\u{2028}")
        if line.role != .system {
            let assistant = line.role == .model
            add(assistant ? "Jarvis\u{2028}" : "You\u{2028}", [
                decoration: true, .font: NSFont.systemFont(ofSize: 13, weight: .semibold),
                .foregroundColor: assistant ? NSColor(Palette.accent) : secondary,
            ])
        }
        switch line.role {
        case .user, .typed:
            look[.font] = NSFont.systemFont(ofSize: 16)
            look[.foregroundColor] = NSColor(Palette.text).withAlphaComponent(line.final ? 0.88 : 0.65)
            add(line.noWords ? "(no words heard)" : said)
            if line.role == .typed { add("  typed", [.font: NSFont.systemFont(ofSize: 11), .foregroundColor: secondary, decoration: true]) }
        case .model:
            look[.font] = NSFont.systemFont(ofSize: 18, weight: .medium)
            look[.kern] = -0.15
            look[.foregroundColor] = NSColor(Palette.text).withAlphaComponent(line.speaking ? 0.8 : 1)
            add(said)
            if line.cut { add(" (interrupted)", [.foregroundColor: secondary]) }
        case .system:
            look[.font] = NSFont.systemFont(ofSize: 13)
            look[.foregroundColor] = secondary
            add(said)
        }
        if let data = line.image, let image = ChatPictures.thumbnail(data, side: 780) {
            let ratio = min(360 / CGFloat(image.width), 210 / CGFloat(image.height))
            let size = NSSize(width: CGFloat(image.width) * ratio, height: CGFloat(image.height) * ratio)
            let attachment = NSTextAttachment()
            attachment.attachmentCell = NSTextAttachmentCell(imageCell: NSImage(cgImage: image, size: size))
            look[decoration] = true
            look[.font] = NSFont.systemFont(ofSize: 13, weight: .medium)
            let link = URL(string: "jarvis:picture")!
            add("\u{2028}")
            add("\u{fffc}", [.attachment: attachment, .link: link])
            add("\u{2028}")
            add("View image ↗", [.link: link, .foregroundColor: NSColor(Palette.accent)])
        }
        if !last { add("\n") }
        return result
    }
}
