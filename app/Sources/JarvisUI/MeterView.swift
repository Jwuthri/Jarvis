import JarvisCore
import SwiftUI

/// The cost meter: a segmented ring for today's share of the day cap, coloured by the role that spent it
/// when the brain splits it, a legend row per role, and a row per cap.
public struct MeterView: View {
    let reading: MeterReading

    public init(reading: MeterReading) { self.reading = reading }

    public var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 16) {
                ZStack {
                    SegmentRing(lit: Self.ringColors(reading))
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
            if !reading.slices.isEmpty {
                VStack(spacing: 7) {
                    ForEach(reading.slices, id: \.role) { slice in
                        HStack(spacing: 8) {
                            RoundedRectangle(cornerRadius: 2).fill(Palette.role(slice.role)).frame(width: 10, height: 10)
                            Text(slice.title).font(Typeface.body).foregroundStyle(Palette.text).frame(maxWidth: .infinity, alignment: .leading)
                            Text(slice.text).font(Typeface.small).monospacedDigit().foregroundStyle(Palette.secondary)
                        }
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel("\(slice.title): \(slice.text) today")
                    }
                }
                .padding(.horizontal, 4)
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

extension MeterView {
    /// The colour of each lit segment: the roles' runs in order, or one colour without a split; red
    /// past the cap.
    static func ringColors(_ reading: MeterReading) -> [Color] {
        let lit = Meter.litSegments(reading.today.fraction)
        if reading.level == .over { return Array(repeating: Palette.stop, count: lit) }
        if reading.slices.isEmpty { return Array(repeating: Palette.accent, count: lit) }
        return reading.slices.flatMap { Array(repeating: Palette.role($0.role), count: $0.segments) }
    }
}

/// A ring of segments; the lit ones, from the top clockwise, are the share spent.
struct SegmentRing: View {
    /// One colour per lit segment.
    let lit: [Color]

    var body: some View {
        Canvas { context, size in
            let side = min(size.width, size.height)
            let width = side * 0.16
            let radius = side / 2 - width / 2
            let center = CGPoint(x: size.width / 2, y: size.height / 2)
            let step = 360.0 / Double(Meter.segments)
            for index in 0..<Meter.segments {
                let start = Angle.degrees(-90 + Double(index) * step)
                var path = Path()
                path.addArc(center: center, radius: radius, startAngle: start, endAngle: start + .degrees(step * 0.66), clockwise: false)
                let color = index < lit.count ? lit[index] : Palette.meterEmpty
                context.stroke(path, with: .color(color), lineWidth: width)
            }
        }
    }
}
