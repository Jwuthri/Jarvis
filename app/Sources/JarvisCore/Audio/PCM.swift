import Foundation

/// Sample format helpers for the wire audio: PCM16 little-endian mono.
public enum PCM {
    /// Float samples to PCM16 LE bytes. Scales by 32768 (the inverse of `floats(fromPCM16LE:)`) and clips.
    public static func pcm16LE(_ samples: some Collection<Float>) -> Data {
        var data = Data(count: samples.count * 2)
        data.withUnsafeMutableBytes { raw in
            var i = 0
            for sample in samples {
                let value = Int16(max(-32768, min(32767, (sample * 32768).rounded())))
                raw.storeBytes(of: value.littleEndian, toByteOffset: i * 2, as: Int16.self)
                i += 1
            }
        }
        return data
    }

    public enum Error: Swift.Error, Equatable {
        case oddLength(Int)
    }

    /// PCM16 LE bytes to float samples in [-1, 1).
    public static func floats(fromPCM16LE data: Data) throws -> [Float] {
        guard data.count % 2 == 0 else { throw Error.oddLength(data.count) }
        return data.withUnsafeBytes { raw in
            (0..<data.count / 2).map { i in
                Float(Int16(littleEndian: raw.loadUnaligned(fromByteOffset: i * 2, as: Int16.self))) / 32768
            }
        }
    }

    /// Samples in `ms` milliseconds at `rate`; nil when that is not a whole number.
    public static func chunkSamples(rate: Int, ms: Int = 20) -> Int? {
        let product = rate * ms
        guard rate > 0, ms > 0, product % 1000 == 0 else { return nil }
        return product / 1000
    }

    /// Root mean square of the samples (0 for none), for the microphone level light.
    public static func rms(_ samples: some Collection<Float>) -> Float {
        guard !samples.isEmpty else { return 0 }
        let sum = samples.reduce(Float(0)) { $0 + $1 * $1 }
        return (sum / Float(samples.count)).squareRoot()
    }
}

/// Cuts a stream of samples into fixed-size chunks.
public struct Chunker: Sendable {
    public let size: Int
    private var buffer: [Float]

    public init(size: Int) {
        precondition(size > 0, "chunk size must be positive")
        self.size = size
        buffer = []
        buffer.reserveCapacity(size)
    }

    /// The chunks completed by these samples, oldest first.
    public mutating func push(_ samples: some Collection<Float>) -> [[Float]] {
        var chunks: [[Float]] = []
        for sample in samples {
            buffer.append(sample)
            if buffer.count == size {
                chunks.append(buffer)
                buffer.removeAll(keepingCapacity: true)
            }
        }
        return chunks
    }
}
