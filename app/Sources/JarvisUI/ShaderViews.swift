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
