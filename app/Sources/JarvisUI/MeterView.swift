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
