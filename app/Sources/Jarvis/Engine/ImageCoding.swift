import CoreGraphics
import CoreVideo
import Foundation
import ImageIO
import JarvisCore
import UniformTypeIdentifiers
import VideoToolbox

/// Image encoding in memory only: frames and snapshots never touch the disk or a log.
enum ImageCoding {
    enum Failure: Error, CustomStringConvertible {
        case noImage
        case encoder(String)

        var description: String {
            switch self {
            case .noImage: "the picture could not be read"
            case .encoder(let type): "the picture could not be encoded as \(type)"
            }
        }
    }

    static func cgImage(_ pixelBuffer: CVPixelBuffer) throws -> CGImage {
        var image: CGImage?
        let status = VTCreateCGImageFromCVPixelBuffer(pixelBuffer, options: nil, imageOut: &image)
        guard status == noErr, let image else { throw Failure.noImage }
        return image
    }

    /// The image drawn at width x height (high-quality interpolation), or the image itself at its size.
    static func scaled(_ image: CGImage, width: Int, height: Int) throws -> CGImage {
        if image.width == width && image.height == height { return image }
        guard let context = CGContext(
            data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
            space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue
        ) else { throw Failure.noImage }
        context.interpolationQuality = .high
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        guard let result = context.makeImage() else { throw Failure.noImage }
        return result
    }

    static func encode(_ image: CGImage, as type: Capture.ImageType, quality: Double?) throws -> Data {
        let data = NSMutableData()
        let uti = type == .png ? UTType.png : UTType.jpeg
        guard let destination = CGImageDestinationCreateWithData(data, uti.identifier as CFString, 1, nil) else {
            throw Failure.encoder(type.rawValue)
        }
        var properties: [CFString: Any] = [:]
        if let quality { properties[kCGImageDestinationLossyCompressionQuality] = quality }
        CGImageDestinationAddImage(destination, image, properties as CFDictionary)
        guard CGImageDestinationFinalize(destination) else { throw Failure.encoder(type.rawValue) }
        return data as Data
    }

    /// A frame for the brain: long edge at most 1024 px, JPEG quality 0.6.
    static func frameJPEG(_ pixelBuffer: CVPixelBuffer) throws -> Data {
        let image = try cgImage(pixelBuffer)
        let size = Capture.scaledSize(width: image.width, height: image.height)
        return try encode(try scaled(image, width: size.width, height: size.height), as: .jpeg, quality: Capture.jpegQuality)
    }

    /// A snapshot for look_closely: native pixels up to a 3072 px long edge, PNG, or JPEG 0.9 when large.
    static func snapshot(_ image: CGImage) throws -> Data {
        let size = Capture.scaledSize(width: image.width, height: image.height, longEdge: Capture.snapshotLongEdge)
        let picture = try scaled(image, width: size.width, height: size.height)
        return try Capture.encodeSnapshot { type, quality in try encode(picture, as: type, quality: quality) }.data
    }

    /// The 32x18 luma thumbnail of a BGRA pixel buffer, for the change gate.
    static func thumbnail(_ pixelBuffer: CVPixelBuffer) throws -> [Float] {
        guard CVPixelBufferGetPixelFormatType(pixelBuffer) == kCVPixelFormatType_32BGRA else { throw Failure.noImage }
        CVPixelBufferLockBaseAddress(pixelBuffer, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pixelBuffer, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(pixelBuffer) else { throw Failure.noImage }
        let width = CVPixelBufferGetWidth(pixelBuffer)
        let height = CVPixelBufferGetHeight(pixelBuffer)
        let bytesPerRow = CVPixelBufferGetBytesPerRow(pixelBuffer)
        let buffer = UnsafeRawBufferPointer(start: base, count: bytesPerRow * height)
        return Capture.thumbnailLuma(bgra: buffer, width: width, height: height, bytesPerRow: bytesPerRow)
    }
}
