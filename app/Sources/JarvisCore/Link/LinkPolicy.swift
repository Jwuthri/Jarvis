import Foundation

/// The socket's rules (the policy part of ws.js): the hello, ping period, reconnect with backoff for
/// 60 s with the same session id, and the close codes after which reconnecting cannot help.
public struct LinkPolicy: Sendable {
    public static let pingInterval = 5.0
    public static let reconnectWindow = 60.0
    static let backoffFirst = 0.5
    static let backoffMax = 5.0
    public static let clientVersion = "0.1.0"
    /// The audio engine converts to any rate; 24000 is what OpenAI Realtime takes.
    public static let micRates = [16000, 24000]

    public static let fatalCloseMessages: [Int: String] = [
        4400: "The app and the brain speak different protocol versions. Rebuild the app from the same version of the repository as the brain.",
        4401: "The brain rejected the app's access token. Quit Jarvis and open it again.",
        4403: "The brain refused the app's connection because of its address (Host or Origin).",
        4409: "Another client (for example the web page) took over this session. Close it, then click Reconnect.",
    ]

    private var attempt = 0
    private var deadline: Double?

    public init() {}

    public static func hello(token: String, sessionId: String?) -> ClientMessage {
        .hello(Hello(
            v: protocolVersion,
            token: token,
            sessionId: sessionId,
            client: ClientInfo(kind: "mac", version: clientVersion, tools: []),
            micRates: micRates
        ))
    }

    public enum AfterClose: Equatable, Sendable {
        case retry(after: Double)
        case fail(String)
    }

    /// What to do after the socket closed with `code` (nil when it failed without a close frame).
    public mutating func afterClose(code: Int?, reason: String, now: Double) -> AfterClose {
        if let code, let fatal = Self.fatalCloseMessages[code] {
            return .fail(reason.isEmpty ? fatal : "\(fatal) (brain said: \(reason))")
        }
        if deadline == nil { deadline = now + Self.reconnectWindow }
        let delay = min(Self.backoffFirst * pow(2, Double(attempt)), Self.backoffMax)
        if now + delay > deadline! {
            return .fail("Lost the connection to the brain for 60 s.")
        }
        attempt += 1
        return .retry(after: delay)
    }

    /// A welcome arrived: the next drop starts a fresh window.
    public mutating func welcomed() {
        attempt = 0
        deadline = nil
    }
}
