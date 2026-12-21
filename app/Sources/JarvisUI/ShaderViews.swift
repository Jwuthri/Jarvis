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
    static let scope = make("scope", source: ScopeShader.source, vertex: ScopeShader.vertexFunction, fragment: ScopeShader.fragmentFunction)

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
    /// The moment a still orb or scope shows: with Reduce Motion, and in the pictures the tests render.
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

// MARK: - Scope

/// The scope's radar: the sweep turns while the view is on screen; one still frame with Reduce Motion and
/// in pictures; drawn in shapes where Metal is missing.
struct ScopeRadar: View {
    let reading: ScopeReading
    @Environment(\.jarvisAnimates) private var animates
    @Environment(\.jarvisStillTime) private var stillTime
    @Environment(\.displayScale) private var scale

    var body: some View {
        Group {
            if let program = ShaderProgram.scope {
                if animates {
                    LiveScope(program: program, reading: reading)
                } else if let image = ScopeStill.image(program, reading: reading, side: Int(Metrics.scope * scale), time: stillTime) {
                    Image(decorative: image, scale: scale)
                } else {
                    ScopeShapes(reading: reading)
                }
            } else {
                ScopeShapes(reading: reading)
            }
        }
        .frame(width: Metrics.scope, height: Metrics.scope)
        .accessibilityHidden(true)
    }
}

enum ScopeStill {
    @MainActor
    static func image(_ program: ShaderProgram, reading: ScopeReading, side: Int, time: Double) -> CGImage? {
        var uniforms = ScopeUniformsBuilder.uniforms(reading, time: Float(time), side: Float(side), points: Float(Metrics.scope))
        let key = "scope \(side) \(time) \(String(describing: reading.contact)) \(String(describing: reading.previous))"
        return program.still(key, side: side) { encoder in
            encoder.setFragmentBytes(&uniforms, length: MemoryLayout<ScopeShader.Uniforms>.stride, index: 0)
        }
    }
}

/// The scope's reading as the shader's bytes.
enum ScopeUniformsBuilder {
    static func uniforms(_ reading: ScopeReading, time: Float, side: Float, points: Float) -> ScopeShader.Uniforms {
        var uniforms = ScopeShader.Uniforms()
        uniforms.time = time
        uniforms.points = points
        uniforms.size = SIMD2(side, side)
        if let contact = reading.contact {
            uniforms.hasContact = 1
            uniforms.contacts.x = Float(contact.x)
            uniforms.contacts.y = Float(contact.y)
        }
        if let previous = reading.previous {
            uniforms.hasPrevious = 1
            uniforms.contacts.z = Float(previous.x)
            uniforms.contacts.w = Float(previous.y)
        }
        return uniforms
    }
}

private struct LiveScope: NSViewRepresentable {
    let program: ShaderProgram
    let reading: ScopeReading

    func makeNSView(context: Context) -> ScopeMetalView { ScopeMetalView(program: program) }

    func updateNSView(_ view: ScopeMetalView, context: Context) { view.reading = reading }
}

final class ScopeMetalView: PausingMetalView {
    var reading = ScopeReading(title: "", line: "", contact: nil, previous: nil)

    override func draw(_ dirtyRect: NSRect) {
        var uniforms = ScopeUniformsBuilder.uniforms(reading, time: time, side: Float(drawableSize.width), points: Float(bounds.width))
        frame { encoder in
            encoder.setFragmentBytes(&uniforms, length: MemoryLayout<ScopeShader.Uniforms>.stride, index: 0)
        }
    }
}

/// The radar in shapes, where Metal is missing: the board's rings, cross lines, rim and contacts, still.
private struct ScopeShapes: View {
    let reading: ScopeReading

    var body: some View {
        GeometryReader { geo in
            let side = min(geo.size.width, geo.size.height)
            let radius = side / 2
            ZStack {
                Circle().fill(Palette.scopeFace)
                ForEach(1..<4) { ring in
                    let diameter = (22 * Double(ring) - 0.5) * 2 * side / Metrics.scope
                    Circle().stroke(Palette.accent.opacity(0.22), lineWidth: 1).frame(width: diameter, height: diameter)
                }
                Rectangle().fill(Palette.accent.opacity(0.22)).frame(width: 1, height: side)
                Rectangle().fill(Palette.accent.opacity(0.22)).frame(width: side, height: 1)
                if let previous = reading.previous {
                    Circle().fill(Palette.accent.opacity(0.7)).frame(width: 5, height: 5)
                        .offset(x: previous.x * radius, y: previous.y * radius)
                }
                if let contact = reading.contact {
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

/// The board's scope card: the radar at the left; "Scope", the job's title and the pointer's line at
/// the right.
public struct ScopeCard: View {
    let reading: ScopeReading

    public init(reading: ScopeReading) { self.reading = reading }

    public var body: some View {
        HStack(spacing: 18) {
            ScopeRadar(reading: reading)
            VStack(alignment: .leading, spacing: 4) {
                Text("Scope").font(Typeface.label).tracking(0.88).textCase(.uppercase).foregroundStyle(Palette.secondary)
                Text(reading.title).font(Typeface.cardTitle).tracking(-0.16).foregroundStyle(Palette.text)
                Text(reading.line).font(Typeface.body).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
            }
            .accessibilityElement(children: .combine)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(Metrics.cardPadding)
        .card(radius: Radius.card)
    }
}
