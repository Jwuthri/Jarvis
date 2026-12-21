import JarvisCore
import MetalKit
import os
import SwiftUI

/// Jarvis's face. A living cloud inside a blue sphere where Metal works (one still frame of it with
/// Reduce Motion); a gradient sphere otherwise, and always for the small orbs, which stay cheap.
public struct OrbView: View {
    let mood: OrbMood
    let level: Double
    let size: CGFloat
    /// The small orbs of the capsule and the cards never animate.
    let live: Bool
    @Environment(\.jarvisAnimates) private var animates
    @Environment(\.jarvisStillTime) private var stillTime
    @Environment(\.displayScale) private var scale

    public init(mood: OrbMood, level: Double = 0, size: CGFloat, live: Bool = false) {
        self.mood = mood
        self.level = level
        self.size = size
        self.live = live
    }

    /// Compile the shaders now, so the first live orb and scope do not wait for them.
    public static func prepare() {
        _ = ShaderProgram.orb
        _ = ShaderProgram.scope
    }

    public var body: some View {
        Group {
            if live, let program = ShaderProgram.orb {
                // The shader draws the disc at 84 % of the view and its glow around it.
                if animates {
                    LiveOrb(program: program, mood: mood, level: level)
                } else if let image = OrbStill.image(program, mood: mood, level: level, side: Int(size * scale), time: stillTime) {
                    Image(decorative: image, scale: scale)
                } else {
                    StillOrb(mood: mood, small: false).padding(size * 0.08)
                }
            } else if live {
                // The same disc and glow, still.
                StillOrb(mood: mood, small: false)
                    .padding(size * 0.08)
                    .shadow(color: Palette.orbDeep.opacity(glow), radius: size * 0.16)
            } else {
                StillOrb(mood: mood, small: size < 60)
                    .shadow(color: Palette.orbDeep.opacity(size < 60 ? 0 : glow), radius: size * 0.32)
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }

    private var glow: Double {
        switch mood {
        case .listening: 0.38 + 0.3 * level
        case .speaking: 0.45
        case .standby: 0.25
        case .working, .asking: 0.38
        }
    }
}

/// The still orb: the same sphere in gradients, lit from the top left with a dark lower rim.
struct StillOrb: View {
    let mood: OrbMood
    let small: Bool

    var body: some View {
        GeometryReader { geo in
            let side = min(geo.size.width, geo.size.height)
            ZStack {
                LinearGradient(colors: [Color(hex: 0x6C98FF), Palette.orbDeep, Palette.orbShadow], startPoint: .top, endPoint: .bottom)
                RadialGradient(
                    stops: [.init(color: Palette.orbAbyss, location: 0), .init(color: Color(hex: 0x0A1250), location: 0.42), .init(color: Color(hex: 0x0A1250).opacity(0), location: 0.74)],
                    center: UnitPoint(x: 0.46, y: 1.04), startRadius: 0, endRadius: side * 0.62
                )
                RadialGradient(
                    colors: [Color(hex: 0x8AAAFF).opacity(0.85), Color(hex: 0x8AAAFF).opacity(0)],
                    center: UnitPoint(x: 0.7, y: 0.46), startRadius: 0, endRadius: side * 0.34
                )
                RadialGradient(
                    stops: [.init(color: Color(hex: 0xD8EEFF), location: 0), .init(color: Palette.orbHighlight.opacity(0.9), location: 0.24), .init(color: Palette.orbHighlight.opacity(0), location: 0.62)],
                    center: UnitPoint(x: 0.36, y: 0.26), startRadius: 0, endRadius: side * 0.5
                )
                if mood == .listening || mood == .asking {
                    Circle().strokeBorder(Palette.orbHighlight.opacity(0.55), lineWidth: max(1, side * 0.03)).blur(radius: side * 0.02)
                }
            }
            .clipShape(Circle())
            // The inner shading: dark at the lower right, light at the upper left.
            .overlay(
                Circle().strokeBorder(
                    LinearGradient(colors: [Color(hex: 0xCDE8FF).opacity(0.35), .clear, Color(hex: 0x02051E).opacity(0.7)], startPoint: .topLeading, endPoint: .bottomTrailing),
                    lineWidth: small ? 2 : side * 0.06
                )
                .blur(radius: small ? 1 : side * 0.04)
                .clipShape(Circle())
            )
        }
    }
}

private struct LiveOrb: NSViewRepresentable {
    let program: ShaderProgram
    let mood: OrbMood
    let level: Double

    func makeNSView(context: Context) -> OrbMetalView { OrbMetalView(program: program) }

    func updateNSView(_ view: OrbMetalView, context: Context) {
        view.target = OrbShader.style(mood)
        view.level = Float(level)
    }
}

/// Draws the orb shader, easing from one mood's style to the next.
final class OrbMetalView: PausingMetalView {
    private var current = OrbShader.style(.standby)
    var target = OrbShader.style(.standby)
    var level: Float = 0
    private var shownLevel: Float = 0

    override func draw(_ dirtyRect: NSRect) {
        current = OrbShader.approach(current, target, rate: 0.06)
        shownLevel = Float(AudioLevel.follow(Double(shownLevel), toward: Double(level), attack: 0.35, release: 0.08))
        var uniforms = current
        uniforms.time = time
        uniforms.level = shownLevel
        uniforms.size = SIMD2(Float(drawableSize.width), Float(drawableSize.height))
        frame { encoder in
            encoder.setFragmentBytes(&uniforms, length: MemoryLayout<OrbShader.Uniforms>.stride, index: 0)
        }
    }
}

/// One frame of the orb shader, for Reduce Motion and the pictures.
enum OrbStill {
    @MainActor
    static func image(_ program: ShaderProgram, mood: OrbMood, level: Double, side: Int, time: Double) -> CGImage? {
        var uniforms = OrbShader.style(mood)
        uniforms.time = Float(time)
        uniforms.level = Float(level)
        uniforms.size = SIMD2(Float(side), Float(side))
        return program.still("orb \(side) \(time) \(mood) \(level)", side: side) { encoder in
            encoder.setFragmentBytes(&uniforms, length: MemoryLayout<OrbShader.Uniforms>.stride, index: 0)
        }
    }
}
