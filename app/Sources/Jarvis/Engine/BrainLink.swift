import Foundation
import JarvisCore
import os

/// The WebSocket session with the brain: hello with the token, welcome, ping every 5 s, reconnect with
/// the same session id and backoff for 60 s, and the close codes after which reconnecting cannot help.
///
/// Messages are decoded on the socket's own serial queue. Voice (audio.begin, kind-4 frames, audio.end,
/// audio.flush) goes straight to `voice` there, in arrival order, so main-thread work never delays
/// playback; everything else goes to the main thread.
final class BrainLink: NSObject, URLSessionWebSocketDelegate, @unchecked Sendable {
    struct Handlers {
        /// Status changes, on the main thread. `welcome` is set with `.open`.
        var status: @MainActor (LinkStatus, Welcome?) -> Void
        /// Non-voice messages, on the main thread.
        var message: @MainActor (BrainMessage) -> Void
        /// The socket closed (it may come back), on the main thread.
        var lost: @MainActor () -> Void
        /// The round trip of a ping, in ms, on the main thread.
        var rtt: @MainActor (Double) -> Void
    }

    /// The voice path, called on the socket's queue.
    protocol Voice: AnyObject, Sendable {
        func welcomed(_ welcome: Welcome)
        func voiceMessage(_ message: BrainMessage)
        func voiceFrame(_ frame: Frame)
    }

    private struct State {
        var task: URLSessionWebSocketTask?
        var welcomed = false
        var sessionId: String?
        var policy = LinkPolicy()
        var closed = false
        var failed = false
        /// Bytes handed to the socket and not yet sent.
        var buffered = 0
        var pingTimer: DispatchSourceTimer?
        var retry: DispatchWorkItem?
        var closeCode: Int?
        var closeReason = ""
    }

    private let address: BrainAddress
    private let handlers: Handlers
    private weak var voice: (any Voice)?
    private let queue = DispatchQueue(label: "jarvis.link", qos: .userInteractive)
    private let state = Locked(State())
    private let log = Logger(subsystem: BrainSettings.defaultsDomain, category: "link")
    private var session: URLSession!

    private static func makeSession(delegate: BrainLink, queue: DispatchQueue) -> URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        // A local brain: never through a proxy, no cookies or cache.
        configuration.connectionProxyDictionary = [:]
        configuration.httpCookieStorage = nil
        configuration.urlCache = nil
        configuration.timeoutIntervalForRequest = 10
        let operations = OperationQueue()
        operations.underlyingQueue = queue
        operations.maxConcurrentOperationCount = 1
        return URLSession(configuration: configuration, delegate: delegate, delegateQueue: operations)
    }

    /// `sessionId` resumes an existing brain session (Reconnect to the same brain).
    init(address: BrainAddress, sessionId: String?, voice: any Voice, handlers: Handlers) {
        self.address = address
        self.voice = voice
        self.handlers = handlers
        super.init()
        state.with { $0.sessionId = sessionId }
        session = Self.makeSession(delegate: self, queue: queue)
    }

    /// The brain session to resume after a reconnect.
    var sessionId: String? { state.with { $0.sessionId } }

    var isWelcomed: Bool { state.with { $0.welcomed } }
    var bufferedBytes: Int { state.with { $0.buffered } }

    func start() {
        onMain { $0.status(.connecting, nil) }
        queue.async { self.open() }
    }

    /// Close for good (the app quits or the brain is replaced).
    func close() {
        let task = state.with { state -> URLSessionWebSocketTask? in
            state.closed = true
            state.pingTimer?.cancel()
            state.pingTimer = nil
            state.retry?.cancel()
            state.welcomed = false
            return state.task
        }
        task?.cancel(with: .goingAway, reason: nil)
        session.invalidateAndCancel()
    }

    /// Send one JSON message on the welcomed socket. False when there is none.
    @discardableResult
    func send(_ message: ClientMessage) -> Bool {
        let text: String
        do {
            text = try MessageCoding.encode(message)
        } catch {
            log.error("could not encode \(message.type, privacy: .public): \(error.localizedDescription, privacy: .public)")
            return false
        }
        return transmit(.string(text), bytes: text.utf8.count, needsWelcome: true)
    }

    /// Send binary frames on the welcomed socket, in order. False when there is none.
    @discardableResult
    func send(frames: [Data]) -> Bool {
        for frame in frames where !transmit(.data(frame), bytes: frame.count, needsWelcome: true) { return false }
        return true
    }

    // MARK: - Socket

    private func open() {
        var request = URLRequest(url: address.sessionURL)
        // The brain accepts a socket only from Origin "http://" + Host; Host comes from the URL.
        request.setValue(address.origin, forHTTPHeaderField: "Origin")
        let task = session.webSocketTask(with: request)
        task.maximumMessageSize = 4 * 1024 * 1024
        let proceed = state.with { state -> Bool in
            guard !state.closed else { return false }
            state.task = task
            state.welcomed = false
            state.buffered = 0
            state.closeCode = nil
            state.closeReason = ""
            return true
        }
        guard proceed else { return }
        task.resume()
        receive(on: task)
    }

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask, didOpenWithProtocol protocol: String?) {
        let sessionId = state.with { $0.task === webSocketTask ? $0.sessionId : nil }
        let hello = LinkPolicy.hello(token: address.token, sessionId: sessionId)
        guard let text = try? MessageCoding.encode(hello) else { return }
        webSocketTask.send(.string(text)) { [weak self] error in
            if let error { self?.log.error("hello failed: \(error.localizedDescription, privacy: .public)") }
        }
    }

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask, didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?) {
        state.with { state in
            guard state.task === webSocketTask else { return }
            state.closeCode = closeCode.rawValue
            state.closeReason = reason.map { String(decoding: $0, as: UTF8.self) } ?? ""
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let socket = task as? URLSessionWebSocketTask else { return }
        lost(socket)
    }

    private func receive(on task: URLSessionWebSocketTask) {
        task.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let message):
                self.handle(message, from: task)
                self.receive(on: task)
            case .failure:
                // The task's completion (didCompleteWithError) comes after the close frame was read, so it
                // knows the close code; this is only a fallback if it never comes.
                self.queue.asyncAfter(deadline: .now() + 1) { self.lost(task) }
            }
        }
    }

    private func handle(_ message: URLSessionWebSocketTask.Message, from task: URLSessionWebSocketTask) {
        guard state.with({ $0.task === task }) else { return }
        switch message {
        case .string(let text):
            let decoded: BrainMessage
            do {
                decoded = try MessageCoding.decode(text)
            } catch {
                log.error("the brain sent a message this client cannot read: \(String(describing: error), privacy: .public)")
                // Without a welcome nothing works; say so instead of waiting forever.
                if text.contains("\"type\":\"welcome\"") { fail("The brain's welcome could not be read: \(error)") }
                return
            }
            route(decoded)
        case .data(let data):
            do {
                let frame = try Frame.decode(data)
                guard frame.kind == .voice else {
                    log.error("the brain sent a binary frame of kind \(frame.kind.rawValue); only voice goes brain to client")
                    return
                }
                voice?.voiceFrame(frame)
            } catch {
                log.error("the brain sent a bad binary frame: \(String(describing: error), privacy: .public)")
            }
        @unknown default:
            break
        }
    }

    private func route(_ message: BrainMessage) {
        switch message {
        case .welcome(let welcome):
            state.with { state in
                state.welcomed = true
                state.sessionId = welcome.sessionId
                state.policy.welcomed()
            }
            // Before any audio of the new session: a new brain session numbers its responses from 1.
            voice?.welcomed(welcome)
            startPing()
            onMain { $0.status(.open, welcome) }
        case .pong(let clock):
            let rtt = Double(Self.monotonicMicros() - clock.tUs) / 1000
            onMain { $0.rtt(rtt) }
        case .audioBegin, .audioEnd, .audioFlush:
            voice?.voiceMessage(message)
        default:
            onMain { $0.message(message) }
        }
    }

    private func lost(_ task: URLSessionWebSocketTask) {
        let outcome = state.with { state -> (wasCurrent: Bool, after: LinkPolicy.AfterClose?) in
            guard state.task === task else { return (false, nil) }
            state.task = nil
            state.welcomed = false
            state.buffered = 0
            state.pingTimer?.cancel()
            state.pingTimer = nil
            if state.closed || state.failed { return (true, nil) }
            let code = state.closeCode ?? (task.closeCode == .invalid ? nil : task.closeCode.rawValue)
            let reason = state.closeReason.isEmpty ? (task.closeReason.map { String(decoding: $0, as: UTF8.self) } ?? "") : state.closeReason
            let after = state.policy.afterClose(code: code, reason: reason, now: Date().timeIntervalSince1970)
            if case .fail = after { state.failed = true }
            return (true, after)
        }
        guard outcome.wasCurrent else { return }
        task.cancel()
        onMain { $0.lost() }
        switch outcome.after {
        case .retry(let delay):
            onMain { $0.status(.reconnecting(inSeconds: delay), nil) }
            let work = DispatchWorkItem { [weak self] in self?.open() }
            state.with { $0.retry = work }
            queue.asyncAfter(deadline: .now() + delay, execute: work)
        case .fail(let message):
            onMain { $0.status(.failed(message), nil) }
        case nil:
            break
        }
    }

    /// Give up on this brain: the welcome cannot be read.
    private func fail(_ message: String) {
        let task = state.with { state -> URLSessionWebSocketTask? in
            state.failed = true
            state.welcomed = false
            return state.task
        }
        task?.cancel(with: .protocolError, reason: nil)
        onMain { $0.status(.failed(message), nil) }
    }

    private func transmit(_ message: URLSessionWebSocketTask.Message, bytes: Int, needsWelcome: Bool) -> Bool {
        let task = state.with { state -> URLSessionWebSocketTask? in
            guard let task = state.task, !needsWelcome || state.welcomed else { return nil }
            state.buffered += bytes
            return task
        }
        guard let task else { return false }
        task.send(message) { [weak self] error in
            guard let self else { return }
            self.state.with { state in
                if state.task === task { state.buffered = max(0, state.buffered - bytes) }
            }
            if let error { self.log.debug("send failed: \(error.localizedDescription, privacy: .public)") }
        }
        return true
    }

    private func startPing() {
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + LinkPolicy.pingInterval, repeating: LinkPolicy.pingInterval, leeway: .milliseconds(100))
        timer.setEventHandler { [weak self] in
            self?.send(.ping(Clock(tUs: Int(Self.monotonicMicros()))))
        }
        state.with { state in
            state.pingTimer?.cancel()
            state.pingTimer = timer
        }
        timer.resume()
    }

    private func onMain(_ body: @escaping @MainActor (Handlers) -> Void) {
        DispatchQueue.main.async { [weak self] in
            guard let self, !self.state.with({ $0.closed }) else { return }
            MainActor.assumeIsolated { body(self.handlers) }
        }
    }

    /// This process's monotonic clock in microseconds, for pings and frame headers.
    static func monotonicMicros() -> Int {
        Int(clock_gettime_nsec_np(CLOCK_UPTIME_RAW) / 1000)
    }
}
