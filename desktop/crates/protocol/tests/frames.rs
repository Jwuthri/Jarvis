//! The frame codec against tests/fixtures/wire_frames.json (made by brain/jarvis/wire.py) and the
//! x-binary examples of protocol/jarvis.v1.json.

use jarvis_protocol::frame::{self, FrameError, Header, Kind, response_newer};
use serde_json::Value;

const FIXTURES: &str = include_str!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../../tests/fixtures/wire_frames.json"
));
const SCHEMA: &str = include_str!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../../protocol/jarvis.v1.json"
));

fn hex(text: &str) -> Vec<u8> {
    assert!(text.len().is_multiple_of(2));
    (0..text.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&text[i..i + 2], 16).expect("hex"))
        .collect()
}

fn check(case: &Value) {
    let name = case
        .get("name")
        .and_then(Value::as_str)
        .unwrap_or("example");
    let header = Header {
        kind: Kind::from_u8(case["kind"].as_u64().unwrap() as u8).expect("known kind"),
        flags: case["flags"].as_u64().unwrap() as u8,
        stream: case["stream"].as_u64().unwrap() as u16,
        seq: case["seq"].as_u64().unwrap() as u32,
        t_us: case["t_us"].as_str().unwrap().parse().unwrap(),
    };
    let payload = hex(case["payload_hex"].as_str().unwrap());
    let bytes = hex(case["frame_hex"].as_str().unwrap());
    assert_eq!(
        frame::encode(header, &payload).unwrap(),
        bytes,
        "{name}: encode"
    );
    let decoded = frame::decode(&bytes).unwrap();
    assert_eq!(decoded.header, header, "{name}: decode header");
    assert_eq!(
        decoded.payload,
        payload.as_slice(),
        "{name}: decode payload"
    );
}

#[test]
fn brain_fixtures_encode_and_decode() {
    let fixtures: Value = serde_json::from_str(FIXTURES).unwrap();
    let frames = fixtures["frames"].as_array().unwrap();
    assert!(frames.len() >= 9);
    frames.iter().for_each(check);
}

#[test]
fn schema_examples_encode_and_decode() {
    let schema: Value = serde_json::from_str(SCHEMA).unwrap();
    let examples = schema["x-binary"]["examples"].as_array().unwrap();
    assert!(!examples.is_empty());
    examples.iter().for_each(check);
}

#[test]
fn decode_rejects_short_and_unknown() {
    assert_eq!(frame::decode(&[1; 15]), Err(FrameError::Short(15)));
    let mut bytes = vec![0u8; 16];
    bytes[0] = 9;
    assert_eq!(frame::decode(&bytes), Err(FrameError::UnknownKind(9)));
}

#[test]
fn decode_keeps_reserved_flags_but_encode_refuses_them() {
    let mut bytes = vec![0u8; 16];
    bytes[0] = 4;
    bytes[1] = 0x80 | 1;
    assert_eq!(frame::decode(&bytes).unwrap().header.flags, 0x81);
    let header = Header {
        kind: Kind::Mic,
        flags: 4,
        stream: 0,
        seq: 0,
        t_us: 0,
    };
    assert_eq!(
        frame::encode(header, &[]),
        Err(FrameError::ReservedFlags(4))
    );
}

#[test]
fn response_order_is_modular() {
    assert!(response_newer(1, 0));
    assert!(!response_newer(0, 0));
    assert!(!response_newer(0, 1));
    assert!(response_newer(0, 65535));
    assert!(response_newer(0x7fff, 0));
    assert!(!response_newer(0x8000, 0));
}
