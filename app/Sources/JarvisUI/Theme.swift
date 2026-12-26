import SwiftUI

// The design tokens: every colour, radius, size and type style of the app. Dark only; the app forces
// the dark appearance for all its windows.

public enum Palette {
    public static let background = Color(hex: 0x0B0D14)
    public static let surface = Color(hex: 0x161A25)
    public static let inset = Color(hex: 0x10131C)
    public static let raised = Color(hex: 0x303747)
    public static let chip = Color(hex: 0x232937)
    public static let hairline = Color.white.opacity(0.09)
    public static let sidebar = Color(hex: 0x10131C)
    public static let boundary = Color.white.opacity(0.14)
    public static let warning = Color(hex: 0xFF8791)
    public static let text = Color(hex: 0xF3F6FF)
    public static let secondary = Color(hex: 0xA0AABD)
    public static let accent = Color(hex: 0x9DBAFF)
    public static let orbDeep = Color(hex: 0x2852F5)
    public static let orbHighlight = Color(hex: 0x7EC9FF)
    public static let orbShadow = Color(hex: 0x0E176A)
    public static let orbAbyss = Color(hex: 0x04072A)
    public static let stop = Color(hex: 0xCD3647)
    public static let done = Color(hex: 0x63DEB3)
    public static let meterEmpty = Color(hex: 0x303747)

    /// A row's colour in the cost meter: the board's four, the orb's highlight for memory, grey for the
    /// rest.
    public static func role(_ name: String) -> Color {
        switch name {
        case "voice": Color(hex: 0x84A6FF)
        case "worker": Color(hex: 0x58D6BE)
        case "control": Color(hex: 0xF5B968)
        case "vision": Color(hex: 0xBD9CFF)
        case "summary": orbHighlight
        default: secondary
        }
    }
    /// The off mark of a reach slot.
    public static let slotMark = Color(hex: 0x3A3A40)
    /// The scope's face.
    public static let scopeFace = Color(hex: 0x0E0F14)
}

public enum Radius {
    public static let card: CGFloat = 18
    public static let insetCard: CGFloat = 13
    public static let permission: CGFloat = 24
    public static let tray: CGFloat = 20
    public static let slot: CGFloat = 14
    public static let button: CGFloat = 10
    public static let keycap: CGFloat = 7
}

public enum Metrics {
    public static let heroOrb: CGFloat = 220
    /// The Scope card's lens, and the smaller one of its compact form.
    public static let lens: CGFloat = 120
    public static let compactLens: CGFloat = 96
    /// The gap between the board's blocks.
    public static let boardGap: CGFloat = 16
    public static let boardPadding: CGFloat = 32
    public static let sidebarPadding: CGFloat = 22
    public static let boardCardColumn: CGFloat = 340
    public static let meterRing: CGFloat = 72
    public static let miniOrb: CGFloat = 22
    public static let cardOrb: CGFloat = 28
    public static let capsuleHeight: CGFloat = 44
    public static let permissionWidth: CGFloat = 420
    public static let cardPadding: CGFloat = 18
    public static let buttonHeight: CGFloat = 36
    public static let slotHeight: CGFloat = 54
    public static let stateSlotHeight: CGFloat = 44
    public static let consoleWidth: CGFloat = 380
}

public enum Typeface {
    public static let body = Font.system(size: 13)
    public static let bodyStrong = Font.system(size: 13, weight: .semibold)
    public static let label = Font.system(size: 11, weight: .semibold)
    public static let cardTitle = Font.system(size: 16, weight: .bold)
    public static let caption = Font.system(size: 20, weight: .semibold)
    public static let capsule = Font.system(size: 14, weight: .medium)
    public static let small = Font.system(size: 12)
    public static let smallStrong = Font.system(size: 12, weight: .semibold)
    public static let keycap = Font.system(size: 11, weight: .semibold)
}

extension Color {
    init(hex: UInt32) {
        self.init(.sRGB, red: Double((hex >> 16) & 0xFF) / 255, green: Double((hex >> 8) & 0xFF) / 255, blue: Double(hex & 0xFF) / 255)
    }
}

// MARK: - Motion

private struct AnimatesKey: EnvironmentKey {
    static let defaultValue = true
}

extension EnvironmentValues {
    /// False with Reduce Motion on, and in still renders: the orb and the scope stand still and state
    /// changes cross-fade.
    public var jarvisAnimates: Bool {
        get { self[AnimatesKey.self] }
        set { self[AnimatesKey.self] = newValue }
    }
}

/// Sets `jarvisAnimates` from the system's Reduce Motion setting.
private struct MotionFromSystem: ViewModifier {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func body(content: Content) -> some View {
        content.environment(\.jarvisAnimates, !reduceMotion)
    }
}

extension View {
    /// The app's look for a window or panel root: dark, and motion as the system says.
    public func jarvisRoot() -> some View {
        modifier(MotionFromSystem()).environment(\.colorScheme, .dark).preferredColorScheme(.dark)
    }

    /// The upper-case section label: 11 semibold, tracked, secondary.
    public func sectionLabel() -> some View {
        font(Typeface.label).tracking(0.88).textCase(.uppercase).foregroundStyle(Palette.secondary)
    }

    /// A floating dark surface: the 7 % hairline ring and a shadow underneath.
    func floatingSurface(radius: CGFloat, shadow: Bool = true, fill: Color = Palette.surface) -> some View {
        background(fill, in: RoundedRectangle(cornerRadius: radius, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: radius, style: .continuous).strokeBorder(Palette.hairline, lineWidth: 1))
            .shadow(color: .black.opacity(shadow ? 0.5 : 0), radius: 12, y: 6)
    }

    /// A card on the window's background: no ring, no shadow.
    public func card(radius: CGFloat = Radius.card, fill: Color = Palette.surface) -> some View {
        background(fill, in: RoundedRectangle(cornerRadius: radius, style: .continuous))
    }
}

// MARK: - Small parts

/// A key as the user presses it: "space", "esc".
public struct Keycap: View {
    let text: String
    let font: Font

    public init(_ text: String, font: Font = Typeface.keycap) {
        self.text = text
        self.font = font
    }

    public var body: some View {
        Text(text).font(font).foregroundStyle(Palette.text).lineLimit(1).fixedSize()
            .padding(.horizontal, 8).padding(.vertical, 2)
            .background(Palette.chip, in: RoundedRectangle(cornerRadius: Radius.keycap, style: .continuous))
    }
}

/// STOP's label, with its shortcut inside the button as a quiet "esc ×2" rather than keycaps beside it.
public struct StopLabel: View {
    let hint: Bool

    public init(hint: Bool) { self.hint = hint }

    public var body: some View {
        HStack(spacing: 7) {
            Text("STOP")
            if hint {
                Text("esc ×2").font(Typeface.keycap).opacity(0.72).lineLimit(1).fixedSize()
                    .padding(.horizontal, 6).padding(.vertical, 1)
                    .background(.white.opacity(0.16), in: RoundedRectangle(cornerRadius: Radius.keycap, style: .continuous))
                    .accessibilityHidden(true)
            }
        }
    }
}

/// An app's name as a tag.
struct AppTag: View {
    let name: String

    var body: some View {
        Text(name).font(Typeface.keycap).foregroundStyle(Palette.text).lineLimit(1)
            .padding(.horizontal, 8).padding(.vertical, 2)
            .background(Palette.chip, in: RoundedRectangle(cornerRadius: Radius.keycap, style: .continuous))
    }
}

/// The buttons of the app. Every one is a real button with its title as its label.
public struct JarvisButtonStyle: ButtonStyle {
    public enum Kind: Sendable { case primary, secondary, quiet, stop }

    let kind: Kind
    let height: CGFloat
    /// The small size of footers and rows: 12 pt type, less padding.
    let compact: Bool

    public init(_ kind: Kind, height: CGFloat = Metrics.buttonHeight, compact: Bool = false) {
        self.kind = kind
        self.height = height
        self.compact = compact
    }

    public func makeBody(configuration: Configuration) -> some View {
        StyledButton(kind: kind, height: height, compact: compact, configuration: configuration)
    }

    private struct StyledButton: View {
        let kind: Kind
        let height: CGFloat
        let compact: Bool
        let configuration: Configuration
        @Environment(\.isEnabled) private var isEnabled
        @State private var hovering = false

        var body: some View {
            configuration.label
                .font(.system(size: compact ? 12 : 13, weight: kind == .stop ? .bold : .semibold))
                .tracking(kind == .stop ? 0.5 : 0)
                .foregroundStyle(foreground)
                .lineLimit(1)
                .fixedSize()
                .padding(.horizontal, compact ? (kind == .quiet ? 8 : 12) : (kind == .quiet ? 12 : 16))
                .frame(height: height)
                .background(background, in: RoundedRectangle(cornerRadius: Radius.button, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: Radius.button, style: .continuous)
                    .fill(.white.opacity(hovering && isEnabled ? 0.08 : 0)).allowsHitTesting(false))
                .contentShape(RoundedRectangle(cornerRadius: Radius.button, style: .continuous))
                .onHover { hovering = $0 }
                .opacity(isEnabled ? (configuration.isPressed ? 0.75 : 1) : 0.4)
        }

        private var foreground: Color {
            switch kind {
            case .primary: Palette.background
            case .secondary, .stop: Palette.text
            case .quiet: Palette.secondary
            }
        }

        private var background: Color {
            switch kind {
            case .primary: Palette.accent
            case .secondary: Palette.chip
            case .quiet: .clear
            case .stop: Palette.stop
            }
        }
    }
}

/// A round button with a symbol drawn in shapes (no icon font), labelled for VoiceOver.
struct RoundIconButton<Glyph: View>: View {
    let label: String
    let size: CGFloat
    var fill: Color = Palette.chip
    let action: () -> Void
    @ViewBuilder let glyph: () -> Glyph

    var body: some View {
        Button(action: action) {
            glyph().frame(width: size, height: size).background(fill, in: Circle()).contentShape(Circle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
        .help(label)
    }
}

/// The square of a stop button.
struct StopGlyph: View {
    var side: CGFloat = 10
    var body: some View {
        RoundedRectangle(cornerRadius: side / 4, style: .continuous).fill(Palette.text).frame(width: side, height: side)
    }
}

/// A check mark for finished jobs.
struct CheckMark: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path()
        path.move(to: CGPoint(x: rect.minX + rect.width * 0.12, y: rect.minY + rect.height * 0.55))
        path.addLine(to: CGPoint(x: rect.minX + rect.width * 0.4, y: rect.minY + rect.height * 0.82))
        path.addLine(to: CGPoint(x: rect.maxX - rect.width * 0.1, y: rect.minY + rect.height * 0.2))
        return path
    }
}

// MARK: - Size reports

private struct ReportedSizeKey: PreferenceKey {
    static let defaultValue = CGSize.zero
    static func reduce(value: inout CGSize, nextValue: () -> CGSize) { value = nextValue() }
}

extension View {
    /// Calls `report` with the view's size each time it changes, so a panel can follow its content.
    public func reportingSize(_ report: @escaping @MainActor @Sendable (CGSize) -> Void) -> some View {
        background(GeometryReader { geo in Color.clear.preference(key: ReportedSizeKey.self, value: geo.size) })
            .onPreferenceChange(ReportedSizeKey.self) { size in MainActor.assumeIsolated { report(size) } }
    }
}
