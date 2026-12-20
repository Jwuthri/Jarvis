//! The WebSocket session with the brain (the logic of web/ws.js): hello with the token, welcome, a ping
//! every 5 s, reconnect with the same session_id for 60 s with backoff, close-code handling, and JSON /
//! binary dispatch. Audio and images never cross the web view: this link lives in the core.
//!
//! The brain checks Host and Origin (brain/jarvis/server.py). A browser cannot lie about Origin, which is
//! why the check stops other web pages; a native client sends `Origin: http://<Host>` like the page the
//! brain serves, and proves itself with the token, as every client must.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::time::{Duration, Instant};

use futures_util::{SinkExt, StreamExt};
use jarvis_protocol::frame::{self, Kind};
use jarvis_protocol::{
    BrainMessage, ClientInfo, ClientKind, ClientMessage, PROTOCOL_VERSION, ParseError, Welcome,
    close,
};
use tokio::sync::{mpsc, watch};
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tokio_tungstenite::tungstenite::handshake::client::Request;
use tokio_tungstenite::tungstenite::http::HeaderValue;
use tokio_tungstenite::tungstenite::protocol::WebSocketConfig;
use tokio_tungstenite::tungstenite::{Bytes, Message, Utf8Bytes};

pub const PING_INTERVAL: Duration = Duration::from_secs(5);
/// Opening the socket, and the welcome after the hello, each get this long.
pub const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);
/// A socket on which the brain says nothing for this long (no pong to three pings) is dropped.
pub const SILENCE_LIMIT: Duration = Duration::from_secs(15);
pub const RECONNECT_WINDOW: Duration = Duration::from_secs(60);
const BACKOFF_FIRST_MS: u64 = 500;
const BACKOFF_MAX_MS: u64 = 5_000;
/// The brain accepts messages up to 1 MiB; its voice frames are far smaller.
const MAX_MESSAGE_BYTES: usize = 1 << 20;

pub struct LinkConfig {
    pub port: u16,
    pub token: String,
    pub version: String,
    pub mic_rates: Vec<u32>,
}

#[derive(Debug)]
pub enum LinkEvent {
    /// Welcome received: the session is open.
    Open(Box<Welcome>),
    /// Boxed: a welcome inside a message makes the type large, and events are moved often.
    Message(Box<BrainMessage>),
    /// A kind-4 voice frame: PCM16 LE at welcome.audio.out_rate.
    Voice {
        response: u16,
        payload: Bytes,
    },
    Rtt(f64),
    /// The socket closed; `was_welcomed` says whether it had a session.
    Lost {
        was_welcomed: bool,
    },
    Reconnecting {
        in_ms: u64,
    },
    /// Given up; the text tells the user what to do.
    Failed(String),
    /// Something the brain sent that this client cannot use; worth a log line, nothing more.
    Note(String),
}

/// What the user is told after a close code with which reconnecting cannot help.
pub fn fatal_message(code: u16) -> Option<&'static str> {
    match code {
        close::PROTOCOL_VERSION => Some(
            "The app and the brain speak different protocol versions. Build the app from the same version of the repository as the brain.",
        ),
        close::BAD_TOKEN => {
            Some("The brain rejected the app's access token. Restart the brain from the app.")
        }
        close::BAD_ORIGIN => {
            Some("The brain refused the app's address. This is a bug in the app: please report it.")
        }
        close::TAKEN_OVER => Some(
            "Another Jarvis window or a browser page took over this session. Close it, then click Reconnect.",
        ),
        _ => None,
    }
}

/// Retry timing: 0.5 s, doubling to 5 s, within 60 s of the first loss after a welcome.
#[derive(Clone, Debug, Default)]
pub struct Backoff {
    attempt: u32,
    deadline: Option<Instant>,
}

impl Backoff {
    pub fn welcomed(&mut self) {
        self.attempt = 0;
        self.deadline = None;
    }

    /// The delay before the next try, or None when the window has passed.
    pub fn next(&mut self, now: Instant) -> Option<Duration> {
        let deadline = *self.deadline.get_or_insert(now + RECONNECT_WINDOW);
        let delay =
            Duration::from_millis((BACKOFF_FIRST_MS << self.attempt.min(16)).min(BACKOFF_MAX_MS));
        if now + delay > deadline {
            return None;
        }
        self.attempt += 1;
        Some(delay)
    }
}

/// The handshake request: the brain's session path on 127.0.0.1, with Origin equal to http://<Host>.
pub fn request(port: u16) -> Request {
    let host = format!("127.0.0.1:{port}");
    let mut request = format!("ws://{host}/v1/session")
        .into_client_request()
        .expect("a loopback URL is valid");
    let origin = HeaderValue::from_str(&format!("http://{host}"))
        .expect("an ASCII origin is a valid header");
    request.headers_mut().insert("Origin", origin);
    request
}

fn socket_config() -> WebSocketConfig {
    WebSocketConfig::default()
        .max_message_size(Some(MAX_MESSAGE_BYTES))
        .max_frame_size(Some(MAX_MESSAGE_BYTES))
}

pub fn hello(config: &LinkConfig, session_id: Option<String>) -> ClientMessage {
    ClientMessage::Hello {
        v: PROTOCOL_VERSION,
        token: config.token.clone(),
        session_id,
        client: ClientInfo {
            kind: ClientKind::Desktop,
            version: config.version.clone(),
            tools: Vec::new(),
        },
        mic_rates: config.mic_rates.clone(),
    }
}

enum Outgoing {
    Text(String),
    Binary(Vec<u8>),
}

impl Outgoing {
    fn len(&self) -> usize {
        match self {
            Outgoing::Text(text) => text.len(),
            Outgoing::Binary(bytes) => bytes.len(),
        }
    }
}

/// The app's side of the link. Cloning shares the same link.
#[derive(Clone)]
pub struct LinkHandle {
    tx: mpsc::UnboundedSender<Outgoing>,
    queued: Arc<AtomicUsize>,
    welcomed: Arc<AtomicBool>,
    shutdown: watch::Sender<bool>,
}

impl LinkHandle {
    /// Whether a welcomed socket is open.
    pub fn is_open(&self) -> bool {
        self.welcomed.load(Ordering::Acquire)
    }

    /// Send one JSON message. False when there is no welcomed socket to send it on.
    pub fn send_json(&self, message: &ClientMessage) -> bool {
        self.send(Outgoing::Text(message.to_json()))
    }

    /// Send one binary frame. False when there is no welcomed socket.
    pub fn send_frame(&self, frame: Vec<u8>) -> bool {
        self.send(Outgoing::Binary(frame))
    }

    /// Bytes handed to the link and not yet written to the socket.
    pub fn queued_bytes(&self) -> usize {
        self.queued.load(Ordering::Acquire)
    }

    /// Close the socket and stop reconnecting.
    pub fn close(&self) {
        self.shutdown.send_replace(true);
    }

    fn send(&self, message: Outgoing) -> bool {
        if !self.is_open() {
            return false;
        }
        self.queued.fetch_add(message.len(), Ordering::AcqRel);
        self.tx.send(message).is_ok()
    }
}

/// Start the link task; events go to `events` until the link fails or is closed.
pub fn spawn(config: LinkConfig, events: mpsc::UnboundedSender<LinkEvent>) -> LinkHandle {
    let (tx, rx) = mpsc::unbounded_channel();
    let (shutdown, shutdown_rx) = watch::channel(false);
    let handle = LinkHandle {
        tx,
        queued: Arc::new(AtomicUsize::new(0)),
        welcomed: Arc::new(AtomicBool::new(false)),
        shutdown,
    };
    tokio::spawn(run(
        config,
        events,
        rx,
        handle.queued.clone(),
        handle.welcomed.clone(),
        shutdown_rx,
    ));
    handle
}

struct Ended {
    code: Option<u16>,
    reason: String,
    was_welcomed: bool,
    by_us: bool,
}

async fn run(
    config: LinkConfig,
    events: mpsc::UnboundedSender<LinkEvent>,
    mut rx: mpsc::UnboundedReceiver<Outgoing>,
    queued: Arc<AtomicUsize>,
    welcomed: Arc<AtomicBool>,
    mut shutdown: watch::Receiver<bool>,
) {
    let clock = Instant::now();
    let mut backoff = Backoff::default();
    let mut session_id: Option<String> = None;
    loop {
        let connect = tokio_tungstenite::connect_async_with_config(
            request(config.port),
            Some(socket_config()),
            true,
        );
        let ended = match tokio::time::timeout(CONNECT_TIMEOUT, connect)
            .await
            .unwrap_or_else(|_| {
                Err(tokio_tungstenite::tungstenite::Error::Io(
                    std::io::ErrorKind::TimedOut.into(),
                ))
            }) {
            Ok((socket, _response)) => {
                session(
                    &config,
                    socket,
                    &events,
                    &mut rx,
                    &queued,
                    &welcomed,
                    &mut shutdown,
                    &mut backoff,
                    &mut session_id,
                    clock,
                )
                .await
            }
            Err(err) => Ended {
                code: None,
                reason: err.to_string(),
                was_welcomed: false,
                by_us: false,
            },
        };
        welcomed.store(false, Ordering::Release);
        // Messages queued for the dead socket would arrive stale on the next one.
        while rx.try_recv().is_ok() {}
        queued.store(0, Ordering::Release);
        let _ = events.send(LinkEvent::Lost {
            was_welcomed: ended.was_welcomed,
        });
        if ended.by_us || *shutdown.borrow() {
            return;
        }
        if let Some(message) = ended.code.and_then(fatal_message) {
            let text = if ended.reason.is_empty() {
                message.to_string()
            } else {
                format!("{message} (brain said: {})", ended.reason)
            };
            let _ = events.send(LinkEvent::Failed(text));
            return;
        }
        let Some(delay) = backoff.next(Instant::now()) else {
            let _ = events.send(LinkEvent::Failed(
                "Lost the connection to the brain for 60 s. The app restarts the brain if it stopped; otherwise click Reconnect.".into(),
            ));
            return;
        };
        let _ = events.send(LinkEvent::Reconnecting {
            in_ms: delay.as_millis() as u64,
        });
        tokio::select! {
            () = tokio::time::sleep(delay) => {}
            _ = shutdown.changed() => return,
        }
    }
}

#[allow(clippy::too_many_arguments)]
async fn session<S>(
    config: &LinkConfig,
    socket: tokio_tungstenite::WebSocketStream<S>,
    events: &mpsc::UnboundedSender<LinkEvent>,
    rx: &mut mpsc::UnboundedReceiver<Outgoing>,
    queued: &AtomicUsize,
    welcomed: &AtomicBool,
    shutdown: &mut watch::Receiver<bool>,
    backoff: &mut Backoff,
    session_id: &mut Option<String>,
    clock: Instant,
) -> Ended
where
    S: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin,
{
    let (mut sink, mut stream) = socket.split();
    let mut ended = Ended {
        code: None,
        reason: String::new(),
        was_welcomed: false,
        by_us: false,
    };
    if let Err(err) = sink
        .send(Message::Text(
            hello(config, session_id.clone()).to_json().into(),
        ))
        .await
    {
        ended.reason = err.to_string();
        return ended;
    }
    let mut ping = tokio::time::interval(PING_INTERVAL);
    ping.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    let welcome_deadline = tokio::time::sleep(CONNECT_TIMEOUT);
    tokio::pin!(welcome_deadline);
    let mut last_heard = Instant::now();
    loop {
        tokio::select! {
            incoming = stream.next() => match incoming {
                Some(Ok(Message::Text(text))) => {
                    last_heard = Instant::now();
                    if let Some(welcome) = on_text(&text, events, clock) {
                        *session_id = Some(welcome.session_id.clone());
                        backoff.welcomed();
                        ended.was_welcomed = true;
                        // A message the app sent just as the previous socket died belongs to no session.
                        while rx.try_recv().is_ok() {}
                        queued.store(0, Ordering::Release);
                        welcomed.store(true, Ordering::Release);
                        ping.reset();
                        let _ = events.send(LinkEvent::Open(welcome));
                    }
                }
                Some(Ok(Message::Binary(bytes))) => {
                    last_heard = Instant::now();
                    on_binary(bytes, events);
                }
                Some(Ok(Message::Close(frame))) => {
                    if let Some(frame) = frame {
                        ended.code = Some(u16::from(frame.code));
                        ended.reason = frame.reason.as_str().to_string();
                    }
                }
                Some(Ok(_)) => {}
                Some(Err(err)) => {
                    if ended.reason.is_empty() {
                        ended.reason = err.to_string();
                    }
                    return ended;
                }
                None => return ended,
            },
            outgoing = rx.recv() => {
                let Some(outgoing) = outgoing else { return ended };
                let len = outgoing.len();
                let message = match outgoing {
                    Outgoing::Text(text) => Message::Text(Utf8Bytes::from(text)),
                    Outgoing::Binary(bytes) => Message::Binary(Bytes::from(bytes)),
                };
                let result = sink.send(message).await;
                queued.fetch_sub(len.min(queued.load(Ordering::Acquire)), Ordering::AcqRel);
                if let Err(err) = result {
                    ended.reason = err.to_string();
                    return ended;
                }
            }
            () = &mut welcome_deadline, if !ended.was_welcomed => {
                ended.reason = format!("the brain sent no welcome within {} s", CONNECT_TIMEOUT.as_secs());
                return ended;
            }
            _ = ping.tick(), if welcomed.load(Ordering::Acquire) => {
                if last_heard.elapsed() > SILENCE_LIMIT {
                    ended.reason = format!("the brain said nothing for {} s", SILENCE_LIMIT.as_secs());
                    return ended;
                }
                let ping = ClientMessage::Ping { t_us: clock.elapsed().as_micros() as u64 };
                if let Err(err) = sink.send(Message::Text(ping.to_json().into())).await {
                    ended.reason = err.to_string();
                    return ended;
                }
            }
            _ = shutdown.changed() => {
                let _ = sink.send(Message::Close(None)).await;
                ended.by_us = true;
                return ended;
            }
        }
    }
}

/// Handle one text frame; returns the welcome when it is one.
fn on_text(
    text: &str,
    events: &mpsc::UnboundedSender<LinkEvent>,
    clock: Instant,
) -> Option<Box<Welcome>> {
    match BrainMessage::parse(text) {
        Ok(BrainMessage::Welcome(welcome)) => Some(Box::new(welcome)),
        Ok(BrainMessage::Pong { t_us }) => {
            let now_us = clock.elapsed().as_micros() as u64;
            let _ = events.send(LinkEvent::Rtt(now_us.saturating_sub(t_us) as f64 / 1000.0));
            None
        }
        Ok(message) => {
            let _ = events.send(LinkEvent::Message(Box::new(message)));
            None
        }
        Err(ParseError::UnknownType(kind)) => {
            let _ = events.send(LinkEvent::Note(format!(
                "ignoring brain message \"{kind}\": this app does not handle it"
            )));
            None
        }
        Err(err) => {
            let _ = events.send(LinkEvent::Note(format!(
                "brain sent a message this app cannot read: {err}"
            )));
            None
        }
    }
}

fn on_binary(bytes: Bytes, events: &mpsc::UnboundedSender<LinkEvent>) {
    let event = match frame::decode(&bytes) {
        Ok(decoded) if decoded.header.kind == Kind::Voice => LinkEvent::Voice {
            response: decoded.header.stream,
            payload: bytes.slice(frame::HEADER_SIZE..),
        },
        Ok(decoded) => LinkEvent::Note(format!(
            "brain sent a binary frame of kind {:?}; only voice goes brain to client",
            decoded.header.kind
        )),
        Err(err) => LinkEvent::Note(format!("brain sent a bad binary frame: {err}")),
    };
    let _ = events.send(event);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backoff_doubles_to_five_seconds_within_a_minute() {
        let mut backoff = Backoff::default();
        let start = Instant::now();
        let delays: Vec<u64> = (0..6)
            .map(|_| backoff.next(start).unwrap().as_millis() as u64)
            .collect();
        assert_eq!(delays, vec![500, 1_000, 2_000, 4_000, 5_000, 5_000]);
        assert_eq!(
            backoff.next(start + Duration::from_secs(56)),
            None,
            "56 s + 5 s is past the window"
        );
        backoff.welcomed();
        assert_eq!(
            backoff
                .next(start + Duration::from_secs(120))
                .unwrap()
                .as_millis(),
            500
        );
    }

    #[test]
    fn the_request_names_a_loopback_host_and_a_matching_origin() {
        let request = request(54321);
        assert_eq!(request.uri().to_string(), "ws://127.0.0.1:54321/v1/session");
        assert_eq!(request.headers()["Host"], "127.0.0.1:54321");
        assert_eq!(request.headers()["Origin"], "http://127.0.0.1:54321");
    }

    #[test]
    fn hello_is_a_desktop_client_with_the_session_to_resume() {
        let config = LinkConfig {
            port: 1,
            token: "t".into(),
            version: "0.1.0".into(),
            mic_rates: vec![16_000, 24_000],
        };
        let json: serde_json::Value =
            serde_json::from_str(&hello(&config, Some("s-1".into())).to_json()).unwrap();
        assert_eq!(json["type"], "hello");
        assert_eq!(json["client"]["kind"], "desktop");
        assert_eq!(json["session_id"], "s-1");
        assert_eq!(json["mic_rates"], serde_json::json!([16_000, 24_000]));
        let first: serde_json::Value =
            serde_json::from_str(&hello(&config, None).to_json()).unwrap();
        assert!(first.get("session_id").is_none());
    }

    #[test]
    fn only_the_four_brain_close_codes_are_fatal() {
        for code in [4400, 4401, 4403, 4409] {
            assert!(fatal_message(code).is_some());
        }
        assert!(fatal_message(1000).is_none());
        assert!(fatal_message(1006).is_none());
    }

    #[test]
    fn voice_frames_become_voice_events() {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let header = frame::Header {
            kind: Kind::Voice,
            flags: 0,
            stream: 7,
            seq: 0,
            t_us: 0,
        };
        on_binary(Bytes::from(frame::encode(header, &[1, 2]).unwrap()), &tx);
        match rx.try_recv().unwrap() {
            LinkEvent::Voice { response, payload } => {
                assert_eq!((response, payload.as_ref()), (7, &[1u8, 2][..]))
            }
            other => panic!("{other:?}"),
        }
        let mic = frame::Header {
            kind: Kind::Mic,
            ..header
        };
        on_binary(Bytes::from(frame::encode(mic, &[]).unwrap()), &tx);
        assert!(matches!(rx.try_recv().unwrap(), LinkEvent::Note(_)));
    }
}
