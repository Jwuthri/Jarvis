import Foundation

/// Binary frame kinds (protocol x-binary). The direction is fixed per kind.
public enum FrameKind: UInt8, Sendable, CaseIterable {
    case mic = 1       // client to brain: PCM16 LE mono at welcome.audio.in_rate, stream 0
    case screen = 2    // client to brain: screen JPEG piece, stream = frame id
    case camera = 3    // client to brain: camera JPEG piece, stream = frame id
    case voice = 4     // brain to client: PCM16 LE mono at welcome.audio.out_rate, stream = response & 0xFFFF
    case snapshot = 5  // client to brain: snapshot piece (PNG or JPEG), stream = snapshot id
    case played = 6    // client to brain: PCM16 LE mono at welcome.audio.out_rate that the speakers played, stream 0
}

public enum FrameFlag {
    public static let first: UInt8 = 1
    public static let last: UInt8 = 2
    static let known: UInt8 = first | last
}

public enum FrameError: Error, Equatable, CustomStringConvertible {
    case tooShort(Int)
    case unknownKind(UInt8)
    case reservedFlags(UInt8)

    public var description: String {
        switch self {
        case .tooShort(let n): "frame of \(n) bytes is shorter than the \(Frame.headerSize)-byte header"
        case .unknownKind(let kind): "unknown frame kind \(kind)"
        case .reservedFlags(let flags): "flags \(flags) set bits other than FIRST and LAST"
        }
    }
}

/// One binary WebSocket message: a 16-byte big-endian header (kind u8, flags u8, stream u16, seq u32,
/// t_us u64) and the payload.
public struct Frame: Sendable, Equatable {
    public static let headerSize = 16

    public var kind: FrameKind
    public var flags: UInt8
    public var stream: UInt16
    public var seq: UInt32
    public var tUs: UInt64
    public var payload: Data

    public init(kind: FrameKind, flags: UInt8 = 0, stream: UInt16 = 0, seq: UInt32, tUs: UInt64, payload: Data) {
        self.kind = kind
        self.flags = flags
        self.stream = stream
        self.seq = seq
        self.tUs = tUs
        self.payload = payload
    }

    /// The frame as bytes. Throws when a reserved flag bit is set: senders keep them 0.
    public func encoded() throws -> Data {
        if flags & ~FrameFlag.known != 0 { throw FrameError.reservedFlags(flags) }
        var data = Data(capacity: Frame.headerSize + payload.count)
        data.append(kind.rawValue)
        data.append(flags)
        withUnsafeBytes(of: stream.bigEndian) { data.append(contentsOf: $0) }
        withUnsafeBytes(of: seq.bigEndian) { data.append(contentsOf: $0) }
        withUnsafeBytes(of: tUs.bigEndian) { data.append(contentsOf: $0) }
        data.append(payload)
        return data
    }

    /// Parse one frame. Flag bits other than FIRST and LAST are kept as received (a later minor version
    /// may add flags).
    public static func decode(_ data: Data) throws -> Frame {
        guard data.count >= headerSize else { throw FrameError.tooShort(data.count) }
        let bytes = [UInt8](data.prefix(headerSize))
        guard let kind = FrameKind(rawValue: bytes[0]) else { throw FrameError.unknownKind(bytes[0]) }
        func read<T: FixedWidthInteger>(_ offset: Int, _: T.Type) -> T {
            var value: T = 0
            for i in 0..<MemoryLayout<T>.size { value = value << 8 | T(bytes[offset + i]) }
            return value
        }
        return Frame(
            kind: kind,
            flags: bytes[1],
            stream: read(2, UInt16.self),
            seq: read(4, UInt32.self),
            tUs: read(8, UInt64.self),
            payload: Data(data.dropFirst(headerSize))
        )
    }
}

/// Per-kind sequence numbers for one sender: 0, 1, 2, ... wrapping from 2**32 - 1 back to 0.
public struct SeqCounter: Sendable {
    private var next: [FrameKind: UInt32] = [:]

    public init() {}

    public mutating func take(_ kind: FrameKind) -> UInt32 {
        let seq = next[kind, default: 0]
        next[kind] = seq &+ 1
        return seq
    }
}

/// Response numbers are u16 on the wire and compared modularly (serial number order).
public enum ResponseNumber {
    /// True when `a` is 1 to 32767 steps ahead of `b` modulo 2**16. Equal is not newer.
    public static func newer(_ a: Int, than b: Int) -> Bool {
        let d = (a - b) & 0xFFFF
        return d > 0 && d < 0x8000
    }
}
