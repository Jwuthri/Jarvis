import JarvisCore
import SwiftUI

/// The cost meter: a segmented ring for today's share of the day cap, and a row per cap.
public struct MeterView: View {
    let reading: MeterReading

    public init(reading: MeterReading) { self.reading = reading }

    public var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 16) {
                ZStack {
                    SegmentRing(fraction: reading.today.fraction, over: reading.level == .over)
                    Text(reading.percentText).font(reading.today.fraction == nil ? Typeface.label : Font.system(size: 15, weight: .bold))
                        .monospacedDigit().foregroundStyle(Palette.text)
                }
                .frame(width: 72, height: 72)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(reading.accessibilityLabel)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Today").font(Typeface.cardTitle).tracking(-0.16).foregroundStyle(Palette.text)
                    Text(reading.today.text).font(Typeface.body).monospacedDigit().foregroundStyle(Palette.secondary)
                }
            }
            VStack(spacing: 10) {
                MeterRowView(row: reading.today, over: reading.level == .over)
                MeterRowView(row: reading.hour, over: reading.level == .over)
            }
            .padding(14)
            .card(radius: Radius.insetCard, fill: Palette.inset)
        }
    }
}

private struct MeterRowView: View {
    let row: MeterRow
    let over: Bool

    var body: some View {
        HStack(spacing: 10) {
            Text(row.title).font(Typeface.body).foregroundStyle(Palette.text).frame(maxWidth: .infinity, alignment: .leading)
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Palette.meterEmpty)
                    if let fraction = row.fraction {
                        Capsule().fill(over && fraction >= 1 ? Palette.stop : Palette.accent).frame(width: geo.size.width * min(1, fraction))
                    }
                }
            }
            .frame(width: 90, height: 5)
            Text(row.text).font(Typeface.small).monospacedDigit().foregroundStyle(Palette.secondary).lineLimit(1)
                .frame(minWidth: 112, alignment: .trailing)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(row.title): \(row.text)")
    }
}

/// A ring of segments; the lit ones are the share spent.
struct SegmentRing: View {
    let fraction: Double?
    let over: Bool

    var body: some View {
        Canvas { context, size in
            let side = min(size.width, size.height)
            let width = side * 0.16
            let radius = side / 2 - width / 2
            let center = CGPoint(x: size.width / 2, y: size.height / 2)
            let lit = Meter.litSegments(fraction)
            let step = 360.0 / Double(Meter.segments)
            for index in 0..<Meter.segments {
                let start = Angle.degrees(-90 + Double(index) * step)
                var path = Path()
                path.addArc(center: center, radius: radius, startAngle: start, endAngle: start + .degrees(step * 0.66), clockwise: false)
                let color = index < lit ? (over ? Palette.stop : Palette.accent) : Palette.meterEmpty
                context.stroke(path, with: .color(color), lineWidth: width)
            }
        }
    }
}

/// While a control job runs: a dial with a slow sweep and one contact where Jarvis's own pointer is
/// inside the target window. It shows only what the brain reported.
public struct ScopeView: View {
    let reading: ScopeReading
    var compact = false
    @Environment(\.jarvisAnimates) private var animates

    public init(reading: ScopeReading, compact: Bool = false) {
        self.reading = reading
        self.compact = compact
    }

    public var body: some View {
        let layout = compact ? AnyLayout(VStackLayout(alignment: .leading, spacing: 10)) : AnyLayout(HStackLayout(spacing: 18))
        layout {
            Group {
                if animates {
                    TimelineView(.animation(minimumInterval: 1 / 30)) { context in
                        Dial(contact: reading.contact, sweep: context.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 4) / 4)
                    }
                } else {
                    Dial(contact: reading.contact, sweep: nil)
                }
            }
            .frame(width: compact ? 96 : 132, height: compact ? 96 : 132)
            .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                if !compact { Text("Scope").sectionLabel() }
                Text(reading.title).font(compact ? Typeface.bodyStrong : Typeface.cardTitle).tracking(compact ? 0 : -0.16).foregroundStyle(Palette.text)
                Text(reading.line).font(compact ? Typeface.small : Typeface.body).foregroundStyle(Palette.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .accessibilityElement(children: .combine)
        }
    }
}

private struct Dial: View {
    let contact: CGPoint?
    /// The sweep's turn, 0...1, or nil when it stands still.
    let sweep: Double?

    var body: some View {
        GeometryReader { geo in
            let side = min(geo.size.width, geo.size.height)
            let radius = side / 2
            ZStack {
                Circle().fill(Palette.scopeFace)
                ForEach(1..<4) { ring in
                    Circle().stroke(Palette.accent.opacity(0.22), lineWidth: 1).frame(width: side * Double(ring) / 3, height: side * Double(ring) / 3)
                }
                Rectangle().fill(Palette.accent.opacity(0.22)).frame(width: 1, height: side)
                Rectangle().fill(Palette.accent.opacity(0.22)).frame(width: side, height: 1)
                // The target window, as the square the contacts are placed in.
                RoundedRectangle(cornerRadius: 3).stroke(Palette.accent.opacity(0.3), style: StrokeStyle(lineWidth: 1, dash: [3, 3]))
                    .frame(width: side * ScopeReading.inscribed, height: side * ScopeReading.inscribed)
                if let sweep {
                    Circle().fill(AngularGradient(
                        stops: [.init(color: Palette.accent.opacity(0), location: 0), .init(color: Palette.accent.opacity(0), location: 0.79), .init(color: Palette.accent.opacity(0.5), location: 0.997), .init(color: Palette.accent.opacity(0), location: 1)],
                        center: .center
                    ))
                    .rotationEffect(.degrees(sweep * 360))
                }
                if let contact {
                    Circle().fill(Color(hex: 0xD8EEFF)).frame(width: 8, height: 8)
                        .background(Circle().fill(Palette.accent.opacity(0.25)).frame(width: 18, height: 18))
                        .shadow(color: Palette.accent.opacity(0.7), radius: 7)
                        .offset(x: contact.x * radius, y: contact.y * radius)
                }
            }
            .frame(width: side, height: side)
            .clipShape(Circle())
            .overlay(Circle().strokeBorder(Palette.accent.opacity(0.35), lineWidth: 1))
        }
    }
}
