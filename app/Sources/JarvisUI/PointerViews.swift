import SwiftUI

/// Jarvis's own pointer: a small orb-blue arrow with the brain's label in a pill beside it.
public struct PointerView: View {
    let text: String
    let problem: Bool

    public init(text: String, problem: Bool) {
        self.text = text
        self.problem = problem
    }

    public var body: some View {
        HStack(alignment: .top, spacing: 2) {
            PointerArrow()
                .fill(LinearGradient(colors: [Palette.orbHighlight, Palette.orbDeep], startPoint: .topLeading, endPoint: .bottomTrailing))
                .overlay(PointerArrow().stroke(Palette.text, lineWidth: 1.2))
                .frame(width: 14, height: 21)
                .shadow(color: Palette.orbDeep.opacity(0.6), radius: 4)
            if !text.isEmpty {
                Text(text).font(Typeface.keycap).foregroundStyle(problem ? Palette.text : Palette.accent).lineLimit(1)
                    .padding(.horizontal, 8).padding(.vertical, 3)
                    .background(problem ? Palette.stop : Palette.surface, in: Capsule())
                    .overlay(Capsule().strokeBorder(problem ? Color.clear : Palette.accent.opacity(0.45), lineWidth: 1))
                    .padding(.top, 14)
            }
        }
        .padding(2)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }
}

/// An arrow with its tip at the top-left corner, shaped like a pointer but drawn in Jarvis's colour.
struct PointerArrow: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path()
        path.move(to: CGPoint(x: rect.minX, y: rect.minY))
        path.addLine(to: CGPoint(x: rect.minX, y: rect.maxY))
        path.addLine(to: CGPoint(x: rect.minX + rect.width * 0.32, y: rect.minY + rect.height * 0.72))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.minY + rect.height * 0.72))
        path.closeSubpath()
        return path
    }
}

/// The outline of the window a background job works in.
public struct WindowOutline: View {
    public init() {}

    public var body: some View {
        RoundedRectangle(cornerRadius: 12, style: .continuous)
            .stroke(Palette.accent, style: StrokeStyle(lineWidth: 2, dash: [8, 5]))
            .padding(1)
    }
}
