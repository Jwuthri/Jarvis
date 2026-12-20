import os

/// A value behind an unfair lock, for state shared between the main thread, the I/O queue, the socket's
/// queue and the audio threads. Critical sections are short and never block on anything else.
final class Locked<Value>: @unchecked Sendable {
    private let lock = OSAllocatedUnfairLock()
    private var value: Value

    init(_ value: Value) { self.value = value }

    @discardableResult
    func with<Result>(_ body: (inout Value) throws -> Result) rethrows -> Result {
        lock.lock()
        defer { lock.unlock() }
        return try body(&value)
    }
}
