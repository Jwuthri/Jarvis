import ImageIO
import JarvisCore
import SwiftUI

/// The Scope card: a round lens on what is under Jarvis's pointer (the job frame of the action, cropped
/// around it) with "Scope", a title and a line beside it, and the strip of the job's steps under them.
/// A click on a step, or on the lens, opens its whole picture with what the step was for. Once the job ended,
/// dragging along the strip moves the lens to the step under the finger. The compact
/// form (camera on, or a short column) keeps a smaller lens, the text and a bar of the steps.
public struct ScopeCard: View {
    let reading: ScopeReading
    let compact: Bool
    @State private var picked: Int?
    /// The number of the step whose picture is open.
    @State private var opened: OpenStep?

    public init(reading: ScopeReading, compact: Bool = false) {
        self.reading = reading
        self.compact = compact
    }

    /// The step the lens shows: the newest while the job runs; the one picked on the strip once it ended.
    private var shown: Int? {
        guard !reading.steps.isEmpty else { return nil }
        let last = reading.steps.count - 1
        return reading.phase == .done ? min(picked ?? last, last) : last
    }

    private var label: String {
        guard let shown else { return "Scope" }
        let number = reading.steps[shown].number
        return reading.phase == .done ? "Scope · step \(number) of \(reading.steps.last?.number ?? number)" : "Scope · step \(number)"
    }

    private var title: String {
        guard reading.phase == .done, let shown else { return reading.title }
        return reading.steps[shown].title
    }

    private var line: String {
        reading.phase == .done ? "\(reading.title). \(reading.line)" : reading.line
    }

    public var body: some View {
        let step = shown.map { reading.steps[$0] }
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 16) {
                ScopeLens(frame: step.flatMap(reading.frame(of:)), step: step, live: reading.phase == .working,
                          diameter: compact ? Metrics.compactLens : Metrics.lens)
                    .contentShape(Circle())
                    .onTapGesture { if let step { opened = OpenStep(number: step.number) } }
                    .help(step == nil ? "" : "Show this step large")
                VStack(alignment: .leading, spacing: 4) {
                    Text(label).sectionLabel()
                    Text(title).font(Typeface.cardTitle).tracking(-0.16).foregroundStyle(Palette.text).lineLimit(2)
                    Text(line).font(Typeface.body).foregroundStyle(Palette.secondary)
                        .lineLimit(compact ? 2 : 4).fixedSize(horizontal: false, vertical: true)
                    if compact && !reading.steps.isEmpty { StepBar(steps: reading.steps).padding(.top, 6) }
                }
                .accessibilityElement(children: .combine)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            if !compact { strip }
        }
        .padding(Metrics.cardPadding)
        .card(radius: Radius.card)
        .sheet(item: $opened) { open in StepPicture(reading: reading, number: open.number) }
    }

    @ViewBuilder private var strip: some View {
        if reading.steps.isEmpty {
            Text(reading.phase == .idle ? "No steps yet" : "No steps yet. Jarvis is looking first.")
                .font(Typeface.small).foregroundStyle(Palette.secondary)
                .padding(.horizontal, 12).frame(maxWidth: .infinity, minHeight: 34, alignment: .leading)
                .background(Palette.inset, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        } else {
            StepStrip(reading: reading, shown: shown ?? 0, pick: { picked = $0 }) { index in
                picked = index
                opened = OpenStep(number: reading.steps[index].number)
            }
        }
    }
}

struct OpenStep: Identifiable {
    let number: Int
    var id: Int { number }
}

/// One step large: the whole picture it was decided on with a ring where it acted, what the user had asked, what
/// the step did and what came of it. The arrows go to the steps beside it, also while the job goes on.
struct StepPicture: View {
    let reading: ScopeReading
    @State var number: Int
    @Environment(\.dismiss) private var dismiss

    static let size = CGSize(width: 960, height: 700)

    private var index: Int { reading.steps.firstIndex { $0.number >= number } ?? max(0, reading.steps.count - 1) }

    private func go(_ by: Int) {
        let next = index + by
        if reading.steps.indices.contains(next) { number = reading.steps[next].number }
    }

    static func result(_ step: ScopeStep) -> String {
        switch step.outcome {
        case "done": "Done"
        case "refused": "Stopped part-way by Jarvis's own checks"
        case "failed": "Failed: the mouse or keyboard could not be used"
        case let other?: other
        case nil: "Doing it now"
        }
    }

    var body: some View {
        if reading.steps.indices.contains(index) {
            let step = reading.steps[index]
            VStack(alignment: .leading, spacing: 16) {
                picture(step)
                HStack(alignment: .top, spacing: 24) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Step \(step.number)").sectionLabel()
                        Text(step.title).font(Typeface.caption).foregroundStyle(Palette.text).lineLimit(2)
                        if let asked = step.asked { line("You had said", "“\(asked)”") }
                        if let expected = step.expected { line("It expected", expected) }
                        line("Result", Self.result(step), color: ScopeColors.outcome(step.outcome))
                    }
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    HStack(spacing: 8) {
                        Button { go(-1) } label: { Image(systemName: "chevron.left") }
                            .keyboardShortcut(.leftArrow, modifiers: []).disabled(index == 0).accessibilityLabel("Step before")
                        Button { go(1) } label: { Image(systemName: "chevron.right") }
                            .keyboardShortcut(.rightArrow, modifiers: []).disabled(index == reading.steps.count - 1).accessibilityLabel("Next step")
                        Button("Close") { dismiss() }.keyboardShortcut(.cancelAction)
                    }
                    .buttonStyle(JarvisButtonStyle(.secondary, height: 30))
                }
            }
            .padding(24)
            .frame(width: Self.size.width, height: Self.size.height)
            .background(Palette.background)
        }
    }

    private func line(_ label: String, _ text: String, color: Color = Palette.text) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label).foregroundStyle(Palette.secondary).frame(width: 90, alignment: .leading)
            Text(text).foregroundStyle(color).lineLimit(2)
        }
        .font(Typeface.body)
    }

    @ViewBuilder private func picture(_ step: ScopeStep) -> some View {
        ZStack {
            Palette.inset
            if let frame = reading.frame(of: step), let image = FrameImages.image(frame, maxPixel: ScopeColors.lensPixels) {
                Image(decorative: image, scale: 1).resizable().aspectRatio(contentMode: .fit)
                    .overlay {
                        GeometryReader { geo in
                            Circle().stroke(ScopeColors.outcome(step.outcome), lineWidth: 3).frame(width: 34, height: 34)
                                .background(Circle().stroke(Color.black.opacity(0.5), lineWidth: 6))
                                .position(x: (step.x - frame.area.x) / frame.area.w * geo.size.width,
                                          y: (step.y - frame.area.y) / frame.area.h * geo.size.height)
                        }
                    }
            } else {
                Text("No picture was taken before this step.").font(Typeface.body).foregroundStyle(Palette.secondary)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .clipShape(RoundedRectangle(cornerRadius: Radius.insetCard, style: .continuous))
    }
}

/// The steps as small frames with the place of each action, a bar in the colour of its outcome and its
/// number and kind. At most `visible` cells; a click opens one, and once the job ended a drag across the strip
/// picks a step.
private struct StepStrip: View {
    let reading: ScopeReading
    let shown: Int
    let pick: (Int) -> Void
    let open: (Int) -> Void
    @State private var width: CGFloat = 1
    static let visible = 6
    static let slots = 4

    var body: some View {
        let count = reading.steps.count
        let start = reading.phase == .done
            ? min(max(0, shown - 2), max(0, count - Self.visible))
            : max(0, count - Self.visible)
        let indices = Array(start..<min(count, start + Self.visible))
        HStack(alignment: .top, spacing: 6) {
            ForEach(indices, id: \.self) { index in
                StepCell(step: reading.steps[index], frame: reading.frame(of: reading.steps[index]), selected: index == shown)
                    .contentShape(Rectangle())
                    .onTapGesture { open(index) }
                    .help(reading.steps[index].title)
            }
            // Room for the steps to come while there are few.
            ForEach(0..<max(0, Self.slots - indices.count), id: \.self) { _ in StepCell.empty }
        }
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
        .gesture(DragGesture(minimumDistance: 4).onChanged { drag in
            let fraction = min(max(drag.location.x / max(width, 1), 0), 0.999)
            pick(Int(fraction * Double(count)))
        }, including: reading.phase == .done ? .all : .subviews)
        .accessibilityElement()
        .accessibilityLabel("Steps")
        .accessibilityValue("Step \(shown + 1) of \(count): \(reading.steps[shown].title)")
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { open(shown) }
        .accessibilityAdjustableAction { direction in
            guard reading.phase == .done else { return }
            switch direction {
            case .increment: pick(min(shown + 1, count - 1))
            case .decrement: pick(max(shown - 1, 0))
            @unknown default: break
            }
        }
    }
}

private struct StepCell: View {
    let step: ScopeStep
    let frame: JobFrame?
    let selected: Bool

    static var empty: some View {
        VStack(spacing: 5) {
            RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Palette.inset).frame(height: 44).opacity(0.5)
            Capsule().fill(Palette.chip).frame(height: 3)
            Text(" ").font(.system(size: 10.5))
        }
        .frame(maxWidth: .infinity)
    }

    var body: some View {
        VStack(spacing: 5) {
            Thumbnail(frame: frame, step: step)
                .frame(height: 44).frame(maxWidth: .infinity)
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(selected ? Palette.text : Color.white.opacity(0.08), lineWidth: selected ? 2 : 1))
            Capsule().fill(ScopeColors.outcome(step.outcome)).frame(height: 3)
            Text("\(step.number) \(step.kind)").font(.system(size: 10.5, weight: selected ? .semibold : .regular))
                .foregroundStyle(selected ? Palette.text : Palette.secondary).lineLimit(1).minimumScaleFactor(0.8)
        }
        .frame(maxWidth: .infinity)
    }
}

/// A step's whole frame, decoded at thumbnail size and filling the cell, with a dot where it acted.
private struct Thumbnail: View {
    let frame: JobFrame?
    let step: ScopeStep

    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .topLeading) {
                Palette.inset
                if let frame, let image = FrameImages.image(frame, maxPixel: ScopeColors.thumbnailPixels) {
                    let size = geo.size
                    let scale = max(size.width / CGFloat(image.width), size.height / CGFloat(image.height))
                    let drawn = CGSize(width: CGFloat(image.width) * scale, height: CGFloat(image.height) * scale)
                    let inset = CGPoint(x: (drawn.width - size.width) / 2, y: (drawn.height - size.height) / 2)
                    Image(decorative: image, scale: 1).resizable().frame(width: drawn.width, height: drawn.height)
                        .offset(x: -inset.x, y: -inset.y)
                    Circle().fill(ScopeColors.outcome(step.outcome)).overlay(Circle().stroke(Color.black.opacity(0.7), lineWidth: 1.5))
                        .frame(width: 9, height: 9)
                        .position(x: (step.x - frame.area.x) / frame.area.w * drawn.width - inset.x,
                                  y: (step.y - frame.area.y) / frame.area.h * drawn.height - inset.y)
                }
            }
        }
    }
}

/// The lens: the frame around the action, a ring where it acts and, while the job runs, Jarvis's pointer.
struct ScopeLens: View {
    let frame: JobFrame?
    let step: ScopeStep?
    let live: Bool
    let diameter: CGFloat

    /// The width and height of the place shown in the lens, in screen points.
    static let span: Double = 200

    var body: some View {
        ZStack(alignment: .topLeading) {
            Circle().fill(Palette.scopeFace)
            if let step {
                if let frame, let crop = Self.crop(frame, step: step) {
                    Image(decorative: crop.image, scale: 1).resizable()
                        .frame(width: crop.rect.width * diameter, height: crop.rect.height * diameter)
                        .offset(x: crop.rect.minX * diameter, y: crop.rect.minY * diameter)
                }
                let color = live && step.outcome == nil ? Palette.accent : ScopeColors.outcome(step.outcome)
                Circle().stroke(color, lineWidth: 2.5).frame(width: diameter * 0.27, height: diameter * 0.27)
                    .position(x: diameter / 2, y: diameter / 2)
                if live {
                    Circle().stroke(Palette.accent.opacity(0.35), lineWidth: 1.5).frame(width: diameter * 0.5, height: diameter * 0.5)
                        .position(x: diameter / 2, y: diameter / 2)
                    Image(systemName: "cursorarrow").font(.system(size: diameter * 0.15)).foregroundStyle(Palette.text)
                        .shadow(color: Palette.orbDeep, radius: 1)
                        .position(x: diameter / 2 + diameter * 0.07, y: diameter / 2 + diameter * 0.08)
                }
            } else {
                // Idle, or no action yet: a crosshair.
                Circle().stroke(Color.white.opacity(0.07), lineWidth: 1).frame(width: diameter * 0.56, height: diameter * 0.56)
                    .position(x: diameter / 2, y: diameter / 2)
                Path { path in
                    let c = diameter / 2, inner = diameter * 0.22, outer = diameter * 0.34
                    for (dx, dy) in [(0.0, -1.0), (0.0, 1.0), (-1.0, 0.0), (1.0, 0.0)] {
                        path.move(to: CGPoint(x: c + dx * inner, y: c + dy * inner))
                        path.addLine(to: CGPoint(x: c + dx * outer, y: c + dy * outer))
                    }
                }
                .stroke(Color.white.opacity(0.12), lineWidth: 1.5)
            }
        }
        .frame(width: diameter, height: diameter)
        .clipShape(Circle())
        .overlay(Circle().strokeBorder(Color.white.opacity(0.1), lineWidth: 1))
        .accessibilityHidden(true)
    }

    /// The part of the frame around the step, and where it sits in the lens (in lens widths, 0...1); the
    /// action stays at the centre, so near an edge part of the lens stays empty.
    static func crop(_ frame: JobFrame, step: ScopeStep) -> (image: CGImage, rect: CGRect)? {
        guard frame.area.w > 0, frame.area.h > 0, let image = FrameImages.image(frame, maxPixel: ScopeColors.lensPixels) else { return nil }
        let sx = Double(image.width) / frame.area.w, sy = Double(image.height) / frame.area.h
        let want = CGRect(x: (step.x - frame.area.x - span / 2) * sx, y: (step.y - frame.area.y - span / 2) * sy, width: span * sx, height: span * sy)
        let have = want.intersection(CGRect(x: 0, y: 0, width: image.width, height: image.height)).integral
        guard !have.isNull, have.width >= 1, have.height >= 1, let cropped = image.cropping(to: have) else { return nil }
        let rect = CGRect(x: (have.minX - want.minX) / want.width, y: (have.minY - want.minY) / want.height,
                          width: have.width / want.width, height: have.height / want.height)
        return (cropped, rect)
    }
}

/// The compact form's bar: one segment per step (the newest ones), in the colour of its outcome.
private struct StepBar: View {
    let steps: [ScopeStep]
    static let segments = 24

    var body: some View {
        HStack(spacing: 3) {
            ForEach(Array(steps.suffix(Self.segments).enumerated()), id: \.offset) { _, step in
                Capsule().fill(ScopeColors.outcome(step.outcome)).frame(height: 4)
            }
        }
        .accessibilityHidden(true)
    }
}

enum ScopeColors {
    /// The lens crops from frames decoded at most this size; the strip's cells from these thumbnails.
    static let lensPixels = 1600
    static let thumbnailPixels = 160

    static func outcome(_ outcome: String?) -> Color {
        switch outcome {
        case "done": Palette.done
        case "refused": Palette.role("control")
        case "failed": Palette.stop
        default: Palette.accent
        }
    }
}

/// Decoded job frames, by frame and size, in an NSCache the system can empty; the JPEG bytes stay in the
/// model only. Thumbnails are decoded at thumbnail size, never whole.
@MainActor
enum FrameImages {
    static let cache: NSCache<NSString, CGImage> = {
        let cache = NSCache<NSString, CGImage>()
        cache.totalCostLimit = 24 << 20
        return cache
    }()

    static func image(_ frame: JobFrame, maxPixel: Int) -> CGImage? {
        let key = "\(frame.jobId)#\(frame.step)#\(maxPixel)" as NSString
        if let hit = cache.object(forKey: key) { return hit }
        guard let source = CGImageSourceCreateWithData(frame.data as CFData, nil) else { return nil }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceThumbnailMaxPixelSize: maxPixel,
            kCGImageSourceCreateThumbnailWithTransform: true, kCGImageSourceShouldCacheImmediately: true,
        ]
        guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return nil }
        cache.setObject(image, forKey: key, cost: image.bytesPerRow * image.height)
        return image
    }
}
