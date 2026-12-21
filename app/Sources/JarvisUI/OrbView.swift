import JarvisCore
import MetalKit
import os
import SwiftUI

/// Jarvis's face. A living cloud inside a blue sphere when motion is allowed and Metal works; a still
/// gradient sphere otherwise, and always for the small orbs, which stay cheap.
public struct OrbView: View {
    let mood: OrbMood
    let level: Double
    let size: CGFloat
    /// The small orbs of the capsule and the cards never animate.
    let live: Bool
    @Environment(\.jarvisAnimates) private var animates

    public init(mood: OrbMood, level: Double = 0, size: CGFloat, live: Bool = false) {
        self.mood = mood
        self.level = level
        self.size = size
        self.live = live
    }

    /// Make the Metal pipeline now (it compiles the shader), so the first live orb does not wait for it.
    public static func prepare() { _ = OrbGPU.shared }

    public var body: some View {
        Group {
            if live, animates, OrbGPU.shared != nil {
                // The shader draws the disc at 84 % of the view and its glow around it.
                LiveOrb(mood: mood, level: level)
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

/// The Metal device and the compiled orb pipeline, made once. Nil without a Metal device, or when the
/// shader does not compile; the reason is logged and the orb stays still.
@MainActor
final class OrbGPU {
    static let shared: OrbGPU? = OrbGPU.make()

    let device: MTLDevice
    let queue: MTLCommandQueue
    let pipeline: MTLRenderPipelineState

    private init(device: MTLDevice, queue: MTLCommandQueue, pipeline: MTLRenderPipelineState) {
        self.device = device
        self.queue = queue
        self.pipeline = pipeline
    }

    private static func make() -> OrbGPU? {
        let log = Logger(subsystem: "dev.jarvis.app", category: "orb")
        guard let device = MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue() else {
            log.error("no Metal device: the orb stays still")
            return nil
        }
        do {
            let pipeline = try OrbGPU.pipeline(device: device)
            return OrbGPU(device: device, queue: queue, pipeline: pipeline)
        } catch {
            log.error("the orb shader failed: \(error.localizedDescription, privacy: .public); the orb stays still")
            return nil
        }
    }

    /// Compiles the shader and builds the pipeline (also used by the shader's unit test).
    nonisolated static func pipeline(device: MTLDevice) throws -> MTLRenderPipelineState {
        let library = try device.makeLibrary(source: OrbShader.source, options: nil)
        let descriptor = MTLRenderPipelineDescriptor()
        descriptor.vertexFunction = library.makeFunction(name: OrbShader.vertexFunction)
        descriptor.fragmentFunction = library.makeFunction(name: OrbShader.fragmentFunction)
        let attachment = descriptor.colorAttachments[0]!
        attachment.pixelFormat = .bgra8Unorm
        attachment.isBlendingEnabled = true
        attachment.sourceRGBBlendFactor = .one
        attachment.sourceAlphaBlendFactor = .one
        attachment.destinationRGBBlendFactor = .oneMinusSourceAlpha
        attachment.destinationAlphaBlendFactor = .oneMinusSourceAlpha
        return try device.makeRenderPipelineState(descriptor: descriptor)
    }
}

private struct LiveOrb: NSViewRepresentable {
    let mood: OrbMood
    let level: Double

    func makeNSView(context: Context) -> OrbMetalView {
        OrbMetalView(gpu: OrbGPU.shared!)
    }

    func updateNSView(_ view: OrbMetalView, context: Context) {
        view.target = OrbShader.style(mood)
        view.level = Float(level)
    }
}

/// Draws the orb shader. It renders only while its window is on screen and not covered.
final class OrbMetalView: MTKView {
    private let gpu: OrbGPU
    private let start = CACurrentMediaTime()
    private var current = OrbShader.style(.standby)
    var target = OrbShader.style(.standby)
    var level: Float = 0
    private var shownLevel: Float = 0

    init(gpu: OrbGPU) {
        self.gpu = gpu
        super.init(frame: .zero, device: gpu.device)
        colorPixelFormat = .bgra8Unorm
        clearColor = MTLClearColor(red: 0, green: 0, blue: 0, alpha: 0)
        layer?.isOpaque = false
        framebufferOnly = true
        preferredFramesPerSecond = 60
        enableSetNeedsDisplay = false
        isPaused = true
    }

    @available(*, unavailable)
    required init(coder: NSCoder) { fatalError("not used") }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        NotificationCenter.default.removeObserver(self)
        if let window {
            NotificationCenter.default.addObserver(self, selector: #selector(visibilityChanged), name: NSWindow.didChangeOcclusionStateNotification, object: window)
        }
        visibilityChanged()
    }

    override func viewDidHide() {
        super.viewDidHide()
        visibilityChanged()
    }

    override func viewDidUnhide() {
        super.viewDidUnhide()
        visibilityChanged()
    }

    @objc private func visibilityChanged() {
        isPaused = window.map { !$0.occlusionState.contains(.visible) || isHiddenOrHasHiddenAncestor } ?? true
    }

    override func draw(_ dirtyRect: NSRect) {
        guard let pass = currentRenderPassDescriptor, let drawable = currentDrawable,
              let commands = gpu.queue.makeCommandBuffer(), let encoder = commands.makeRenderCommandEncoder(descriptor: pass) else { return }
        current = OrbShader.approach(current, target, rate: 0.06)
        shownLevel = Float(AudioLevel.follow(Double(shownLevel), toward: Double(level), attack: 0.35, release: 0.08))
        var uniforms = current
        uniforms.time = Float(CACurrentMediaTime() - start)
        uniforms.level = shownLevel
        uniforms.size = SIMD2(Float(drawableSize.width), Float(drawableSize.height))
        encoder.setRenderPipelineState(gpu.pipeline)
        encoder.setFragmentBytes(&uniforms, length: MemoryLayout<OrbShader.Uniforms>.stride, index: 0)
        encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
        encoder.endEncoding()
        commands.present(drawable)
        commands.commit()
    }
}
