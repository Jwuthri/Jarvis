import JarvisCore
import SwiftUI

/// The board's meter card: a 72 pt segmented ring with today's share of the day cap, "Today" and its
/// amount beside it, and an inset card with one row per role (or, from a brain that sends no split, the
/// Today and This hour rows).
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
                .frame(width: Metrics.meterRing, height: Metrics.meterRing)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(reading.accessibilityLabel)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Today").font(Typeface.cardTitle).tracking(-0.16).foregroundStyle(Palette.text)
                    Text(reading.today.text).font(Typeface.body).monospacedDigit().foregroundStyle(Palette.secondary)
                }
            }
            VStack(spacing: 10) {
                if let roles = reading.roles {
                    ForEach(roles, id: \.key) { RoleRow(role: $0) }
                } else {
                    MeterRowView(row: reading.today, over: reading.level == .over)
                    MeterRowView(row: reading.hour, over: reading.level == .over)
                }
            }
            .padding(14)
            .card(radius: Radius.insetCard, fill: Palette.inset)
        }
        .padding(Metrics.cardPadding)
        .card(radius: Radius.card)
    }

    /// The colour of each lit segment: the rows' runs in order, or one colour without a split; red past
    /// the cap.
    static func ringColors(_ reading: MeterReading) -> [Color] {
        let lit = Meter.litSegments(reading.today.fraction)
        if reading.level == .over { return Array(repeating: Palette.stop, count: lit) }
        guard let roles = reading.roles else { return Array(repeating: Palette.accent, count: lit) }
        return roles.flatMap { Array(repeating: Palette.role($0.key), count: $0.segments) }
    }
}

/// One role: its colour, its name, a bar of its share of today, its amount.
private struct RoleRow: View {
    let role: MeterRole

    var body: some View {
        HStack(spacing: 10) {
            RoundedRectangle(cornerRadius: 3).fill(Palette.role(role.key)).frame(width: 10, height: 10)
            Text(role.title).font(Typeface.body).foregroundStyle(Palette.text).frame(maxWidth: .infinity, alignment: .leading)
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    RoundedRectangle(cornerRadius: 3).fill(Palette.meterEmpty)
                    Rectangle().fill(Palette.role(role.key)).frame(width: geo.size.width * role.share)
                }
                .clipShape(RoundedRectangle(cornerRadius: 3))
            }
            .frame(width: 90, height: 5)
            Text(role.text).font(Typeface.body).monospacedDigit().foregroundStyle(Palette.text).lineLimit(1)
                .frame(minWidth: 44, alignment: .trailing)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(role.title): \(role.text) today")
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

/// A ring of 48 segments, each lit over two thirds of its step; the lit ones, from the top clockwise,
/// are the share spent.
struct SegmentRing: View {
    /// One colour per lit segment.
    let lit: [Color]

    var body: some View {
        Canvas { context, size in
            let side = min(size.width, size.height)
            // The board's ring: from 66 % of the radius to the edge.
            let width = side / 2 * 0.34
            let radius = side / 2 - width / 2
            let center = CGPoint(x: size.width / 2, y: size.height / 2)
            let step = 360.0 / Double(Meter.segments)
            for index in 0..<Meter.segments {
                let start = Angle.degrees(-90 + Double(index) * step)
                var path = Path()
                path.addArc(center: center, radius: radius, startAngle: start, endAngle: start + .degrees(step * 2 / 3), clockwise: false)
                let color = index < lit.count ? lit[index] : Palette.meterEmpty
                context.stroke(path, with: .color(color), lineWidth: width)
            }
        }
    }
}
