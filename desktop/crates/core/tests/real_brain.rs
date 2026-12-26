//! The brain process and the link against the real brain with its fake backend, on 127.0.0.1.
//! They need the repository's Python environment (.venv with requirements.txt), so they are ignored by
//! default; the CI workflow creates the environment and runs them with --ignored.

use std::path::PathBuf;
use std::time::Duration;

use jarvis_core::brain::{BrainProcess, BrainSpec};
use jarvis_core::keys::ChildEnv;
use jarvis_core::link::{self, LinkConfig, LinkEvent};
use jarvis_protocol::{BrainMessage, ClientMessage, LiveState, MicState, OnOff};
use tokio::sync::mpsc;

fn repo() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .expect("repository root")
}

fn spec(name: &str) -> BrainSpec {
    let state =
        std::env::temp_dir().join(format!("jarvis-desktop-test-{name}-{}", std::process::id()));
    BrainSpec {
        repo: repo(),
        args: ["--backend", "fake", "--no-memory", "--state-dir"]
            .map(String::from)
            .into_iter()
            .chain([state.display().to_string()])
            .collect(),
        env: ChildEnv::default(),
        log_path: state.join("brain.log"),
    }
}

async fn next(
    events: &mut mpsc::UnboundedReceiver<LinkEvent>,
    mut wanted: impl FnMut(&LinkEvent) -> bool,
) -> LinkEvent {
    tokio::time::timeout(Duration::from_secs(15), async {
        loop {
            let event = events.recv().await.expect("link events");
            if wanted(&event) {
                return event;
            }
        }
    })
    .await
    .expect("event within 15 s")
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "needs the brain's Python environment; CI runs it with --ignored"]
async fn the_real_brain_welcomes_the_app_goes_live_and_halts() {
    let (brain_events, mut brain_rx) = mpsc::unbounded_channel();
    let (brain, ready) = BrainProcess::start(spec("live"), brain_events)
        .await
        .expect("brain starts");
    let (tx, mut rx) = mpsc::unbounded_channel();
    let config = LinkConfig {
        port: ready.port,
        token: ready.token.clone(),
        version: "test".into(),
        mic_rates: vec![16_000, 24_000],
    };
    let link = link::spawn(config, tx);
    let LinkEvent::Open(welcome) = next(&mut rx, |e| matches!(e, LinkEvent::Open(_))).await else {
        unreachable!()
    };
    assert_eq!(welcome.provider, "fake");
    assert!(!welcome.resumed);
    assert!(link.is_open());
    assert!(link.send_json(&ClientMessage::MediaState {
        mic: MicState::On,
        screen: OnOff::Off,
        camera: OnOff::Off,
        share: None,
        w: None,
        h: None
    }));
    assert!(link.send_json(&ClientMessage::LiveStart {
        voice: None,
        language: None
    }));
    next(&mut rx, |e| {
        matches!(
            e,
            LinkEvent::Message(message) if matches!(**message, BrainMessage::State {
                live: LiveState::Listening,
                ..
            })
        )
    })
    .await;
    assert!(link.send_json(&ClientMessage::Halt {
        reason: Some("test".into())
    }));
    next(&mut rx, |e| {
        matches!(
            e,
            LinkEvent::Message(message) if matches!(**message, BrainMessage::State { halted: true, .. })
        )
    })
    .await;
    // A ping goes out 5 s after the welcome; its pong gives the round trip.
    next(&mut rx, |e| matches!(e, LinkEvent::Rtt(ms) if *ms >= 0.0)).await;
    link.close();
    brain.stop().await;
    assert!(
        brain_rx.try_recv().is_err(),
        "a stop asked for is not reported as a crash"
    );
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "needs the brain's Python environment; CI runs it with --ignored"]
async fn a_wrong_token_fails_with_a_clear_message_and_no_retries() {
    let (brain_events, _brain_rx) = mpsc::unbounded_channel();
    let (brain, ready) = BrainProcess::start(spec("token"), brain_events)
        .await
        .expect("brain starts");
    let (tx, mut rx) = mpsc::unbounded_channel();
    let config = LinkConfig {
        port: ready.port,
        token: "wrong".into(),
        version: "test".into(),
        mic_rates: vec![24_000],
    };
    let _link = link::spawn(config, tx);
    let LinkEvent::Failed(message) = next(&mut rx, |e| {
        matches!(e, LinkEvent::Failed(_) | LinkEvent::Reconnecting { .. })
    })
    .await
    else {
        panic!("a bad token must not be retried");
    };
    assert!(message.contains("access token"), "{message}");
    brain.stop().await;
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "needs the brain's Python environment; CI runs it with --ignored"]
async fn a_brain_that_dies_is_reported_with_its_last_lines() {
    let (brain_events, mut brain_rx) = mpsc::unbounded_channel();
    let mut bad = spec("bad");
    bad.args.push("--no-such-option".into());
    let error = match BrainProcess::start(bad, brain_events).await {
        Ok(_) => panic!("an unknown option must stop the brain"),
        Err(error) => error,
    };
    assert!(error.contains("stopped before it was ready"), "{error}");
    assert!(
        error.contains("--no-such-option"),
        "argparse's message is in the tail: {error}"
    );
    assert!(brain_rx.try_recv().is_err());
}
