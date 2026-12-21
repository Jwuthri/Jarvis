import JarvisCore
import MetalKit
import os
import SwiftUI

/// A compiled shader: the Metal device, a queue and the pipeline. Each shader is compiled once, from
/// source, at its first use; without a Metal device, or when it does not compile, it is nil, the reason
/// is logged and the view draws its still fallback.
@MainActor
final class ShaderProgram {
    static let orb = make("orb", source: OrbShader.source, vertex: OrbShader.vertexFunction, fragment: OrbShader.fragmentFunction)
    static let sonar = make("sonar", source: SonarShader.source, vertex: SonarShader.vertexFunction, fragment: SonarShader.fragmentFunction)

    let device: MTLDevice
    let queue: MTLCommandQueue
    let pipeline: MTLRenderPipelineState
    /// Still frames already drawn, by what they show.
    private var stills: [String: CGImage] = [:]

    private init(device: MTLDevice, queue: MTLCommandQueue, pipeline: MTLRenderPipelineState) {
        self.device = device
        self.queue = queue
        self.pipeline = pipeline
    }

    private static func make(_ name: String, source: String, vertex: String, fragment: String) -> ShaderProgram? {
        let log = Logger(subsystem: "dev.jarvis.app", category: "shader")
        guard let device = MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue() else {
            log.error("no Metal device: the \(name, privacy: .public) stands still")
            return nil
        }
        do {
            return ShaderProgram(device: device, queue: queue, pipeline: try compile(device: device, source: source, vertex: vertex, fragment: fragment))
        } catch {
            log.error("the \(name, privacy: .public) shader failed: \(error.localizedDescription, privacy: .public); it stands still")
            return nil
        }
    }

    /// Compiles a shader and builds its pipeline (also used by the shaders' unit tests).
    nonisolated static func compile(device: MTLDevice, source: String, vertex: String, fragment: String) throws -> MTLRenderPipelineState {
        let library = try device.makeLibrary(source: source, options: nil)
        let descriptor = MTLRenderPipelineDescriptor()
        descriptor.vertexFunction = library.makeFunction(name: vertex)
        descriptor.fragmentFunction = library.makeFunction(name: fragment)
        let attachment = descriptor.colorAttachments[0]!
        attachment.pixelFormat = .bgra8Unorm
        attachment.isBlendingEnabled = true
        attachment.sourceRGBBlendFactor = .one
        attachment.sourceAlphaBlendFactor = .one
        attachment.destinationRGBBlendFactor = .oneMinusSourceAlpha
        attachment.destinationAlphaBlendFactor = .oneMinusSourceAlpha
        return try device.makeRenderPipelineState(descriptor: descriptor)
    }

    /// One frame drawn into a picture of `side` pixels square, for still views; `key` names what it shows.
    func still(_ key: String, side: Int, encode: (MTLRenderCommandEncoder) -> Void) -> CGImage? {
        if let image = stills[key] { return image }
        guard let image = draw(side: side, encode: encode) else {
            Logger(subsystem: "dev.jarvis.app", category: "shader").error("a still frame (\(key, privacy: .public)) did not draw; shapes stand in")
            return nil
        }
        if stills.count > 48 { stills.removeAll() }
        stills[key] = image
        return image
    }

    private func draw(side: Int, encode: (MTLRenderCommandEncoder) -> Void) -> CGImage? {
        let descriptor = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .bgra8Unorm, width: side, height: side, mipmapped: false)
        descriptor.usage = [.renderTarget, .shaderRead]
        descriptor.storageMode = .shared
        guard let texture = device.makeTexture(descriptor: descriptor), let commands = queue.makeCommandBuffer() else { return nil }
        let pass = MTLRenderPassDescriptor()
        pass.colorAttachments[0].texture = texture
        pass.colorAttachments[0].loadAction = .clear
        pass.colorAttachments[0].clearColor = MTLClearColor(red: 0, green: 0, blue: 0, alpha: 0)
        pass.colorAttachments[0].storeAction = .store
        guard let encoder = commands.makeRenderCommandEncoder(descriptor: pass) else { return nil }
        encoder.setRenderPipelineState(pipeline)
        encode(encoder)
        encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
        encoder.endEncoding()
        commands.commit()
        commands.waitUntilCompleted()
        var bytes = [UInt8](repeating: 0, count: side * side * 4)
        texture.getBytes(&bytes, bytesPerRow: side * 4, from: MTLRegionMake2D(0, 0, side, side), mipmapLevel: 0)
        let info = CGBitmapInfo(rawValue: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)
        guard let provider = CGDataProvider(data: Data(bytes) as CFData),
              let image = CGImage(
                  width: side, height: side, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: side * 4,
                  space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: info, provider: provider,
                  decode: nil, shouldInterpolate: true, intent: .defaultIntent
              ) else { return nil }
        return image
    }
}

private struct StillTimeKey: EnvironmentKey {
    static let defaultValue = 7.5
}

extension EnvironmentValues {
    /// The moment a still orb or sonar shows: with Reduce Motion, and in the pictures the tests render.
    public var jarvisStillTime: Double {
        get { self[StillTimeKey.self] }
        set { self[StillTimeKey.self] = newValue }
    }
}

/// A Metal view that draws only while its window is on screen and not covered.
class PausingMetalView: MTKView {
    let program: ShaderProgram
    let start = CACurrentMediaTime()

    init(program: ShaderProgram) {
        self.program = program
        super.init(frame: .zero, device: program.device)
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

    /// Seconds since the view was made.
    var time: Float { Float(CACurrentMediaTime() - start) }

    /// Draw one frame: `encode` sets the shader's bytes.
    func frame(_ encode: (MTLRenderCommandEncoder) -> Void) {
        guard let pass = currentRenderPassDescriptor, let drawable = currentDrawable,
              let commands = program.queue.makeCommandBuffer(), let encoder = commands.makeRenderCommandEncoder(descriptor: pass) else { return }
        encoder.setRenderPipelineState(program.pipeline)
        encode(encoder)
        encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
        encoder.endEncoding()
        commands.present(drawable)
        commands.commit()
    }
}

// MARK: - Sonar

/// The sonar: alive while a job uses an app (the beam) or Jarvis listens (rising rings), standing still
/// with Reduce Motion and in pictures, and drawn in shapes where Metal is missing.
public struct SonarView: View {
    let reading: SonarReading
    let size: CGFloat
    @Environment(\.jarvisAnimates) private var animates
    @Environment(\.jarvisStillTime) private var stillTime
    @Environment(\.displayScale) private var scale

    public init(reading: SonarReading, size: CGFloat) {
        self.reading = reading
        self.size = size
    }

    public var body: some View {
        Group {
            if let program = ShaderProgram.sonar {
                if animates {
                    LiveSonar(program: program, reading: reading)
                } else if let image = SonarStill.image(program, reading: reading, side: Int(size * scale), time: stillTime) {
                    Image(decorative: image, scale: scale)
                } else {
                    SonarShapes(reading: reading)
                }
            } else {
                SonarShapes(reading: reading)
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

enum SonarStill {
    @MainActor
    static func image(_ program: ShaderProgram, reading: SonarReading, side: Int, time: Double) -> CGImage? {
        var uniforms = SonarUniformsBuilder.uniforms(reading, time: Float(time), side: Float(side))
        var contacts = SonarUniformsBuilder.contacts(reading)
        let key = "sonar \(side) \(time) \(reading.mode) \(reading.contacts) \(String(describing: reading.frame))"
        return program.still(key, side: side) { encoder in
            encoder.setFragmentBytes(&uniforms, length: MemoryLayout<SonarShader.Uniforms>.stride, index: 0)
            encoder.setFragmentBytes(&contacts, length: MemoryLayout<SIMD4<Float>>.stride * SonarShader.maxContacts, index: 1)
        }
    }
}

/// The sonar's reading as the shader's bytes.
enum SonarUniformsBuilder {
    static func uniforms(_ reading: SonarReading, time: Float, side: Float) -> SonarShader.Uniforms {
        var uniforms = SonarShader.Uniforms()
        uniforms.time = time
        uniforms.mode = switch reading.mode {
        case .idle: 0
        case .sweep: 1
        case .pulse: 2
        }
        uniforms.contactCount = Float(min(reading.contacts.count, SonarShader.maxContacts))
        if let frame = reading.frame {
            uniforms.hasFrame = 1
            uniforms.frame = SIMD4(Float(frame.minX), Float(frame.minY), Float(frame.maxX), Float(frame.maxY))
        }
        uniforms.size = SIMD2(side, side)
        return uniforms
    }

    /// Always `maxContacts` entries: x, y, strength, unused.
    static func contacts(_ reading: SonarReading) -> [SIMD4<Float>] {
        var contacts = reading.contacts.prefix(SonarShader.maxContacts).map { SIMD4(Float($0.x), Float($0.y), Float($0.strength), 0) }
        contacts += Array(repeating: SIMD4<Float>(), count: SonarShader.maxContacts - contacts.count)
        return contacts
    }
}

private struct LiveSonar: NSViewRepresentable {
    let program: ShaderProgram
    let reading: SonarReading

    func makeNSView(context: Context) -> SonarMetalView { SonarMetalView(program: program) }

    func updateNSView(_ view: SonarMetalView, context: Context) { view.reading = reading }
}

final class SonarMetalView: PausingMetalView {
    var reading = SonarReading(mode: .idle, title: "", line: "", contacts: [], frame: nil)

    override func draw(_ dirtyRect: NSRect) {
        var uniforms = SonarUniformsBuilder.uniforms(reading, time: time, side: Float(drawableSize.width))
        var contacts = SonarUniformsBuilder.contacts(reading)
        frame { encoder in
            encoder.setFragmentBytes(&uniforms, length: MemoryLayout<SonarShader.Uniforms>.stride, index: 0)
            encoder.setFragmentBytes(&contacts, length: MemoryLayout<SIMD4<Float>>.stride * SonarShader.maxContacts, index: 1)
        }
    }
}

/// The sonar in shapes, where Metal is missing: rings, ticks, the frame and the contacts, still.
private struct SonarShapes: View {
    let reading: SonarReading

    var body: some View {
        Canvas { context, size in
            let side = min(size.width, size.height)
            let radius = side / 2
            let center = CGPoint(x: size.width / 2, y: size.height / 2)
            context.fill(Path(ellipseIn: CGRect(x: center.x - radius, y: center.y - radius, width: side, height: side)), with: .color(Palette.sonarFace))
            for ring in 1...6 {
                let r = radius * 0.9 * Double(ring) / 6
                context.stroke(Path(ellipseIn: CGRect(x: center.x - r, y: center.y - r, width: 2 * r, height: 2 * r)), with: .color(Palette.accent.opacity(0.16)), lineWidth: 1)
            }
            for tick in 0..<60 {
                let angle = Double(tick) * .pi / 30
                let inner = radius * (tick % 5 == 0 ? 0.885 : 0.925)
                var path = Path()
                path.move(to: CGPoint(x: center.x + sin(angle) * inner, y: center.y - cos(angle) * inner))
                path.addLine(to: CGPoint(x: center.x + sin(angle) * radius * 0.965, y: center.y - cos(angle) * radius * 0.965))
                context.stroke(path, with: .color(Palette.accent.opacity(tick % 5 == 0 ? 0.6 : 0.3)), lineWidth: 1)
            }
            if let frame = reading.frame {
                let rect = CGRect(x: center.x + frame.minX * radius, y: center.y + frame.minY * radius, width: frame.width * radius, height: frame.height * radius)
                context.stroke(Path(rect), with: .color(Palette.accent.opacity(0.45)), style: StrokeStyle(lineWidth: 1, dash: [3, 3]))
            }
            for contact in reading.contacts {
                let point = CGPoint(x: center.x + contact.x * radius, y: center.y + contact.y * radius)
                let dot = 3 + 2 * contact.strength
                context.fill(Path(ellipseIn: CGRect(x: point.x - dot, y: point.y - dot, width: 2 * dot, height: 2 * dot)), with: .color(Color(hex: 0xD8EEFF).opacity(contact.strength)))
            }
        }
    }
}

/// The sonar with its words: what the job does, or that Jarvis listens.
public struct SonarPanel: View {
    let reading: SonarReading
    var size: CGFloat = Metrics.sonar

    public init(reading: SonarReading, size: CGFloat = Metrics.sonar) {
        self.reading = reading
        self.size = size
    }

    public var body: some View {
        VStack(spacing: 12) {
            SonarView(reading: reading, size: size)
            VStack(spacing: 3) {
                Text(reading.title).font(Typeface.bodyStrong).foregroundStyle(Palette.text)
                Text(reading.line).font(Typeface.small).foregroundStyle(Palette.secondary).multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .accessibilityElement(children: .combine)
        }
        .frame(maxWidth: .infinity)
    }
}
