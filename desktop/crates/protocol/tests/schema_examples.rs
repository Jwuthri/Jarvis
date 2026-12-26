//! Every example in protocol/jarvis.v1.json parses into these types and serialises back to the same
//! JSON, so the Rust types and the schema cannot drift apart unnoticed.

use jarvis_protocol::{BrainMessage, ClientMessage, ParseError};
use serde_json::Value;

const SCHEMA: &str = include_str!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../../protocol/jarvis.v1.json"
));

/// The settings family: this app has no settings screen yet, so it neither sends nor reads them (a
/// brain's settings messages are logged and dropped as unknown).
const NOT_HANDLED: [&str; 3] = ["settings.apply", "settings", "settings.result"];

#[test]
fn the_settings_family_is_unknown_to_this_client() {
    for kind in ["settings", "settings.result"] {
        assert!(matches!(
            BrainMessage::parse(&format!(r#"{{"type":"{kind}"}}"#)),
            Err(ParseError::UnknownType(_))
        ));
    }
}

fn schema() -> Value {
    serde_json::from_str(SCHEMA).expect("the protocol document is JSON")
}

/// The names of the message definitions listed under clientMessage or brainMessage.
fn message_defs(schema: &Value, root: &str) -> Vec<String> {
    schema["$defs"][root]["oneOf"]
        .as_array()
        .expect("oneOf list")
        .iter()
        .map(|entry| {
            entry["$ref"]
                .as_str()
                .expect("$ref")
                .trim_start_matches("#/$defs/")
                .to_string()
        })
        .collect()
}

fn examples<'a>(schema: &'a Value, def: &str) -> &'a [Value] {
    schema["$defs"][def]["examples"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default()
}

/// Numbers compared as f64, so 30 and 30.0 are the same value.
fn normalise(value: &Value) -> Value {
    match value {
        Value::Number(n) => serde_json::json!(n.as_f64().expect("finite number")),
        Value::Array(items) => Value::Array(items.iter().map(normalise).collect()),
        Value::Object(map) => {
            Value::Object(map.iter().map(|(k, v)| (k.clone(), normalise(v))).collect())
        }
        other => other.clone(),
    }
}

#[test]
fn every_client_example_round_trips() {
    let schema = schema();
    let defs = message_defs(&schema, "clientMessage");
    assert_eq!(
        defs.len(),
        25,
        "client message count changed: update ClientMessage"
    );
    for def in defs
        .into_iter()
        .filter(|def| !NOT_HANDLED.contains(&def.as_str()))
    {
        let list = examples(&schema, &def);
        assert!(!list.is_empty(), "{def} has no examples");
        for example in list {
            let message: ClientMessage = serde_json::from_value(example.clone())
                .unwrap_or_else(|err| panic!("{def}: {err}\n{example}"));
            let back = serde_json::to_value(&message).expect("serialise");
            assert_eq!(
                normalise(&back),
                normalise(example),
                "{def} does not round-trip"
            );
        }
    }
}

#[test]
fn every_brain_example_round_trips() {
    let schema = schema();
    let defs = message_defs(&schema, "brainMessage");
    assert_eq!(
        defs.len(),
        28,
        "brain message count changed: update BrainMessage"
    );
    for def in defs
        .into_iter()
        .filter(|def| !NOT_HANDLED.contains(&def.as_str()))
    {
        let list = examples(&schema, &def);
        assert!(!list.is_empty(), "{def} has no examples");
        for example in list {
            let message = BrainMessage::parse(&example.to_string())
                .unwrap_or_else(|err| panic!("{def}: {err}\n{example}"));
            let back = serde_json::to_value(&message).expect("serialise");
            assert_eq!(
                normalise(&back),
                normalise(example),
                "{def} does not round-trip"
            );
        }
    }
}

#[test]
fn welcome_sync_examples_parse_inside_a_welcome() {
    let schema = schema();
    let welcome = examples(&schema, "welcome")[0].clone();
    for sync in examples(&schema, "welcome.sync") {
        let mut message = welcome.clone();
        message["sync"] = sync.clone();
        BrainMessage::parse(&message.to_string()).unwrap_or_else(|err| panic!("{err}\n{sync}"));
    }
}

#[test]
fn the_desktop_kind_is_in_the_schema() {
    let schema = schema();
    let kinds = &schema["$defs"]["hello"]["properties"]["client"]["properties"]["kind"]["enum"];
    assert!(
        kinds
            .as_array()
            .expect("enum")
            .iter()
            .any(|k| k == "desktop")
    );
}

#[test]
fn unknown_fields_are_ignored() {
    let message =
        BrainMessage::parse(r#"{"type":"pong","t_us":5,"added_later":true}"#).expect("parse");
    assert_eq!(message, BrainMessage::Pong { t_us: 5 });
}

#[test]
fn unknown_types_and_bad_messages_are_told_apart() {
    assert!(
        matches!(BrainMessage::parse(r#"{"type":"dance"}"#), Err(ParseError::UnknownType(kind)) if kind == "dance")
    );
    assert!(matches!(
        BrainMessage::parse("[1]"),
        Err(ParseError::NotAMessage(_))
    ));
    assert!(matches!(
        BrainMessage::parse("{"),
        Err(ParseError::NotAMessage(_))
    ));
    assert!(matches!(
        BrainMessage::parse(r#"{"type":"pong"}"#),
        Err(ParseError::Invalid { .. })
    ));
    assert!(matches!(
        BrainMessage::parse(r#"{"type":"audio.begin","response":65536}"#),
        Err(ParseError::Invalid { .. })
    ));
}

#[test]
fn transcript_cut_defaults_to_false() {
    let message = BrainMessage::parse(
        r#"{"type":"transcript","role":"model","text":"Four.","final":true,"turn":5}"#,
    )
    .expect("parse");
    assert!(matches!(
        message,
        BrainMessage::Transcript {
            cut: false,
            is_final: true,
            turn: 5,
            ..
        }
    ));
}
