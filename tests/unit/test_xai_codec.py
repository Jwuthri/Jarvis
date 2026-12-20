"""xAI realtime codec: session.update, client ids for tool outputs, and the decoder's differences from OpenAI's.

Every server event here is synthetic, written from the xAI documentation of 2026-12-19
(tests/fixtures/xai_synthetic); none was recorded from the real service.
"""

import base64
import json
import unittest
from pathlib import Path
from typing import Any

from jarvis.live import openai_codec as oc
from jarvis.live import xai_codec as xc
from jarvis.live.base import (
    AudioOut,
    Error,
    Idle,
    Ready,
    ResponseDone,
    SessionConfig,
    SpeechStarted,
    SpeechStopped,
    ToolCall,
    ToolResultRemoved,
    Transcript,
    Usage,
)

SYNTHETIC = Path(__file__).resolve().parents[1] / "fixtures" / "xai_synthetic"
SOURCE = "synthetic from the xAI documentation of 2026-12-19, never recorded from the real service"

TOOL = {
    "name": "get_weather",
    "description": "Get the current weather for a city.",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
}
CFG = SessionConfig(
    model="grok-voice-3.0",
    instructions="You are a terse voice assistant.",
    voice="eve",
    language="en-US",
    vocabulary=["Jarvis", "Landlock"],
    tools=[TOOL],
)


def load_synthetic(name: str) -> list[dict[str, Any]]:
    doc = json.loads((SYNTHETIC / f"{name}.json").read_text())
    if doc["source"] != SOURCE:
        raise AssertionError(f"{name}: unexpected source {doc['source']!r}")
    events = []
    for event in doc["events"]:
        value = event.get("delta")
        if isinstance(value, dict) and "_audio_bytes" in value:
            event = {**event, "delta": base64.b64encode(bytes(value["_audio_bytes"])).decode()}
        events.append(event)
    return events


def decode_all(decoder: oc.Decoder, events: list[dict[str, Any]]) -> list[Any]:
    out = []
    for i, event in enumerate(events):
        out.extend(decoder.decode(event, i))
    return out


def of(events: list[Any], kind: type) -> list[Any]:
    return [e for e in events if isinstance(e, kind)]


class SessionUpdateTest(unittest.TestCase):
    def test_shape_from_the_documentation(self) -> None:
        self.assertEqual(
            xc.session_update(CFG),
            {
                "type": "session.update",
                "session": {
                    "instructions": "You are a terse voice assistant.",
                    "voice": "eve",
                    "reasoning": {"effort": "high"},
                    "turn_detection": {"type": "server_vad"},
                    "audio": {
                        "input": {
                            "format": {"type": "audio/pcm", "rate": 24000},
                            "transcription": {"model": "grok-transcribe", "language_hint": "en", "keyterms": ["Jarvis", "Landlock"]},
                        },
                        "output": {"format": {"type": "audio/pcm", "rate": 24000}},
                    },
                    "tools": [{"type": "function", **TOOL}],
                },
            },
        )

    def test_options(self) -> None:
        update = xc.session_update(CFG, transcription_model=None, reasoning_effort="none")
        self.assertNotIn("model", update["session"]["audio"]["input"]["transcription"])
        self.assertEqual(update["session"]["reasoning"], {"effort": "none"})
        with self.assertRaises(ValueError):
            xc.session_update(CFG, reasoning_effort="low")
        with self.assertRaises(ValueError):
            xc.session_update(CFG, transcription_model="")

    def test_no_vocabulary_sends_no_keyterms(self) -> None:
        cfg = SessionConfig(model="grok-voice-3.0", instructions="x", voice="eve", language="fr-FR")
        transcription = xc.session_update(cfg)["session"]["audio"]["input"]["transcription"]
        self.assertEqual(transcription, {"model": "grok-transcribe", "language_hint": "fr"})

    def test_language_hint(self) -> None:
        self.assertEqual(xc.language_hint("en-US"), "en")
        self.assertEqual(xc.language_hint("ja"), "ja")
        self.assertEqual(xc.language_hint("es-mx"), "es-MX")
        self.assertEqual(xc.language_hint("pt-BR"), "pt-BR")
        for bad in ("es", "pt", "", "english", "e1-US"):
            with self.subTest(tag=bad), self.assertRaises(ValueError):
                xc.language_hint(bad)

    def test_keyterm_limits_fail_loudly(self) -> None:
        with self.assertRaises(ValueError):
            xc.session_update(SessionConfig(model="m", instructions="x", voice="eve", language="en", vocabulary=["w"] * 101))
        with self.assertRaises(ValueError):
            xc.session_update(SessionConfig(model="m", instructions="x", voice="eve", language="en", vocabulary=["w" * 51]))
        xc.session_update(SessionConfig(model="m", instructions="x", voice="eve", language="en", vocabulary=["w" * 50] * 100))

    def test_bad_tool_and_voice(self) -> None:
        with self.assertRaises(ValueError):
            xc.session_update(SessionConfig(model="m", instructions="x", voice="eve", language="en", tools=[{"name": "t"}]))
        with self.assertRaises(ValueError):
            xc.session_update(SessionConfig(model="m", instructions="x", voice="", language="en"))

    def test_connect_url(self) -> None:
        self.assertEqual(xc.connect_url("grok-voice-3.0"), "wss://api.grok.com/v1/realtime?model=grok-voice-3.0")
        self.assertEqual(xc.connect_url("a b&c"), "wss://api.grok.com/v1/realtime?model=a+b%26c")
        with self.assertRaises(ValueError):
            xc.connect_url("")

    def test_redact(self) -> None:
        self.assertEqual(xc.redact("bad key xai-AbC_12.3 and ek_abc"), "bad key <redacted> and <redacted>")


class OutputIdTest(unittest.TestCase):
    def test_function_call_output_gets_an_id(self) -> None:
        event = oc.tool_result("call_1", {"answer": 4})
        with_id = xc.with_output_id(event)
        self.assertRegex(with_id["item"]["id"], r"^fco_[0-9a-f]{16}$")
        self.assertEqual({k: v for k, v in with_id["item"].items() if k != "id"}, event["item"])
        self.assertNotIn("id", event["item"])  # the original is not changed
        self.assertNotEqual(xc.with_output_id(event)["item"]["id"], with_id["item"]["id"])

    def test_other_events_and_existing_ids_are_kept(self) -> None:
        for event in (oc.user_text("hi"), oc.response_create(), oc.audio_append(b"\x00\x00"), xc.with_output_id(oc.tool_result("c", {}))):
            with self.subTest(event=event["type"]):
                self.assertIs(xc.with_output_id(event), event)


class DecoderTest(unittest.TestCase):
    def test_plain_turn(self) -> None:
        decoder = xc.XaiDecoder()
        events = load_synthetic("plain_turn")
        out = decode_all(decoder, events)
        self.assertEqual(of(out, Ready), [Ready("sess_x1", recv_t_us=2)])
        self.assertEqual(len(of(out, SpeechStarted)), 1)
        self.assertEqual(len(of(out, SpeechStopped)), 1)
        user = [(t.text, t.final) for t in of(out, Transcript) if t.role == "user"]
        # updated carries the whole text so far and may correct it; it is never appended.
        self.assertEqual(
            user, [("What is the whether", False), ("What is the weather in Paris", False), ("What is the weather in Paris?", True)]
        )
        audio = of(out, AudioOut)
        self.assertEqual([len(a.pcm) for a in audio], [9600, 4800])  # the response.audio.delta alias counts
        self.assertEqual({a.response for a in audio}, {1})
        model = [(t.text, t.final, t.response) for t in of(out, Transcript) if t.role == "model"]
        self.assertEqual(model[-1], ("It is sunny in Paris.", True, 1))  # done without its transcript field
        self.assertEqual(of(out, ResponseDone), [ResponseDone(1, 7200, recv_t_us=22)])
        self.assertEqual(of(out, Usage), [])  # xAI documents no usage
        self.assertIsInstance(out[-1], Idle)
        self.assertEqual(dict(decoder.unknown_types), {})
        self.assertEqual(decoder._order, ["msg_x1", "msg_x2"])

    def test_tool_call(self) -> None:
        decoder = xc.XaiDecoder()
        out = decode_all(decoder, load_synthetic("tool_call"))
        self.assertEqual(of(out, ToolCall), [ToolCall("call_x1", "get_weather", {"city": "Paris"}, recv_t_us=3)])
        self.assertIsInstance(out[-1], Idle)
        self.assertTrue(decoder.has_open_calls)

    def test_cancel_without_a_response_is_ignored_and_keeps_the_request(self) -> None:
        decoder = xc.XaiDecoder()
        decoder.request_response()
        cancel_error, config_error = load_synthetic("errors")
        self.assertEqual(decoder.decode(cancel_error, 1), [])
        self.assertEqual(dict(decoder.ignored_errors), {xc.CANCEL_NOT_ACTIVE: 1})
        self.assertFalse(decoder.idle)  # the outstanding response.create still counts
        out = decoder.decode(config_error, 2)
        self.assertEqual(out, [Error("invalid_value", False, "Invalid voice: 'marin'", recv_t_us=2)])

    def test_error_messages_are_redacted(self) -> None:
        decoder = xc.XaiDecoder()
        event = {"type": "error", "error": {"type": "authentication_error", "code": "bad_key", "message": "key xai-secret1 rejected"}}
        self.assertEqual(decoder.decode(event, 1), [Error("bad_key", True, "key <redacted> rejected", recv_t_us=1)])

    def test_unheard_result_is_removed_without_an_output_echo(self) -> None:
        # The function_call_output id comes from the client, so no conversation.item.added is needed.
        decoder = xc.XaiDecoder()
        decode_all(decoder, load_synthetic("tool_call"))
        self.assertTrue(decoder.take_call("call_x1", starts_reply=True))
        output = xc.with_output_id(oc.tool_result("call_x1", {"answer": "sunny"}))
        decoder.note_sent(output)
        decoder.request_response()
        self.assertEqual(decoder.take_outgoing(), [oc.response_create()])
        decoder.decode({"type": "response.created", "response": {"id": "resp_x3"}}, 10)
        self.assertEqual(decoder.interrupt_events(0, None), [oc.response_cancel()])
        out = decoder.decode({"type": "response.done", "response": {"id": "resp_x3", "status": "cancelled"}}, 11)
        self.assertEqual(decoder.take_outgoing(), [oc.item_delete("fc_x1"), oc.item_delete(output["item"]["id"])])
        self.assertEqual(of(out, ToolResultRemoved), [ToolResultRemoved("call_x1", oc.REMOVED_REPLY_DISCARDED, recv_t_us=11)])
        # A late echo of the deleted output does not bring it back into the conversation order.
        late = {"type": "conversation.item.added", "previous_item_id": "fc_x1", "item": {"id": output["item"]["id"], "type": "function_call_output"}}
        self.assertEqual(decoder.decode(late, 12), [])
        self.assertNotIn(output["item"]["id"], decoder._order)

    def test_output_without_an_id_is_a_bug(self) -> None:
        decoder = xc.XaiDecoder()
        with self.assertRaises(ValueError):
            decoder.note_sent(oc.tool_result("call_1", {}))

    def test_discard_during_speech_sends_twice_the_assumed_vad_silence(self) -> None:
        decoder = xc.XaiDecoder()
        decoder.decode({"type": "input_audio_buffer.speech_started", "item_id": "msg_1"}, 1)
        out = decoder.interrupt_events(0, None)
        self.assertEqual(out[0], oc.audio_clear())
        self.assertEqual(out[1:], oc.silence(2 * xc.ASSUMED_VAD_SILENCE_MS))

    def test_muted_turn_updates_do_not_reach_the_session(self) -> None:
        decoder = xc.XaiDecoder()
        decoder.decode({"type": "input_audio_buffer.speech_started", "item_id": "msg_1"}, 1)
        decoder.interrupt_events(0, None)
        decoder.decode({"type": "input_audio_buffer.speech_stopped", "item_id": "msg_1"}, 2)
        update = {"type": "conversation.item.input_audio_transcription.updated", "item_id": "msg_1", "transcript": "stale"}
        self.assertEqual(decoder.decode(update, 3), [])


if __name__ == "__main__":
    unittest.main()
