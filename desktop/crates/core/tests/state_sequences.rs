//! The state model driven by recorded message sequences, as the brain sends them.

use jarvis_core::screen::ScreenRect;
use jarvis_core::state::{
    CursorDraw, Effect, LinkPhase, MediaEvent, Model, Usage, UserAction, cost_view, format_created,
};
use jarvis_protocol::frame::Kind;
use jarvis_protocol::{
    BrainMessage, ClientMessage, ConsentAccess, ControlMode, Remember, ReplyVia, SnapshotFailReason,
};

const WELCOME: &str = r#"{"type":"welcome","v":1,"session_id":"s-1","resumed":false,"provider":"openai","model":"gpt-realtime-2.1","voice":"marin",
  "audio":{"in_rate":24000,"out_rate":24000},"caps":{"video":"images","max_fps":0.5},
  "sync":{"confirms":[],"questions":[],"jobs":[],"halted":false,"pace":{"screen_fps":0.5,"camera_fps":0,"heartbeat_s":30}}}"#;

fn brain(text: &str) -> BrainMessage {
    BrainMessage::parse(text).unwrap_or_else(|err| panic!("{err}: {text}"))
}

fn welcome(text: &str) -> MediaEvent {
    match brain(text) {
        BrainMessage::Welcome(w) => MediaEvent::LinkOpen(Box::new(w)),
        other => panic!("{other:?}"),
    }
}

/// A model connected to a fresh brain session, with the welcome's effects taken.
fn connected() -> Model {
    let mut model = Model::default();
    model.on_media(MediaEvent::BrainReady, 0);
    model.on_media(welcome(WELCOME), 0);
    model.take_effects();
    model
}

/// A connected model with a live session (Start pressed and audio started).
fn live() -> Model {
    let mut model = connected();
    model.on_user(UserAction::Start, 0);
    assert_eq!(model.take_effects(), vec![Effect::StartAudio]);
    model.on_media(MediaEvent::AudioStarted, 0);
    model.take_effects();
    model.on_brain(
        brain(r#"{"type":"state","live":"listening","worker":"idle","halted":false}"#),
        0,
    );
    model.take_effects();
    model
}

fn sent(effects: &[Effect]) -> Vec<ClientMessage> {
    effects
        .iter()
        .filter_map(|e| {
            if let Effect::Send(m) = e {
                Some(m.clone())
            } else {
                None
            }
        })
        .collect()
}

#[test]
fn a_fresh_welcome_resets_voice_configures_audio_and_reports_media() {
    let mut model = Model::default();
    assert_eq!(model.view(0).badge.state, "starting");
    model.on_media(MediaEvent::BrainReady, 0);
    assert_eq!(model.view(0).badge.state, "connecting");
    model.on_media(welcome(WELCOME), 0);
    let effects = model.take_effects();
    assert!(effects.contains(&Effect::ResetVoice));
    assert!(effects.contains(&Effect::ConfigureAudio {
        in_rate: 24_000,
        out_rate: 24_000
    }));
    assert!(
        effects.contains(&Effect::DropFrames(Kind::Camera)),
        "camera_fps 0 drops queued camera frames"
    );
    let messages = sent(&effects);
    assert_eq!(messages.len(), 1);
    assert!(matches!(messages[0], ClientMessage::MediaState { .. }));
    let view = model.view(0);
    assert_eq!(view.badge.state, "off");
    assert!(view.start.enabled);
    assert!(!view.can_type);
}

#[test]
fn start_goes_live_only_after_audio_started() {
    let mut model = connected();
    model.on_user(UserAction::Start, 0);
    assert_eq!(model.view(0).start.label, "Starting...");
    assert!(!model.uploads_mic());
    model.on_media(MediaEvent::AudioStarted, 0);
    let messages = sent(&model.take_effects());
    assert!(matches!(
        messages[0],
        ClientMessage::MediaState {
            mic: jarvis_protocol::MicState::On,
            ..
        }
    ));
    assert_eq!(
        messages[1],
        ClientMessage::LiveStart {
            voice: None,
            language: None
        }
    );
    model.on_brain(
        brain(r#"{"type":"state","live":"connecting","worker":"idle","halted":false}"#),
        0,
    );
    assert!(
        model.uploads_mic(),
        "connecting keeps the audio of a voice wake"
    );
    model.on_brain(
        brain(r#"{"type":"state","live":"capped","worker":"idle","halted":false}"#),
        0,
    );
    assert!(!model.uploads_mic(), "capped drops it");
}

#[test]
fn a_failed_audio_start_shows_why() {
    let mut model = connected();
    model.on_user(UserAction::Start, 0);
    model.on_media(
        MediaEvent::AudioFailed("Microphone access is off".into()),
        0,
    );
    let view = model.view(0);
    assert_eq!(view.start.label, "Start");
    assert!(view.notice.unwrap().contains("Microphone access is off"));
}

#[test]
fn stop_while_audio_opens_closes_the_audio_again() {
    let mut model = connected();
    model.on_user(UserAction::Start, 0);
    model.on_user(UserAction::Stop, 0);
    assert!(model.take_effects().contains(&Effect::StopAudio));
    model.on_media(MediaEvent::AudioStarted, 0);
    assert_eq!(model.take_effects(), vec![Effect::StopAudio]);
    assert_eq!(model.view(0).start.label, "Start");
}

#[test]
fn transcript_partials_finals_and_cuts() {
    let mut model = live();
    for text in [
        r#"{"type":"transcript","role":"user","text":"What is two plus","final":false,"turn":4}"#,
        r#"{"type":"transcript","role":"user","text":"What is two plus two?","final":true,"turn":4}"#,
        r#"{"type":"transcript","role":"model","text":"The secret code is four","final":false,"turn":5}"#,
        r#"{"type":"transcript","role":"model","text":"The secret code","final":true,"turn":5,"cut":true}"#,
        r#"{"type":"transcript","role":"model","text":"The secret code is four, and more","final":true,"turn":5}"#,
    ] {
        model.on_brain(brain(text), 0);
    }
    let lines = model.view(0).transcript;
    assert_eq!(lines.len(), 2);
    assert_eq!(
        (lines[0].text.as_str(), lines[0].is_final),
        ("What is two plus two?", true)
    );
    assert_eq!(
        (lines[1].text.as_str(), lines[1].cut),
        ("The secret code", true),
        "a later full text does not replace a cut line"
    );
}

#[test]
fn transcript_keys_include_the_session_so_turns_can_restart() {
    let mut model = live();
    model.on_brain(
        brain(r#"{"type":"transcript","role":"model","text":"one","final":true,"turn":1}"#),
        0,
    );
    model.on_media(welcome(&WELCOME.replace("s-1", "s-2")), 0);
    model.on_brain(
        brain(r#"{"type":"transcript","role":"model","text":"two","final":true,"turn":1}"#),
        0,
    );
    assert_eq!(model.view(0).transcript.len(), 2);
}

#[test]
fn tool_status_shows_running_tools_and_errors_for_four_seconds() {
    let mut model = live();
    model.on_brain(brain(r#"{"type":"tool","call_id":"c1","name":"look_closely","phase":"start","text":"Looking"}"#), 0);
    assert_eq!(
        model.view(0).tool_status.unwrap().text,
        "Looking closely..."
    );
    model.on_brain(brain(r#"{"type":"tool","call_id":"c1","name":"look_closely","phase":"error","text":"no snapshot within 4 seconds"}"#), 1_000);
    let status = model.view(1_000).tool_status.unwrap();
    assert_eq!(
        (status.text.as_str(), status.kind),
        ("no snapshot within 4 seconds", "notice")
    );
    model.tick(5_000);
    assert_eq!(model.view(5_000).tool_status, None);
}

#[test]
fn a_write_job_needs_an_armed_allow_click_then_offers_undo() {
    let mut model = live();
    model.on_brain(brain(r#"{"type":"task","job_id":"job-5","phase":"waiting","text":"fix the test","cost_usd":0,"access":"write"}"#), 0);
    model.on_brain(brain(r#"{"type":"confirm.request","confirm_id":"c-1","job_id":"job-5","action":"worker.write","detail":"fix the test","question":"Allow?","tier":"click","expires_ms":60000}"#), 100);
    let card = &model.view(500).cards[0];
    assert!(!card.allow_enabled, "not armed in the first second");
    assert!(card.deny_enabled);
    model.on_user(
        UserAction::ConfirmReply {
            confirm_id: "c-1".into(),
            yes: true,
            via: ReplyVia::Click,
            remember: None,
        },
        500,
    );
    assert!(
        sent(&model.take_effects()).is_empty(),
        "an early click is not sent"
    );
    model.on_user(
        UserAction::ConfirmReply {
            confirm_id: "c-1".into(),
            yes: true,
            via: ReplyVia::Click,
            remember: None,
        },
        1_200,
    );
    assert_eq!(
        sent(&model.take_effects()),
        vec![ClientMessage::ConfirmReply {
            confirm_id: "c-1".into(),
            yes: true,
            via: ReplyVia::Click,
            remember: None,
        }]
    );
    assert_eq!(model.view(1_200).cards[0].status, "Allowed: starting...");
    model.on_brain(
        brain(r#"{"type":"confirm.closed","confirm_id":"c-1","outcome":"yes","by":"click"}"#),
        1_300,
    );
    assert!(model.view(1_300).cards.is_empty());
    model.on_brain(brain(r#"{"type":"task","job_id":"job-5","phase":"started","text":"fix the test","cost_usd":0,"access":"write"}"#), 1_400);
    for i in 0..7 {
        model.on_brain(brain(&format!(r#"{{"type":"task","job_id":"job-5","phase":"note","text":"step {i}","cost_usd":0.01}}"#)), 2_000);
    }
    let job = model.view(3_400).job.unwrap();
    assert_eq!(
        job.notes,
        (0..7).map(|i| format!("step {i}")).collect::<Vec<_>>(),
        "every note is kept"
    );
    assert_eq!(job.meta, "job-5 · 0:02 · est. $0.01");
    assert!(!job.dismiss, "a running job cannot be closed");
    assert!(job.stop.unwrap().enabled);
    model.on_brain(brain(r#"{"type":"task","job_id":"job-5","phase":"done","text":"Fixed.","cost_usd":0.31,"undo":true}"#), 9_400);
    let job = model.view(20_000).job.unwrap();
    assert_eq!(
        (job.state_text, job.result.as_deref()),
        ("Done", Some("Fixed."))
    );
    assert_eq!(
        job.meta, "job-5 · 0:08 · est. $0.31",
        "the time stops at the end"
    );
    assert!(job.undo.as_ref().unwrap().enabled);
    model.on_user(UserAction::TaskUndo, 20_000);
    assert_eq!(
        sent(&model.take_effects()),
        vec![ClientMessage::TaskUndo {
            job_id: "job-5".into()
        }]
    );
    assert_eq!(
        model.view(20_000).job.unwrap().undo.unwrap().label,
        "Undoing..."
    );
    model.on_brain(brain(r#"{"type":"task","job_id":"job-5","phase":"undone","text":"Undone: restored.","cost_usd":0.31}"#), 21_000);
    let job = model.view(21_000).job.unwrap();
    assert_eq!(job.undo, None);
    assert_eq!(job.undone_text.as_deref(), Some("Undone: restored."));
    assert!(job.dismiss, "an ended job's panel can be closed");
    model.on_user(UserAction::TaskDismiss, 22_000);
    assert_eq!(model.view(22_000).job, None);
    model.on_brain(brain(r#"{"type":"task","job_id":"job-6","phase":"started","text":"next","cost_usd":0,"access":"read"}"#), 80_000);
    model.on_brain(
        brain(r#"{"type":"task","job_id":"job-6","phase":"note","text":"look","cost_usd":0}"#),
        80_000,
    );
    let job = model
        .view(155_000)
        .job
        .expect("the next job opens the panel again");
    assert_eq!(job.meta, "job-6 · 1:15 · est. $0.00");
}

#[test]
fn a_failed_undo_offers_it_again() {
    let mut model = live();
    model.on_brain(brain(r#"{"type":"task","job_id":"job-5","phase":"started","text":"g","cost_usd":0,"access":"write"}"#), 0);
    model.on_brain(brain(r#"{"type":"task","job_id":"job-5","phase":"done","text":"ok","cost_usd":0,"undo":true}"#), 0);
    model.on_user(UserAction::TaskUndo, 0);
    model.on_brain(
        brain(
            r#"{"type":"error","code":"undo_failed","message":"not the last job","fatal":false}"#,
        ),
        0,
    );
    assert_eq!(
        model.view(0).job.unwrap().undo.unwrap().label,
        "Undo changes"
    );
}

#[test]
fn a_control_job_never_offers_undo_and_shows_the_banner_and_dry_run_card() {
    let mut model = live();
    model.on_brain(brain(r#"{"type":"task","job_id":"job-8","phase":"waiting","text":"open calendar","cost_usd":0,"access":"control","dry_run":true}"#), 0);
    model.on_brain(brain(r#"{"type":"confirm.request","confirm_id":"c-2","job_id":"job-8","action":"worker.control","detail":"d","question":"Allow?","tier":"click","expires_ms":60000}"#), 0);
    let card = &model.view(0).cards[0];
    assert_eq!(
        (card.title.as_deref(), card.allow_label),
        (
            Some("Jarvis asks to look at your screen (dry run)"),
            "Allow dry run"
        )
    );
    model.on_brain(brain(r#"{"type":"task","job_id":"job-8","phase":"started","text":"open calendar","cost_usd":0,"access":"control","dry_run":true}"#), 0);
    let view = model.view(0);
    assert!(
        view.control_banner
            .unwrap()
            .starts_with("Jarvis is looking at your screen. Dry run")
    );
    assert!(
        !view.share.button.enabled,
        "no window sharing while a control job runs"
    );
    model.on_brain(brain(r#"{"type":"task","job_id":"job-8","phase":"done","text":"done","cost_usd":0.05,"undo":true}"#), 0);
    assert_eq!(model.view(0).job.unwrap().undo, None);
}

#[test]
fn halt_silences_drops_cards_and_abandons_snapshots() {
    let mut model = live();
    model.on_brain(brain(r#"{"type":"confirm.request","confirm_id":"c-3","action":"worker.write","detail":"d","question":"q","tier":"click","expires_ms":60000}"#), 0);
    model.on_user(
        UserAction::Halt {
            reason: "stop button".into(),
        },
        0,
    );
    let effects = model.take_effects();
    assert_eq!(
        sent(&effects),
        vec![ClientMessage::Halt {
            reason: Some("stop button".into())
        }]
    );
    assert!(effects.contains(&Effect::FlushVoiceLocally));
    assert!(effects.contains(&Effect::AbandonSnapshots(SnapshotFailReason::CaptureFailed)));
    let view = model.view(0);
    assert!(view.cards.is_empty());
    assert!(view.resume_visible);
    assert_eq!(view.badge.text, "stopped: press Resume");
    assert!(!model.uploads_mic());
    model.on_user(
        UserAction::SendText {
            text: "hello".into(),
        },
        0,
    );
    assert!(sent(&model.take_effects()).is_empty());
    assert!(
        model
            .view(0)
            .notice
            .unwrap()
            .starts_with("Jarvis is stopped")
    );
    model.on_user(UserAction::Resume, 0);
    assert_eq!(
        sent(&model.take_effects()),
        vec![ClientMessage::Resume { reason: None }]
    );
}

#[test]
fn snapshot_requests_are_answered_at_once_when_nothing_is_shared() {
    let mut model = live();
    model.on_brain(
        brain(r#"{"type":"snapshot.request","id":9,"source":"screen"}"#),
        0,
    );
    assert_eq!(
        sent(&model.take_effects()),
        vec![ClientMessage::SnapshotFailed {
            id: 9,
            reason: SnapshotFailReason::NotSharing
        }]
    );
    model.on_user(UserAction::ShareWindow, 0);
    assert_eq!(model.take_effects(), vec![Effect::PickWindow]);
    model.on_media(
        MediaEvent::ShareStarted {
            label: "Notes".into(),
            width: 1512,
            height: 982,
        },
        0,
    );
    let messages = sent(&model.take_effects());
    assert!(matches!(
        messages[0],
        ClientMessage::MediaState {
            w: Some(1512),
            h: Some(982),
            ..
        }
    ));
    assert_eq!(model.view(0).share.label.as_deref(), Some("SHARING: Notes"));
    model.on_brain(
        brain(r#"{"type":"snapshot.request","id":10,"source":"screen"}"#),
        0,
    );
    assert_eq!(model.take_effects(), vec![Effect::TakeSnapshot(10)]);
    model.on_brain(
        brain(r#"{"type":"snapshot.request","id":11,"source":"camera"}"#),
        0,
    );
    assert_eq!(
        sent(&model.take_effects()),
        vec![ClientMessage::SnapshotFailed {
            id: 11,
            reason: SnapshotFailReason::CaptureFailed
        }]
    );
    model.on_brain(brain(r#"{"type":"snapshot.cancel","id":10}"#), 0);
    assert_eq!(model.take_effects(), vec![Effect::CancelSnapshot(10)]);
}

#[test]
fn a_share_that_arrives_after_end_session_is_stopped() {
    let mut model = live();
    model.on_user(UserAction::ShareWindow, 0);
    model.on_user(UserAction::Stop, 0);
    model.take_effects();
    model.on_media(
        MediaEvent::ShareStarted {
            label: "Notes".into(),
            width: 10,
            height: 10,
        },
        0,
    );
    assert_eq!(model.take_effects(), vec![Effect::StopShare]);
    assert!(!model.view(0).share.on);
}

#[test]
fn frames_are_accepted_only_while_sharing_live_unhalted_and_paced() {
    let mut model = live();
    assert!(!model.accepts_frame(Kind::Screen));
    model.on_user(UserAction::ShareWindow, 0);
    model.on_media(
        MediaEvent::ShareStarted {
            label: "w".into(),
            width: 1,
            height: 1,
        },
        0,
    );
    assert!(model.accepts_frame(Kind::Screen));
    model.on_brain(
        brain(r#"{"type":"capture.pace","screen_fps":0,"camera_fps":0,"heartbeat_s":30}"#),
        0,
    );
    assert!(
        model
            .take_effects()
            .contains(&Effect::DropFrames(Kind::Screen))
    );
    assert!(!model.accepts_frame(Kind::Screen));
    model.on_brain(
        brain(r#"{"type":"capture.pace","screen_fps":1,"camera_fps":0,"heartbeat_s":30}"#),
        0,
    );
    assert!(model.accepts_frame(Kind::Screen));
    model.on_brain(
        brain(r#"{"type":"state","live":"halted","worker":"idle","halted":true}"#),
        0,
    );
    assert!(
        !model.accepts_frame(Kind::Screen),
        "the spoken stop phrase halts frames too"
    );
}

#[test]
fn a_lost_socket_flushes_voice_and_a_resumed_welcome_rebuilds_cards_and_jobs() {
    let mut model = live();
    model.on_brain(
        brain(r#"{"type":"tool","call_id":"c1","name":"run_task","phase":"start","text":""}"#),
        0,
    );
    model.on_media(MediaEvent::LinkLost, 0);
    let effects = model.take_effects();
    assert!(effects.contains(&Effect::FlushVoiceLocally));
    assert!(effects.contains(&Effect::DropSnapshotsSilently));
    let view = model.view(0);
    assert_eq!(view.badge.state, "reconnecting");
    assert_eq!(
        view.tool_status, None,
        "a lost final phase must not leave the line up"
    );
    let resumed = r#"{"type":"welcome","v":1,"session_id":"s-1","resumed":true,"provider":"openai","model":"m","voice":"v",
      "audio":{"in_rate":24000,"out_rate":24000},"caps":{"video":"images","max_fps":0.5},
      "sync":{"confirms":[{"confirm_id":"c-12","job_id":"job-3","action":"worker.write","detail":"d","question":"Allow?","tier":"click","expires_ms":21000}],
      "questions":[],"jobs":[{"job_id":"job-3","state":"waiting","elapsed_s":42.5,"goal":"g"}],"halted":false,
      "pace":{"screen_fps":0.5,"camera_fps":0,"heartbeat_s":30}}}"#;
    model.on_media(welcome(resumed), 100_000);
    let effects = model.take_effects();
    assert!(
        !effects.contains(&Effect::ResetVoice),
        "a resumed session keeps its responses"
    );
    assert!(
        !sent(&effects).contains(&ClientMessage::LiveStart {
            voice: None,
            language: None
        }),
        "still live: no new live.start"
    );
    let view = model.view(100_000);
    assert_eq!(view.cards.len(), 1);
    assert_eq!(view.cards[0].status, "21 s left");
    let job = view.job.unwrap();
    assert_eq!(
        (job.state_text, job.meta.as_str()),
        ("waiting for your OK", "job-3 · 0:42")
    );
    model.tick(121_000);
    assert!(
        model.view(121_000).cards.is_empty(),
        "the card goes at its deadline"
    );
}

#[test]
fn end_session_while_disconnected_sends_live_stop_on_the_resumed_welcome() {
    let mut model = live();
    model.on_media(MediaEvent::LinkLost, 0);
    model.on_user(UserAction::Stop, 0);
    model.take_effects();
    model.on_media(
        welcome(&WELCOME.replace("\"resumed\":false", "\"resumed\":true")),
        0,
    );
    let messages = sent(&model.take_effects());
    assert_eq!(messages[0], ClientMessage::LiveStop);
}

#[test]
fn a_failed_link_stops_sharing_and_tells_the_user() {
    let mut model = live();
    model.on_user(UserAction::ShareWindow, 0);
    model.on_media(
        MediaEvent::ShareStarted {
            label: "w".into(),
            width: 1,
            height: 1,
        },
        0,
    );
    model.take_effects();
    model.on_media(MediaEvent::LinkFailed("Lost the connection".into()), 0);
    let effects = model.take_effects();
    assert!(effects.contains(&Effect::StopShare));
    let view = model.view(0);
    assert_eq!(view.badge.state, "offline");
    assert_eq!(
        view.link,
        LinkPhase::Failed {
            message: "Lost the connection".into()
        }
    );
    model.on_user(UserAction::Reconnect, 0);
    assert_eq!(model.take_effects(), vec![Effect::Reconnect]);
}

#[test]
fn memory_panel_lists_deletes_and_shows_refusals() {
    let mut model = live();
    model.on_user(UserAction::MemoryToggle, 0);
    assert_eq!(sent(&model.take_effects()), vec![ClientMessage::MemoryList]);
    assert_eq!(model.view(0).memory.status, "Loading...");
    model.on_brain(brain(r#"{"type":"memory.items","items":[{"memory_id":"m-1","text":"Prefers metric units.","source":"user_speech","created":"2026-12-18T21:04:05Z"}]}"#), 0);
    let memory = model.view(0).memory;
    assert_eq!(memory.status, "1 fact");
    assert_eq!(memory.items[0].created, "2026-12-18 21:04 UTC");
    model.on_user(
        UserAction::MemoryDelete {
            memory_id: "m-1".into(),
        },
        0,
    );
    assert_eq!(
        sent(&model.take_effects()),
        vec![ClientMessage::MemoryDelete {
            memory_id: "m-1".into()
        }]
    );
    assert!(model.view(0).memory.items[0].deleting);
    model.on_brain(brain(r#"{"type":"error","code":"control_running","message":"a control job is running","fatal":false}"#), 0);
    let memory = model.view(0).memory;
    assert_eq!(memory.status, "a control job is running");
    assert!(!memory.items[0].deleting);
}

#[test]
fn standby_offers_wake_and_capped_asks_before_resuming() {
    let mut model = live();
    model.on_brain(
        brain(r#"{"type":"state","live":"standby","worker":"idle","halted":false}"#),
        0,
    );
    let view = model.view(0);
    assert!(view.wake_visible);
    assert_eq!(view.badge.text, "asleep: speak, click or press Space");
    model.on_user(
        UserAction::Wake {
            reason: "click".into(),
        },
        0,
    );
    assert_eq!(
        sent(&model.take_effects()),
        vec![ClientMessage::Wake {
            reason: Some("click".into())
        }]
    );
    model.on_brain(brain(r#"{"type":"usage","usd_session":3.1,"usd_hour":3.1,"usd_today":3.1,"cap_hour_usd":3,"cap_day_usd":10,"estimated":true}"#), 0);
    model.on_brain(
        brain(r#"{"type":"state","live":"capped","worker":"idle","halted":false}"#),
        0,
    );
    let view = model.view(0);
    assert!(view.resume_visible);
    assert_eq!(
        view.cap_question.unwrap(),
        "Jarvis stopped at your hourly cost limit of $3.00. Resume and allow up to $3.00 more this hour?"
    );
    assert_eq!(view.cost.unwrap().level, "over");
}

#[test]
fn typed_text_is_sent_and_shown() {
    let mut model = live();
    model.on_user(
        UserAction::SendText {
            text: "  What time is it?  ".into(),
        },
        0,
    );
    assert_eq!(
        sent(&model.take_effects()),
        vec![ClientMessage::Text {
            text: "What time is it?".into()
        }]
    );
    let line = &model.view(0).transcript[0];
    assert_eq!(line.text, "What time is it?");
}

#[test]
fn the_transcript_keeps_the_newest_300_lines() {
    let mut model = live();
    for turn in 0..310 {
        model.on_brain(brain(&format!(r#"{{"type":"transcript","role":"user","text":"t{turn}","final":true,"turn":{turn}}}"#)), 0);
    }
    let lines = model.view(0).transcript;
    assert_eq!(lines.len(), 300);
    assert_eq!(lines[0].text, "t10");
}

#[test]
fn cost_view_and_created_formatting() {
    let usage = Usage {
        usd_session: 0.42,
        usd_hour: 2.5,
        usd_today: 1.37,
        cap_hour_usd: 3.0,
        cap_day_usd: 0.0,
        estimated: true,
    };
    let view = cost_view(&usage);
    assert_eq!(
        view.text,
        "est. session $0.42 · hour $2.50 of $3.00 · today $1.37 (no cap)"
    );
    assert_eq!(view.level, "warn");
    assert_eq!(
        format_created("2026-12-18T21:04:05Z"),
        "2026-12-18 21:04 UTC"
    );
    assert_eq!(format_created("yesterday"), "yesterday");
}

fn cursor_effects(effects: &[Effect]) -> Vec<Effect> {
    effects
        .iter()
        .filter(|e| matches!(e, Effect::ShowCursor(_) | Effect::HideCursor))
        .cloned()
        .collect()
}

const NOTES_CURSOR: &str = r#"{"type":"cursor","job_id":"job-9","phase":"begin","mode":"background","x":812.0,"y":344.0,"label":"click at 512, 300",
  "window":{"id":4711,"app":"Notes","bundle_id":"com.apple.Notes","x":300.0,"y":80.0,"w":900.0,"h":640.0}}"#;

#[test]
fn a_background_job_offers_allow_for_this_session_names_its_app_and_draws_its_cursor() {
    let mut model = live();
    model.on_brain(brain(r#"{"type":"task","job_id":"job-9","phase":"waiting","text":"add milk","cost_usd":0,"access":"control","app":"Notes"}"#), 0);
    model.on_brain(brain(r#"{"type":"confirm.request","confirm_id":"c-14","job_id":"job-9","action":"worker.control","detail":"add milk","question":"Allow?","tier":"click","expires_ms":60000,"options":["once","session"]}"#), 0);
    let view = model.view(0);
    assert!(view.control_busy, "a waiting control job locks the choice");
    let card = &view.cards[0];
    assert_eq!(
        (
            card.title.as_deref(),
            card.allow_label,
            card.allow_session_label
        ),
        (
            Some("Jarvis asks to work in Notes with its own cursor"),
            "Allow once",
            Some("Allow for this session")
        )
    );
    model.on_user(
        UserAction::ConfirmReply {
            confirm_id: "c-14".into(),
            yes: false,
            via: ReplyVia::Click,
            remember: Some(Remember::Session),
        },
        2_000,
    );
    assert!(
        sent(&model.take_effects()).is_empty(),
        "remember goes only with a yes"
    );
    model.on_user(
        UserAction::ConfirmReply {
            confirm_id: "c-14".into(),
            yes: true,
            via: ReplyVia::Click,
            remember: Some(Remember::Session),
        },
        2_000,
    );
    assert_eq!(
        sent(&model.take_effects()),
        vec![ClientMessage::ConfirmReply {
            confirm_id: "c-14".into(),
            yes: true,
            via: ReplyVia::Click,
            remember: Some(Remember::Session),
        }]
    );
    model.on_brain(brain(r#"{"type":"task","job_id":"job-9","phase":"started","text":"add milk","cost_usd":0,"access":"control","approval":"session"}"#), 2_100);
    let job = model.view(4_100).job.unwrap();
    assert_eq!(
        job.app_text.as_deref(),
        Some("in Notes"),
        "kept from waiting"
    );
    assert_eq!(
        job.access_text,
        "works in the background with its own cursor"
    );
    assert_eq!(
        job.meta,
        "job-9 · 0:02 · est. $0.00 · allowed for this session"
    );

    model.on_brain(brain(NOTES_CURSOR), 4_200);
    assert_eq!(
        cursor_effects(&model.take_effects()),
        vec![Effect::ShowCursor(CursorDraw {
            x: 812.0,
            y: 344.0,
            label: "click at 512, 300".into(),
            mode: ControlMode::Background,
            window: Some(ScreenRect {
                x: 300.0,
                y: 80.0,
                w: 900.0,
                h: 640.0
            }),
        })]
    );
    model.on_brain(brain(r#"{"type":"cursor","job_id":"job-1","phase":"begin","mode":"drive","x":1.0,"y":2.0,"label":"click at 1, 2"}"#), 4_300);
    assert!(
        cursor_effects(&model.take_effects()).is_empty(),
        "another job's cursor is not drawn"
    );
    model.on_brain(
        brain(r#"{"type":"task","job_id":"job-9","phase":"done","text":"Added.","cost_usd":0.1}"#),
        5_000,
    );
    assert_eq!(
        cursor_effects(&model.take_effects()),
        vec![Effect::HideCursor]
    );
    assert!(!model.view(5_000).control_busy);
    model.on_brain(brain(NOTES_CURSOR), 5_100);
    assert!(
        cursor_effects(&model.take_effects()).is_empty(),
        "an ended job draws nothing"
    );
}

#[test]
fn stop_and_a_lost_socket_hide_the_cursor() {
    let mut model = live();
    model.on_brain(brain(r#"{"type":"task","job_id":"job-9","phase":"started","text":"add milk","cost_usd":0,"access":"control","app":"Notes"}"#), 0);
    model.on_brain(brain(NOTES_CURSOR), 0);
    model.take_effects();
    model.on_user(
        UserAction::Halt {
            reason: "test".into(),
        },
        0,
    );
    assert_eq!(
        cursor_effects(&model.take_effects()),
        vec![Effect::HideCursor]
    );
    model.on_brain(brain(NOTES_CURSOR), 0);
    assert!(
        cursor_effects(&model.take_effects()).is_empty(),
        "nothing is drawn while stopped"
    );
    model.on_user(UserAction::Resume, 0);
    model.on_brain(brain(NOTES_CURSOR), 0);
    model.take_effects();
    model.on_media(MediaEvent::LinkLost, 0);
    assert_eq!(
        cursor_effects(&model.take_effects()),
        vec![Effect::HideCursor]
    );
}

#[test]
fn approvals_are_listed_and_taken_back() {
    let mut model = connected();
    model.on_brain(brain(r#"{"type":"approvals","approvals":[{"access":"control","until":"brain_stop","text":"work in Notes in the background with its own cursor","app":"Notes"},
      {"access":"write","until":"setting","text":"every write job starts without asking"}]}"#), 0);
    let approvals = model.view(0).approvals;
    assert_eq!(
        approvals
            .iter()
            .map(|a| a.text.as_str())
            .collect::<Vec<_>>(),
        vec![
            "Using the mouse and keyboard: work in Notes in the background with its own cursor (allowed until the brain stops)",
            "Changing files: every write job starts without asking (allowed by your settings)",
        ]
    );
    assert!(approvals[0].revoke.enabled);
    model.on_user(
        UserAction::ApprovalRevoke {
            access: ConsentAccess::Control,
        },
        0,
    );
    assert_eq!(
        sent(&model.take_effects()),
        vec![ClientMessage::ApprovalRevoke {
            access: Some(ConsentAccess::Control)
        }]
    );
    model.on_brain(brain(r#"{"type":"approvals","approvals":[]}"#), 0);
    assert!(model.view(0).approvals.is_empty());

    // A welcome brings the list back; a brain that stopped takes it away.
    let with_sync = WELCOME.replace(
        r#""halted":false,"pace""#,
        r#""halted":false,"approvals":[{"access":"write","until":"brain_stop","text":"change files in ~/code"}],"pace""#,
    );
    model.on_media(welcome(&with_sync), 0);
    assert_eq!(model.view(0).approvals.len(), 1);
    model.on_media(MediaEvent::BrainFailed("gone".into()), 0);
    assert!(model.view(0).approvals.is_empty());
}

#[test]
fn interrupt_is_offered_and_sent_only_while_jarvis_speaks() {
    let mut model = live();
    assert!(!model.view(0).interrupt_visible);
    model.on_user(UserAction::Interrupt, 0);
    assert!(
        sent(&model.take_effects()).is_empty(),
        "nothing to interrupt while listening"
    );
    model.on_brain(
        brain(r#"{"type":"state","live":"speaking","worker":"idle","halted":false}"#),
        0,
    );
    assert!(model.view(0).interrupt_visible);
    model.on_user(UserAction::Interrupt, 0);
    assert_eq!(
        model.take_effects(),
        vec![
            Effect::Send(ClientMessage::Interrupt),
            Effect::FlushVoiceLocally
        ],
        "the voice stops here at once too"
    );
    model.on_user(
        UserAction::Halt {
            reason: "test".into(),
        },
        0,
    );
    model.take_effects();
    assert!(!model.view(0).interrupt_visible, "STOP already silenced it");
    model.on_user(UserAction::Interrupt, 0);
    assert!(sent(&model.take_effects()).is_empty());
}
