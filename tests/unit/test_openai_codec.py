"""OpenAI Realtime codec: encoders against recordings of the real API, decoder against recordings and synthetic events."""

import base64
import copy
import json
import unittest
from pathlib import Path
from typing import Any

from jarvis.live import openai_codec as codec
from jarvis.live.base import (
    AudioOut,
    Error,
    Idle,
    Interrupted,
    Ready,
    ResponseDone,
    SessionConfig,
    SpeechStarted,
    SpeechStopped,
    ToolCall,
    ToolCancel,
    ToolResultRemoved,
    Transcript,
    Usage,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
RECORDINGS = FIXTURES / "openai_events"
SYNTHETIC = FIXTURES / "openai_synthetic"
RAW_RESULTS = Path(__file__).resolve().parents[1] / "live" / "results"  # raw logs of live runs, read only; not in the repository
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 60

PROBE_TOOL = {
    "name": "get_weather",
    "description": "Get the current weather for a city.",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
}
PROBE_CFG = SessionConfig(
    model="gpt-realtime-2.1",
    instructions="You are a terse voice assistant. Answer in one short sentence.",
    voice="marin",
    language="en-US",
    tools=[PROBE_TOOL],
)


def _restore_audio(event: dict[str, Any]) -> dict[str, Any]:
    """Recordings store audio as {"_audio_bytes": N}; put back N zero bytes as base64."""
    out = dict(event)
    for key in ("delta", "audio"):
        value = out.get(key)
        if isinstance(value, dict) and "_audio_bytes" in value:
            out[key] = base64.b64encode(bytes(value["_audio_bytes"])).decode()
    return out


def load_recording(name: str, direction: str = "out") -> list[dict[str, Any]]:
    """Events of one direction from a recording of the real API, with audio restored."""
    with (RECORDINGS / f"{name}.jsonl").open() as f:
        lines = [json.loads(line) for line in f]
    return [_restore_audio(d["event"]) for d in lines if d["dir"] == direction]


def load_raw(name: str) -> list[dict[str, Any]]:
    """Both directions of a raw provider log (``dir`` "out": server events, "in": client events)."""
    path = RAW_RESULTS / f"m1-live-{name}-raw.jsonl"
    if not path.exists():
        raise unittest.SkipTest(f"needs the raw log {path.name} of a live run, which is not in the repository")
    with path.open() as f:
        return [{"dir": d["dir"], "event": _restore_audio(d["event"])} for d in map(json.loads, f)]


def server_events_around(raw: list[dict[str, Any]], client_type: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Server events before and after the first client event of ``client_type`` in a raw log."""
    split = next(i for i, d in enumerate(raw) if d["dir"] == "in" and d["event"]["type"] == client_type)
    before = [d["event"] for d in raw[:split] if d["dir"] == "out"]
    after = [d["event"] for d in raw[split:] if d["dir"] == "out"]
    return before, after


def load_synthetic(name: str) -> list[dict[str, Any]]:
    doc = json.loads((SYNTHETIC / f"{name}.json").read_text())
    if doc["source"] != "synthetic from documentation, replace with a real recording":
        raise AssertionError(f"{name}: unexpected source {doc['source']!r}")
    return [_restore_audio(e) for e in doc["events"]]


def decode_all(decoder: codec.Decoder, events: list[dict[str, Any]]) -> list[Any]:
    out = []
    for i, event in enumerate(events):
        out.extend(decoder.decode(event, i))
    return out


def audio_samples(events: list[dict[str, Any]], response_id: str | None = None) -> int:
    return sum(
        len(base64.b64decode(e["delta"])) // 2
        for e in events
        if e["type"] == "response.output_audio.delta" and (response_id is None or e["response_id"] == response_id)
    )


class EncoderTest(unittest.TestCase):
    def test_session_update_is_the_probe_shape_plus_config(self) -> None:
        recorded = next(e for e in load_recording("tool_call", "in") if e["type"] == "session.update")
        expected = copy.deepcopy(recorded)
        expected["session"]["audio"]["input"]["transcription"]["language"] = "en"
        expected["session"]["audio"]["input"]["transcription"]["model"] = "gpt-live-transcribe"
        self.assertEqual(recorded["session"]["audio"]["input"]["turn_detection"], {"type": "server_vad"})
        self.assertEqual(codec.session_update(PROBE_CFG), expected)

    def test_default_transcription_model_is_gpt_live_transcribe(self) -> None:
        session = codec.session_update(PROBE_CFG)["session"]
        self.assertEqual(session["audio"]["input"]["transcription"]["model"], "gpt-live-transcribe")
        with self.assertRaisesRegex(ValueError, "transcription_model"):
            codec.session_update(PROBE_CFG, transcription_model="")

    def test_turn_detection_sends_only_the_options_that_are_set(self) -> None:
        def sent(td: codec.TurnDetection) -> dict[str, Any]:
            return codec.session_update(PROBE_CFG, turn_detection=td)["session"]["audio"]["input"]["turn_detection"]

        self.assertEqual(sent(codec.TurnDetection()), {"type": "server_vad"})
        self.assertEqual(
            sent(codec.TurnDetection(silence_duration_ms=300, threshold=0.6, prefix_padding_ms=200)),
            {"type": "server_vad", "threshold": 0.6, "prefix_padding_ms": 200, "silence_duration_ms": 300},
        )
        self.assertEqual(sent(codec.TurnDetection(type="semantic_vad")), {"type": "semantic_vad"})
        self.assertEqual(
            sent(codec.TurnDetection(type="semantic_vad", eagerness="high")), {"type": "semantic_vad", "eagerness": "high"}
        )

    def test_turn_detection_field_names_match_the_server_echo(self) -> None:
        recorded = next(e for e in load_recording("plain_turn") if e["type"] == "session.updated")
        echoed = recorded["session"]["audio"]["input"]["turn_detection"]
        server = codec.TurnDetection(silence_duration_ms=500, threshold=0.5, prefix_padding_ms=300).to_json()
        self.assertTrue(set(server) <= set(echoed), f"{set(server) - set(echoed)} not in the server's echo")
        self.assertEqual({k: echoed[k] for k in server}, server)  # the server defaults, as echoed

    def test_turn_detection_rejects_bad_options(self) -> None:
        bad = [
            {"type": "push_to_talk"},
            {"type": "semantic_vad", "silence_duration_ms": 300},
            {"type": "semantic_vad", "threshold": 0.5},
            {"eagerness": "high"},
            {"type": "semantic_vad", "eagerness": "eager"},
            {"silence_duration_ms": 0},
            {"silence_duration_ms": -1},
            {"silence_duration_ms": 1.5},
            {"prefix_padding_ms": -5},
            {"threshold": 1.5},
            {"threshold": True},
        ]
        for options in bad:
            with self.subTest(options), self.assertRaises(ValueError):
                codec.TurnDetection(**options)

    def test_session_update_options_and_vocabulary(self) -> None:
        cfg = SessionConfig(
            model="gpt-realtime-2.1-mini",
            instructions="x",
            voice="cedar",
            language="fr",
            vocabulary=["Jarvis", "gizmo"],
        )
        session = codec.session_update(
            cfg, turn_detection=codec.TurnDetection(type="semantic_vad"), transcription_model="gpt-transcribe"
        )["session"]
        self.assertEqual(session["model"], "gpt-realtime-2.1-mini")
        self.assertEqual(session["audio"]["output"]["voice"], "cedar")
        self.assertEqual(session["audio"]["input"]["turn_detection"], {"type": "semantic_vad"})
        self.assertEqual(
            session["audio"]["input"]["transcription"],
            {"model": "gpt-transcribe", "language": "fr", "prompt": "Vocabulary: Jarvis, gizmo."},
        )
        self.assertEqual(session["tools"], [])

    def test_session_update_rejects_bad_config(self) -> None:
        with self.assertRaisesRegex(ValueError, "language"):
            codec.session_update(SessionConfig(model="m", instructions="", voice="v", language="english"))
        with self.assertRaisesRegex(ValueError, "parameters"):
            codec.session_update(
                SessionConfig(
                    model="m", instructions="", voice="v", language="en", tools=[{"name": "t", "description": "d"}]
                )
            )

    def test_audio_append(self) -> None:
        event = codec.audio_append(b"\x01\x02\x03\x04")
        self.assertEqual(event["type"], "input_audio_buffer.append")
        self.assertEqual(base64.b64decode(event["audio"]), b"\x01\x02\x03\x04")
        with self.assertRaisesRegex(ValueError, "even"):
            codec.audio_append(b"\x01")

    def test_text_items(self) -> None:
        recorded = next(e for e in load_recording("typed_text", "in") if e["type"] == "conversation.item.create")
        self.assertEqual(codec.user_text("Say the word ready."), recorded)
        notify = codec.notify_text("[task 1 done]")
        self.assertEqual(notify["item"]["role"], "system")
        self.assertEqual(notify["item"]["content"], [{"type": "input_text", "text": "[task 1 done]"}])

    def test_assistant_text_has_the_measured_shape(self) -> None:
        # The candidate fix, accepted 3 of 3 times by the server.
        self.assertEqual(
            codec.assistant_text("The", "item_u1"),
            {
                "type": "conversation.item.create",
                "previous_item_id": "item_u1",
                "item": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "The"}]},
            },
        )
        self.assertNotIn("previous_item_id", codec.assistant_text("The", None))
        self.assertEqual(codec.audio_clear(), {"type": "input_audio_buffer.clear"})

    def test_image_item(self) -> None:
        item_id, event = codec.image_item(JPEG)
        self.assertRegex(item_id, r"^img_[0-9a-f]{16}$")
        self.assertLessEqual(len(item_id), 32)
        self.assertEqual(event["item"]["id"], item_id)
        content = event["item"]["content"]
        self.assertEqual(content[0]["type"], "input_image")
        self.assertEqual(base64.b64decode(content[0]["image_url"].removeprefix("data:image/jpeg;base64,")), JPEG)
        self.assertNotEqual(codec.image_item(JPEG)[0], item_id)
        with self.assertRaisesRegex(ValueError, "JPEG"):
            codec.image_item(b"\x89PNG\r\n")

    def test_control_events_match_recordings(self) -> None:
        sent = load_recording("image_item", "in") + load_recording("barge_in", "in") + load_recording("tool_call", "in")
        by_type = {e["type"]: e for e in sent}
        self.assertEqual(
            codec.item_delete(by_type["conversation.item.delete"]["item_id"]), by_type["conversation.item.delete"]
        )
        recorded_truncate = by_type["conversation.item.truncate"]
        self.assertEqual(codec.truncate(recorded_truncate["item_id"], 400), recorded_truncate)
        self.assertEqual(codec.response_create(), by_type["response.create"])
        self.assertEqual(codec.response_cancel(), by_type["response.cancel"])
        output = next(
            e for e in sent if e["type"] == "conversation.item.create" and e["item"]["type"] == "function_call_output"
        )
        result = {"city": "Paris", "condition": "light snow", "temperature_c": -3}
        self.assertEqual(codec.tool_result(output["item"]["call_id"], result), output)
        with self.assertRaises(ValueError):
            codec.truncate("item", -1)

    def test_redact(self) -> None:
        self.assertEqual(
            codec.redact("key ek_abc123XYZ and sk-proj-zz and eyJhbG.x.y end"),
            "key <redacted> and <redacted> and <redacted> end",
        )


class RecordedTurnTest(unittest.TestCase):
    def test_plain_turn(self) -> None:
        events = load_recording("plain_turn")
        decoder = codec.Decoder()
        out = decode_all(decoder, events)
        kinds = [type(e) for e in out]
        self.assertIsInstance(out[0], Ready)
        self.assertEqual(out[0].session_id, events[0]["session"]["id"])
        self.assertEqual(kinds[1:3], [SpeechStarted, SpeechStopped])
        self.assertEqual(kinds[-3:], [ResponseDone, Usage, Idle])
        audio = [e for e in out if isinstance(e, AudioOut)]
        self.assertTrue(audio)
        self.assertEqual({a.response for a in audio}, {1})
        total = audio_samples(events)
        self.assertEqual(sum(len(a.pcm) // 2 for a in audio), total)
        self.assertEqual(out[-3], ResponseDone(1, total, recv_t_us=out[-3].recv_t_us))
        user = [e for e in out if isinstance(e, Transcript) and e.role == "user"]
        self.assertTrue(all(not e.final for e in user[:-1]))
        self.assertEqual(user[-1].text, "What is 2 plus 2? Answer in one short sentence.")
        self.assertTrue(user[-1].final)
        self.assertEqual(user[-2].text, user[-1].text.rstrip())  # partials are cumulative
        model = [e for e in out if isinstance(e, Transcript) and e.role == "model"]
        self.assertEqual((model[-1].text, model[-1].final, model[-1].response), ("Two plus two equals four.", True, 1))
        self.assertTrue(all(e.response == 1 for e in model))
        usage = out[-2]
        self.assertEqual(usage.context_tokens, 64)
        self.assertEqual(
            usage.tokens_by_modality,
            {
                "text_in": 28,
                "audio_in": 36,
                "image_in": 0,
                "cached_in": 0,
                "text_out": 26,
                "audio_out": 41,
                "reasoning_out": 8,
            },
        )
        self.assertEqual(dict(decoder.unknown_types), {})
        self.assertTrue(decoder.idle)

    def test_model_transcript_waits_for_first_audio(self) -> None:
        out = decode_all(codec.Decoder(), load_recording("plain_turn"))
        first_audio = next(i for i, e in enumerate(out) if isinstance(e, AudioOut))
        first_model = next(i for i, e in enumerate(out) if isinstance(e, Transcript) and e.role == "model")
        self.assertEqual(first_model, first_audio + 1)
        self.assertEqual(out[first_model].text, "Two plus two")

    def test_barge_in_during_generation(self) -> None:
        events = load_recording("barge_in")
        decoder = codec.Decoder()
        out = decode_all(decoder, events)
        terminal = [e for e in out if isinstance(e, (Interrupted, ResponseDone))]
        self.assertEqual([type(e) for e in terminal], [Interrupted, ResponseDone])
        self.assertEqual(terminal[0].response, 1)
        second = next(
            e["response"]["id"]
            for e in events
            if e["type"] == "response.done" and e["response"]["status"] == "completed"
        )
        self.assertEqual(terminal[1].total_samples, audio_samples(events, second))
        self.assertEqual(terminal[1].response, 2)
        self.assertEqual(sum(isinstance(e, SpeechStarted) for e in out), 2)
        # The recording ends with response.cancel and no active response: an expected race, not an error.
        self.assertFalse([e for e in out if isinstance(e, Error)])
        self.assertEqual(dict(decoder.ignored_errors), {"response_cancel_not_active": 1})
        self.assertEqual(dict(decoder.unknown_types), {})

    def test_barge_in_rewrites_the_cut_response_at_its_done(self) -> None:
        # Recorded order: speech_started, then the response's done 37 ms later. 12 words were generated
        # with 2.8 s of audio, so the transcript ran ahead of the audio; at most 1.8 spoken units per
        # heard second after the first 0.3 s are kept.
        events = load_recording("barge_in")
        user, assistant = "item_EFAGv13Lm3vzY9ugnWVp0", "item_rEtvVYy9E1uoYlNikURjJ"
        speech = [i for i, e in enumerate(events) if e["type"] == "input_audio_buffer.speech_started"]
        first_done = next(i for i, e in enumerate(events) if e["type"] == "response.done")
        for played_ms, heard in ((400, None), (1400, "Two"), (2800, "Two plus two")):
            with self.subTest(played_ms=played_ms):
                decoder = codec.Decoder()
                decode_all(decoder, events[: speech[1] + 1])
                self.assertEqual(decoder.interrupt_events(played_ms, 1), [codec.response_cancel()])
                self.assertEqual(decoder.interrupt_events(played_ms, 1), [])  # each response is cut once
                decode_all(decoder, events[speech[1] + 1 : first_done])
                self.assertEqual(decoder.take_outgoing(), [])  # nothing is deleted before response.done
                decode_all(decoder, events[first_done : first_done + 1])
                expected = [codec.item_delete(assistant)]
                if heard is not None:
                    expected.append(codec.assistant_text(heard, user))
                self.assertEqual(decoder.take_outgoing(), expected)

    def test_tool_call_recording(self) -> None:
        events = load_recording("tool_call")
        decoder = codec.Decoder()
        out = decode_all(decoder, events)
        call = next(e for e in out if isinstance(e, ToolCall))
        self.assertEqual(
            (call.call_id, call.name, call.args), ("call_x900UoIOYFHN2heS", "get_weather", {"city": "Paris"})
        )
        done = [e for e in out if isinstance(e, ResponseDone)]
        self.assertEqual([d.response for d in done], [1, 2])
        self.assertEqual(sum(isinstance(e, Idle) for e in out), 2)
        self.assertTrue(decoder.take_call("call_x900UoIOYFHN2heS", starts_reply=True))
        self.assertFalse(decoder.take_call("call_x900UoIOYFHN2heS", starts_reply=True))

    def test_every_recorded_type_is_known(self) -> None:
        for name in ("plain_turn", "barge_in", "barge_in_after_done", "tool_call", "typed_text", "image_item"):
            with self.subTest(name):
                decoder = codec.Decoder()
                out = decode_all(decoder, load_recording(name))
                self.assertEqual(dict(decoder.unknown_types), {})
                self.assertFalse([e for e in out if isinstance(e, Error)])


class SyntheticTest(unittest.TestCase):
    def test_numbering_skips_responses_without_audio(self) -> None:
        events = load_synthetic("numbering_tool_only")
        out = decode_all(codec.Decoder(), events)
        self.assertEqual([a.response for a in out if isinstance(a, AudioOut)], [1, 1, 2])
        self.assertEqual(
            [(d.response, d.total_samples) for d in out if isinstance(d, ResponseDone)], [(1, 3600), (2, 4800)]
        )
        self.assertEqual(sum(isinstance(e, Idle) for e in out), 3)
        self.assertEqual([c.call_id for c in out if isinstance(c, ToolCall)], ["call_syn_1"])
        model = [e for e in out if isinstance(e, Transcript)]
        self.assertEqual(
            [(t.text, t.final, t.response) for t in model], [("Hello", False, 1), ("Hello there.", True, 1)]
        )

    def test_malformed_tool_arguments_become_errors(self) -> None:
        decoder = codec.Decoder()
        out = decode_all(decoder, load_synthetic("malformed_tool_arguments"))
        errors = [e for e in out if isinstance(e, Error)]
        self.assertEqual([(e.code, e.fatal) for e in errors], [("bad_tool_arguments", False)] * 2)
        self.assertIn("call_syn_bad", errors[0].message)
        self.assertIn("not a JSON object", errors[1].message)
        self.assertFalse([e for e in out if isinstance(e, ToolCall)])
        self.assertFalse(decoder.take_call("call_syn_bad", starts_reply=True))

    def test_cancelled_before_audio(self) -> None:
        out = decode_all(codec.Decoder(), load_synthetic("cancelled_before_audio"))
        self.assertEqual([type(e) for e in out], [Usage, Idle])

    def test_failed_response_ends_its_audio(self) -> None:
        out = decode_all(codec.Decoder(), load_synthetic("response_failed"))
        self.assertEqual([type(e) for e in out], [AudioOut, Error, ResponseDone, Usage, Idle])
        self.assertEqual((out[1].code, out[1].fatal), ("server_error", False))
        self.assertEqual(out[2].total_samples, 2400)

    def test_errors(self) -> None:
        decoder = codec.Decoder()
        out = decode_all(decoder, load_synthetic("errors"))
        self.assertEqual(
            [(e.code, e.fatal) for e in out],
            [("invalid_api_key", True), ("invalid_value", False)],
        )
        self.assertNotIn("ek_abcdef", out[0].message)
        self.assertEqual(dict(decoder.ignored_errors), {"response_cancel_not_active": 1})
        # session_expired is not an error for the session: the adapter reconnects (see test_openai_backend).
        self.assertTrue(decoder.expired)

    def test_busy_response_create_is_retried_not_forwarded(self) -> None:
        decoder = codec.Decoder()
        decoder.response_requested()
        busy = {
            "type": "error",
            "error": {"type": "invalid_request_error", "code": "conversation_already_has_active_response", "message": "m"},
        }
        self.assertEqual(decoder.decode(busy, 1), [])
        self.assertTrue(decoder.retry_response)
        self.assertTrue(decoder.idle)  # no response.created will come for the refused request
        decoder.response_requested()
        self.assertFalse(decoder.retry_response)

    def test_transcription_failed(self) -> None:
        out = decode_all(codec.Decoder(), load_synthetic("transcription_failed"))
        self.assertEqual([type(e) for e in out], [Transcript, Error])
        self.assertEqual((out[1].code, out[1].fatal), ("transcription_failed", False))

    def test_heard_words_across_items(self) -> None:
        # 300 ms then 200 ms of audio, response still active. The first item is whole (a second one
        # followed it); the second was cut while being generated. Both are no longer than the 0.3 s
        # lead, so only a fully played whole item counts.
        events = load_synthetic("two_audio_items") + [
            transcript_delta("resp_syn_t", "item_syn_t1", "One two three"),
            transcript_delta("resp_syn_t", "item_syn_t2", "four five six seven"),
        ]
        cases = {
            100: "",  # a third of the first item, all of it within the lead
            300: "One two three",  # the whole first item, nothing of the second
            10_000: "One two three",  # all audio played, but 0.2 s of the second item is not one word
        }
        for played_ms, heard in cases.items():
            with self.subTest(played_ms=played_ms):
                decoder = codec.Decoder()
                decode_all(decoder, events)
                self.assertEqual(decoder.interrupt_events(played_ms, 1), [codec.response_cancel()])
                out = decoder.decode(response_done("resp_syn_t", "cancelled", []), 9)
                self.assertEqual(out[-1], Transcript("model", heard, True, 1, cut=True, recv_t_us=9))
                # The decoder never saw these items added, so the heard words are appended.
                expected = [codec.item_delete("item_syn_t1"), codec.item_delete("item_syn_t2")]
                if heard:
                    expected.append(codec.assistant_text(heard, None))
                self.assertEqual(decoder.take_outgoing(), expected)
        with self.assertRaises(ValueError):
            codec.Decoder().interrupt_events(-1, 1)

    def test_interrupt_does_not_cancel_a_newer_response(self) -> None:
        decoder = codec.Decoder()
        events = load_synthetic("two_audio_items")
        decode_all(decoder, events)
        self.assertEqual(decoder.cancel_active(), [codec.response_cancel()])
        self.assertEqual(decoder.cancel_active(), [])  # once per response
        decoder.decode({"type": "response.done", "response": {"id": "resp_syn_t", "status": "cancelled"}}, 1)
        decoder.decode({"type": "response.created", "response": {"id": "resp_syn_new"}}, 2)
        unheard = [codec.item_delete("item_syn_t1"), codec.item_delete("item_syn_t2")]  # no transcript: no words
        self.assertEqual(decoder.interrupt_events(350, 1), unheard)

    def test_interrupt_targets_the_named_response_even_after_a_newer_one_has_audio(self) -> None:
        # The client's flushed reply for response 1 arrives after response 2 started speaking.
        decoder = codec.Decoder()
        decode_all(decoder, load_synthetic("two_audio_items"))
        decoder.cancel_active()  # typed text replaced response 1
        decoder.decode({"type": "response.done", "response": {"id": "resp_syn_t", "status": "cancelled"}}, 1)
        decoder.decode({"type": "response.created", "response": {"id": "resp_new"}}, 2)
        out = decoder.decode(
            {"type": "response.output_audio.delta", "response_id": "resp_new", "item_id": "item_new", "content_index": 0, "delta": "AAAAAA=="},
            3,
        )
        self.assertEqual(out[0].response, 2)
        unheard = [codec.item_delete("item_syn_t1"), codec.item_delete("item_syn_t2")]  # no transcript: no words
        self.assertEqual(decoder.interrupt_events(350, 1), unheard)
        self.assertEqual(decoder.active_response_id, "resp_new")  # response 2 was neither cancelled nor cut

    def test_halt_while_thinking_cancels_without_cutting_the_heard_answer(self) -> None:
        events = load_recording("plain_turn")
        decoder = codec.Decoder()
        decode_all(decoder, events)  # response 1 was spoken and played in full
        decoder.decode({"type": "response.created", "response": {"id": "resp_next"}}, 1)
        self.assertEqual(decoder.interrupt_events(0, None), [codec.response_cancel()])
        self.assertEqual(decoder.interrupt_events(0, None), [])  # cancelled once
        self.assertEqual(codec.Decoder().interrupt_events(0, None), [])  # nothing running: nothing sent

    def test_vad_response_wait_state(self) -> None:
        decoder = codec.Decoder()
        decoder.decode({"type": "input_audio_buffer.speech_stopped", "audio_end_ms": 900, "item_id": "u"}, 20)
        self.assertTrue(decoder.awaiting_vad_response)
        self.assertTrue(decoder.idle)  # idle, but the adapter waits for the VAD response before sending
        decoder.decode({"type": "response.created", "response": {"id": "r_vad"}}, 25)
        self.assertFalse(decoder.awaiting_vad_response)


def created(response_id: str) -> dict[str, Any]:
    return {"type": "response.created", "response": {"id": response_id}}


def item_added(response_id: str, item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "response.output_item.added", "response_id": response_id, "output_index": 0, "item": item}


def message(item_id: str) -> dict[str, Any]:
    return {"id": item_id, "type": "message", "role": "assistant", "content": []}


def audio(response_id: str, item_id: str, nbytes: int = 4800) -> dict[str, Any]:
    delta = base64.b64encode(bytes(nbytes)).decode()
    return {"type": "response.output_audio.delta", "response_id": response_id, "item_id": item_id, "content_index": 0, "delta": delta}


def transcript_delta(response_id: str, item_id: str, text: str) -> dict[str, Any]:
    return {"type": "response.output_audio_transcript.delta", "response_id": response_id, "item_id": item_id, "delta": text}


def transcript_done(response_id: str, item_id: str, text: str) -> dict[str, Any]:
    return {"type": "response.output_audio_transcript.done", "response_id": response_id, "item_id": item_id, "transcript": text}


def response_done(response_id: str, status: str, output: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "response.done", "response": {"id": response_id, "status": status, "output": output}}


SPEECH_STARTED = {"type": "input_audio_buffer.speech_started", "audio_start_ms": 0, "item_id": "u"}
SPEECH_STOPPED = {"type": "input_audio_buffer.speech_stopped", "audio_end_ms": 900, "item_id": "u"}


class UnheardDeleteTest(unittest.TestCase):
    """played_ms 0: the response's assistant items are deleted, since truncate at 0 ms leaves the text (F2)."""

    def test_ended_response_heard_for_0_ms_is_deleted_at_once(self) -> None:
        events = load_recording("plain_turn")
        decoder = codec.Decoder()
        decode_all(decoder, events)
        item_id = next(e["item"]["id"] for e in events if e["type"] == "response.output_item.added")
        self.assertEqual(decoder.interrupt_events(0, 1), [codec.item_delete(item_id)])
        self.assertEqual(decoder.interrupt_events(0, 1), [])  # once

    def test_running_response_heard_for_0_ms_is_cancelled_then_deleted_at_done(self) -> None:
        decoder = codec.Decoder()
        decode_all(decoder, load_synthetic("two_audio_items"))
        self.assertEqual(decoder.interrupt_events(0, 1), [codec.response_cancel()])
        self.assertEqual(decoder.take_outgoing(), [])  # deleting an item still being generated is not measured
        out = decoder.decode(
            response_done("resp_syn_t", "cancelled", [message("item_syn_t1"), message("item_syn_t2")]), 9
        )
        self.assertEqual([type(e) for e in out], [Interrupted, Idle, Transcript])
        # Nothing was heard, so the client is told the response's line holds no words (finding F-T1).
        self.assertEqual(out[-1], Transcript("model", "", True, 1, cut=True, recv_t_us=9))
        self.assertEqual(
            decoder.take_outgoing(), [codec.item_delete("item_syn_t1"), codec.item_delete("item_syn_t2")]
        )
        self.assertEqual(decoder.take_outgoing(), [])

    def test_only_the_assistant_message_is_deleted_not_a_forwarded_tool_call(self) -> None:
        events = load_recording("tool_call")
        decoder = codec.Decoder()
        first_done = next(i for i, e in enumerate(events) if e["type"] == "response.done")
        decode_all(decoder, events[: first_done + 1])
        commentary = next(e["item"]["id"] for e in events if e["type"] == "response.output_item.added")
        self.assertEqual(decoder.interrupt_events(0, 1), [codec.item_delete(commentary)])
        self.assertEqual(decoder.take_cut_transcripts(5), [Transcript("model", "", True, 1, cut=True, recv_t_us=5)])
        self.assertEqual(decoder.take_cut_transcripts(6), [])



class DiscardTest(unittest.TestCase):
    """interrupt(0, None): discard output nobody heard, including a response that starts later (F1)."""

    def test_running_response_without_audio_is_discarded(self) -> None:
        decoder = codec.Decoder()
        decode_all(decoder, [created("r1"), item_added("r1", message("m1")), transcript_delta("r1", "m1", "Two")])
        self.assertEqual(decoder.interrupt_events(0, None), [codec.response_cancel()])
        out = decode_all(
            decoder,
            [
                audio("r1", "m1"),
                transcript_done("r1", "m1", "Two plus two"),
                response_done("r1", "cancelled", [message("m1")]),
            ],
        )
        self.assertEqual([type(e) for e in out], [Idle])
        self.assertEqual(decoder.take_outgoing(), [codec.item_delete("m1")])

    def test_running_response_with_audio_is_only_cancelled(self) -> None:
        decoder = codec.Decoder()
        decode_all(decoder, load_synthetic("two_audio_items"))
        self.assertEqual(decoder.interrupt_events(0, None), [codec.response_cancel()])
        out = decoder.decode(response_done("resp_syn_t", "cancelled", [message("item_syn_t1")]), 9)
        self.assertEqual([type(e) for e in out], [Interrupted, Idle])  # the session cuts it by number
        self.assertEqual(decoder.take_outgoing(), [])

    def test_response_that_starts_after_the_turn_ended_is_discarded(self) -> None:
        # Measured order: speech_stopped, halt 0.6 ms later, response.created 411 ms later.
        decoder = codec.Decoder()
        decode_all(decoder, [SPEECH_STARTED, SPEECH_STOPPED])
        self.assertEqual(decoder.interrupt_events(0, None), [])
        self.assertTrue(decoder.discard_pending)
        out = decode_all(
            decoder,
            [
                created("r1"),
                item_added("r1", message("m1")),
                transcript_delta("r1", "m1", "Two plus two"),
                audio("r1", "m1"),
                transcript_done("r1", "m1", "Two plus two equals four."),
            ],
        )
        self.assertEqual(out, [])
        self.assertFalse(decoder.discard_pending)
        self.assertEqual(decoder.take_outgoing(), [codec.response_cancel()])
        out = decoder.decode(response_done("r1", "cancelled", [message("m1")]), 9)
        self.assertEqual([type(e) for e in out], [Idle])
        self.assertEqual(decoder.take_outgoing(), [codec.item_delete("m1")])
        # The mark applied to one response only; the next one is forwarded and numbered 1.
        out = decode_all(decoder, [created("r2"), audio("r2", "m2")])
        self.assertEqual([(type(e), e.response) for e in out], [(AudioOut, 1)])
        self.assertEqual(decoder.take_outgoing(), [])

    def test_response_for_an_outstanding_request_is_discarded(self) -> None:
        decoder = codec.Decoder()
        decoder.response_requested()  # typed text was sent; its response.created has not arrived
        self.assertEqual(decoder.interrupt_events(0, None), [])
        decoder.decode(created("r1"), 1)
        self.assertEqual(decoder.take_outgoing(), [codec.response_cancel()])

    def test_nothing_running_or_expected_marks_nothing(self) -> None:
        decoder = codec.Decoder()
        self.assertEqual(decoder.interrupt_events(0, None), [])
        self.assertFalse(decoder.discard_pending)
        out = decode_all(decoder, [created("r1"), audio("r1", "m1")])
        self.assertEqual([type(e) for e in out], [AudioOut])

    def test_new_user_speech_or_a_brain_request_clears_the_mark(self) -> None:
        for clear in ("speech", "request"):
            with self.subTest(clear):
                decoder = codec.Decoder()
                decode_all(decoder, [SPEECH_STARTED, SPEECH_STOPPED])
                decoder.interrupt_events(0, None)
                if clear == "speech":
                    decoder.decode(SPEECH_STARTED, 5)
                else:
                    decoder.response_requested()
                self.assertFalse(decoder.discard_pending)
                out = decode_all(decoder, [created("r1"), audio("r1", "m1")])
                self.assertEqual([type(e) for e in out], [AudioOut])
                self.assertEqual(decoder.take_outgoing(), [])

    def test_tool_call_of_a_discarded_response_is_dropped_and_its_item_deleted(self) -> None:
        decoder = codec.Decoder()
        decode_all(decoder, [SPEECH_STOPPED])
        decoder.interrupt_events(0, None)
        call_item = {"id": "fc1", "type": "function_call", "call_id": "call_1", "name": "get_weather", "arguments": ""}
        out = decode_all(
            decoder,
            [
                created("r1"),
                item_added("r1", call_item),
                {
                    "type": "response.function_call_arguments.done",
                    "response_id": "r1",
                    "item_id": "fc1",
                    "call_id": "call_1",
                    "name": "get_weather",
                    "arguments": "{}",
                },
                response_done("r1", "cancelled", [call_item]),
            ],
        )
        self.assertFalse([e for e in out if isinstance(e, ToolCall)])
        self.assertFalse(decoder.take_call("call_1", starts_reply=True))
        self.assertEqual(decoder.take_outgoing(), [codec.response_cancel(), codec.item_delete("fc1")])

    def test_response_replaced_before_its_audio_is_discarded(self) -> None:
        # Typed text cancels a response nobody heard yet: its text must not stay in the conversation.
        decoder = codec.Decoder()
        decode_all(decoder, [created("r1"), item_added("r1", message("m1")), transcript_delta("r1", "m1", "Two")])
        self.assertEqual(decoder.cancel_active(), [codec.response_cancel()])
        decoder.response_requested()
        out = decode_all(decoder, [audio("r1", "m1"), response_done("r1", "cancelled", [message("m1")])])
        self.assertEqual(out, [])
        self.assertEqual(decoder.take_outgoing(), [codec.item_delete("m1")])

    def test_connection_lost_clears_the_mark_and_unsent_events(self) -> None:
        decoder = codec.Decoder()
        decode_all(decoder, [SPEECH_STOPPED, created("r1")])
        decoder.interrupt_events(0, None)
        decoder.decode(response_done("r1", "cancelled", [message("m1")]), 3)
        decode_all(decoder, [SPEECH_STOPPED])
        decoder.interrupt_events(0, None)
        decoder.connection_lost(4)
        self.assertFalse(decoder.discard_pending)
        self.assertEqual(decoder.take_outgoing(), [])


class UnheardCancelTest(unittest.TestCase):
    """A response that server VAD cancels before its first audio leaves nothing behind."""

    def test_measured_order_from_the_barge_in_on_a_queued_answer(self) -> None:
        # t9_c4_barge_queued_0: the answer to a look had transcript deltas but no audio when the user
        # spoke; the brain cut only the preamble (response 1), and the server cancelled the answer
        # with turn_detected. Its item "The TIMEOUT" stayed in the conversation.
        events = [d["event"] for d in load_raw("t9_c4_barge_queued_0") if d["dir"] == "out"]
        answer_response, answer_item = "resp_EwoOyFJuK31ubTe3QdFr3", "item_EwoOylpcWdLawGamcJc6e"
        started = next(i for i, e in enumerate(events) if e["type"] == "input_audio_buffer.speech_started")
        answer_done = next(
            i for i, e in enumerate(events) if e["type"] == "response.done" and e["response"]["id"] == answer_response
        )
        decoder = codec.Decoder()
        before = decode_all(decoder, events[: started + 1])
        self.assertIsInstance(before[-1], SpeechStarted)
        self.assertFalse([e for e in before if isinstance(e, Transcript) and e.response is None])
        decoder.interrupt_events(1200, 1)  # the session's cut of the preamble it flushed, as the adapter applies it
        self.assertEqual([t.response for t in decoder.take_cut_transcripts(0)], [1])
        decoder.take_outgoing()
        after = decode_all(decoder, events[started + 1 : answer_done + 1])
        self.assertEqual([type(e) for e in after], [Usage, Idle])  # no transcript, Interrupted or ResponseDone of it
        self.assertEqual(decoder.take_outgoing(), [codec.item_delete(answer_item)])

    def test_function_calls_of_such_a_response_are_kept(self) -> None:
        decoder = codec.Decoder()
        message = {"id": "m1", "type": "message", "role": "assistant"}
        call = {"id": "fc1", "type": "function_call", "call_id": "call_1", "name": "look_closely"}
        out = decode_all(
            decoder,
            [
                {"type": "response.created", "response": {"id": "r1"}},
                {"type": "response.output_item.added", "response_id": "r1", "item": message},
                {"type": "response.output_audio_transcript.delta", "response_id": "r1", "item_id": "m1", "delta": "One moment."},
                {"type": "response.output_item.added", "response_id": "r1", "item": call},
                {
                    "type": "response.function_call_arguments.done", "response_id": "r1", "item_id": "fc1",
                    "call_id": "call_1", "name": "look_closely", "arguments": "{}",
                },
                {"type": "response.output_audio_transcript.done", "response_id": "r1", "item_id": "m1", "transcript": "One moment."},
                {"type": "response.done", "response": {"id": "r1", "status": "cancelled", "output": [message, call]}},
            ],
        )
        self.assertEqual([type(e) for e in out], [ToolCall, Idle])
        self.assertEqual(decoder.take_outgoing(), [codec.item_delete("m1")])

    def test_a_response_that_ends_without_audio_shows_its_transcript_at_its_end(self) -> None:
        decoder = codec.Decoder()
        out = decode_all(
            decoder,
            [
                {"type": "response.created", "response": {"id": "r1"}},
                {"type": "response.output_audio_transcript.delta", "response_id": "r1", "item_id": "m1", "delta": "Done."},
                {"type": "response.output_audio_transcript.done", "response_id": "r1", "item_id": "m1", "transcript": "Done."},
            ],
        )
        self.assertEqual(out, [])  # held: the response may still be cancelled
        out = decoder.decode({"type": "response.done", "response": {"id": "r1", "status": "completed"}}, 9)
        self.assertEqual(out, [Transcript("model", "Done.", True, None, recv_t_us=9), Idle(recv_t_us=9)])
        self.assertEqual(decoder.take_outgoing(), [])


def replay(decoder: codec.Decoder, entries: list[dict[str, Any]], offset: int = 0) -> list[Any]:
    """Feed part of a raw log to the decoder the way the adapter does: server events are decoded, and
    for each function_call_output the brain sent the call is taken and the event noted as sent (a
    closing result, ``{"cancelled": true, ...}``, went out "silent"); a response.create marks the
    request. Other client events are what the adapter of that day sent, and are skipped."""
    out: list[Any] = []
    for i, entry in enumerate(entries, start=offset):
        event = entry["event"]
        if entry["dir"] == "out":
            out.extend(decoder.decode(event, i))
        elif event["type"] == "conversation.item.create" and event["item"]["type"] == "function_call_output":
            silent = "cancelled" in json.loads(event["item"]["output"])
            assert decoder.take_call(event["item"]["call_id"], starts_reply=not silent)
            decoder.note_sent(event)
        elif event["type"] == "response.create":
            decoder.response_requested()
    return out


def index_of(raw: list[dict[str, Any]], direction: str, kind: str, start: int = 0, **match: Any) -> int:
    """Index of the first entry at or after ``start`` with this direction and type whose event has these values;
    ``item_type`` and ``response_id`` look inside the event's item and response."""
    for i in range(start, len(raw)):
        entry = raw[i]
        event = entry["event"]
        if entry["dir"] != direction or event["type"] != kind:
            continue
        values = {
            "item_type": (event.get("item") or {}).get("type"),
            "call_id": (event.get("item") or {}).get("call_id", event.get("call_id")),
            "response_id": (event.get("response") or {}).get("id", event.get("response_id")),
        }
        if all(values[k] == v for k, v in match.items()):
            return i
    raise AssertionError(f"no {direction} {kind} {match} after entry {start}")


class LookItems:
    """The items of one look in a raw log: its function_call item and its function_call_output item."""

    def __init__(self, raw: list[dict[str, Any]], call_id: str) -> None:
        self.call_id = call_id
        self.call_item = raw[index_of(raw, "out", "response.function_call_arguments.done", call_id=call_id)]["event"]["item_id"]
        echo = index_of(raw, "out", "conversation.item.added", item_type="function_call_output", call_id=call_id)
        self.echo = echo
        self.output_item = raw[echo]["event"]["item"]["id"]

    def deletes(self) -> list[dict[str, Any]]:
        return [codec.item_delete(self.call_item), codec.item_delete(self.output_item)]


def first_call(raw: list[dict[str, Any]]) -> str:
    return raw[index_of(raw, "out", "response.function_call_arguments.done")]["event"]["call_id"]


def reply_to(raw: list[dict[str, Any]], look: LookItems) -> tuple[str, int, str]:
    """The response that answered a look: its id, the index of its response.done and its assistant message item."""
    created_at = index_of(raw, "out", "response.created", look.echo)
    response_id = raw[created_at]["event"]["response"]["id"]
    done_at = index_of(raw, "out", "response.done", created_at, response_id=response_id)
    (message_item,) = [o["id"] for o in raw[done_at]["event"]["response"]["output"] if o["type"] == "message"]
    return response_id, done_at, message_item


def removed(out: list[Any]) -> list[tuple[str, str]]:
    return [(e.call_id, e.reason) for e in out if isinstance(e, ToolResultRemoved)]


class UnheardToolResultTest(unittest.TestCase):
    """A tool result the user heard nothing of is removed with its call (report 2026-12-19-m2b-stale-reading)."""

    def test_halt_at_the_answers_first_audio_removes_the_look_after_the_answers_done(self) -> None:
        # Case 5 (the measured fix, on the case 9 setup): halt at the answer's audio.begin, the client
        # flushed at 1 ms played. The tester then deleted the look's two items by hand; the decoder
        # must send exactly those deletes, after the answer's response.done, and the next look runs.
        for run in ("t11_s5_delete_fix_0", "t11_s5_delete_fix_1", "t11_s5_delete_fix_2"):
            for flush in ("before the answer's done", "after the answer's done"):
                with self.subTest(run=run, flush=flush):
                    raw = load_raw(run)
                    look = LookItems(raw, first_call(raw))
                    answer_id, answer_done, answer_item = reply_to(raw, look)
                    halt = index_of(raw, "in", "response.cancel")
                    decoder = codec.Decoder()
                    out = replay(decoder, raw[:halt])
                    self.assertEqual([e.response for e in out if isinstance(e, AudioOut)][-1], 2)  # the answer has audio
                    self.assertEqual(decoder.interrupt_events(0, None), [codec.response_cancel()])
                    if flush == "before the answer's done":
                        self.assertEqual(decoder.interrupt_events(1, 2), [])  # deleting a running response's items is not measured
                        out = replay(decoder, raw[halt : answer_done + 1], halt)
                        sent = decoder.take_outgoing()
                    else:
                        out = replay(decoder, raw[halt : answer_done + 1], halt)
                        self.assertEqual(decoder.take_outgoing(), [])
                        sent = decoder.interrupt_events(1, 2)
                        out += decoder.take_removed_results(answer_done)
                    self.assertEqual(sent, [codec.item_delete(answer_item), *look.deletes()])
                    by_hand = [
                        e["event"] for e in raw[answer_done:] if e["dir"] == "in" and e["event"]["type"] == "conversation.item.delete"
                    ][1:]
                    self.assertEqual(look.deletes(), by_hand)
                    self.assertEqual(removed(out), [(look.call_id, codec.REMOVED_REPLY_CUT)])
                    # The rest of the run: the server echoes the deletes, the user asks again, a new
                    # look gets a new call_id, its result is sent and its answer is heard. Nothing more is deleted.
                    rest = replay(decoder, raw[answer_done + 1 :], answer_done + 1)
                    self.assertEqual(decoder.take_outgoing(), [])
                    self.assertEqual(removed(rest), [])
                    new_calls = [e.call_id for e in rest if isinstance(e, ToolCall)]
                    self.assertEqual(len(new_calls), 1)
                    self.assertNotEqual(new_calls[0], look.call_id)
                    self.assertFalse(decoder.take_call(look.call_id, starts_reply=True))

    def test_halt_after_the_output_and_before_its_reply_started(self) -> None:
        # t9_c13_halt_batch_0_d: the halt came while the result was being sent, so no response.create
        # followed it; after resume the model answered the re-ask from it.
        raw = load_raw("t9_c13_halt_batch_0_d")
        look = LookItems(raw, first_call(raw))
        sent_at = index_of(raw, "in", "conversation.item.create", item_type="function_call_output")
        for halt in ("after the echo", "before the echo"):
            with self.subTest(halt=halt):
                decoder = codec.Decoder()
                if halt == "after the echo":
                    replay(decoder, raw[: look.echo + 1])
                    self.assertEqual(decoder.interrupt_events(0, None), look.deletes())
                    out = decoder.take_removed_results(look.echo)
                else:
                    replay(decoder, raw[: sent_at + 1])
                    self.assertEqual(decoder.interrupt_events(0, None), [])
                    out = replay(decoder, raw[sent_at + 1 : look.echo + 1], sent_at + 1)
                    self.assertEqual(decoder.take_outgoing(), look.deletes())
                self.assertEqual(removed(out), [(look.call_id, codec.REMOVED_NO_REPLY)])
                rest = replay(decoder, raw[look.echo + 1 :], look.echo + 1)
                self.assertEqual((decoder.take_outgoing(), removed(rest)), ([], []))

    def test_a_halt_during_a_batch_removes_the_answer_and_keeps_the_closing_result(self) -> None:
        # t9_c13_halt_batch_0_f: the answer of the first call reached the provider, the other call got
        # the silent closing result, and no response was asked for. A silent result starts no reply.
        raw = load_raw("t9_c13_halt_batch_0_f")
        answer_sent = index_of(raw, "in", "conversation.item.create", item_type="function_call_output")
        answer = LookItems(raw, raw[answer_sent]["event"]["item"]["call_id"])
        closing_sent = index_of(raw, "in", "conversation.item.create", answer_sent + 1, item_type="function_call_output")
        closing = LookItems(raw, raw[closing_sent]["event"]["item"]["call_id"])
        decoder = codec.Decoder()
        replay(decoder, raw[: answer_sent + 1])
        self.assertEqual(decoder.interrupt_events(0, None), [])  # the halt; the answer's echo has not arrived
        self.assertNotIn("conversation.item.delete", [e["type"] for e in decoder.interrupt_events(1500, 1)[1:]])
        out = replay(decoder, raw[answer_sent + 1 : closing.echo + 1], answer_sent + 1)
        self.assertEqual(decoder.take_outgoing(), answer.deletes())
        self.assertEqual(removed(out), [(answer.call_id, codec.REMOVED_NO_REPLY)])

    def second_look_answered(self) -> tuple[codec.Decoder, list[Any], list[LookItems], str, int]:
        """t9_c13_halt_batch_0_f after resume: one response makes two calls, and their two results start one answer."""
        raw = load_raw("t9_c13_halt_batch_0_f")
        halted_batch = index_of(raw, "in", "conversation.item.create", item_type="function_call_output")
        resume = index_of(raw, "in", "response.create", halted_batch)
        calls = [raw[i]["event"]["call_id"] for i in range(resume, len(raw)) if raw[i]["event"]["type"] == "response.function_call_arguments.done"]
        looks = [LookItems(raw, call_id) for call_id in calls]
        _, answer_done, answer_item = reply_to(raw, looks[-1])
        decoder = codec.Decoder()
        out = replay(decoder, raw[: answer_done + 1])
        self.assertEqual((decoder.take_outgoing(), removed(out)), ([], []))
        return decoder, out, looks, answer_item, [e.response for e in out if isinstance(e, AudioOut)][-1]

    def test_two_results_answered_by_one_reply_go_together(self) -> None:
        decoder, _, looks, answer_item, answer = self.second_look_answered()
        self.assertEqual(len(looks), 2)
        # Barge-in at 0 ms on the answer, which the server had finished generating while the client
        # still played the preamble.
        self.assertEqual(decoder.interrupt_events(0, answer), [codec.item_delete(answer_item), *looks[0].deletes(), *looks[1].deletes()])
        self.assertEqual(removed(decoder.take_removed_results(9)), [(look.call_id, codec.REMOVED_REPLY_CUT) for look in looks])

    def test_a_reply_heard_in_part_keeps_its_results(self) -> None:
        decoder, _, _, answer_item, answer = self.second_look_answered()
        sent = decoder.interrupt_events(2500, answer)
        self.assertEqual(sent[0], codec.item_delete(answer_item))
        self.assertEqual([e["item"]["role"] for e in sent[1:]], ["assistant"])  # the heard words, and nothing else
        self.assertEqual(decoder.take_removed_results(9), [])

    def test_a_reply_heard_in_full_keeps_its_results_through_a_later_cut(self) -> None:
        decoder, _, _, _, _ = self.second_look_answered()
        out = decode_all(decoder, [created("r_next"), item_added("r_next", message("m_next")), audio("r_next", "m_next")])
        decoder.decode(response_done("r_next", "completed", [message("m_next")]), 9)
        (number,) = {e.response for e in out if isinstance(e, AudioOut)}
        self.assertEqual(decoder.interrupt_events(0, number), [codec.item_delete("m_next")])
        self.assertEqual(decoder.take_removed_results(9), [])

    def test_barge_in_on_the_answer_at_0_ms(self) -> None:
        # The case 9 events up to the answer's first audio, then the server's own cancel on barge-in.
        raw = load_raw("t11_s9_halt_changed_no_frame_0")
        look = LookItems(raw, first_call(raw))
        answer_id, _, answer_item = reply_to(raw, look)
        first_audio = index_of(raw, "out", "response.output_audio.delta", response_id=answer_id)
        decoder = codec.Decoder()
        replay(decoder, raw[: first_audio + 1])
        out = decode_all(decoder, [SPEECH_STARTED, response_done(answer_id, "cancelled", [message(answer_item)])])
        self.assertEqual([e.response for e in out if isinstance(e, Interrupted)], [2])
        self.assertEqual(decoder.take_outgoing(), [])  # not cut yet: the session waits for the client's played position
        self.assertEqual(decoder.interrupt_events(0, 2), [codec.item_delete(answer_item), *look.deletes()])
        self.assertEqual(removed(decoder.take_removed_results(9)), [(look.call_id, codec.REMOVED_REPLY_CUT)])

    def test_an_answer_cancelled_before_its_first_audio_removes_the_look(self) -> None:
        # t9_c4_barge_queued_0: the user spoke before the answer's first audio.
        raw = load_raw("t9_c4_barge_queued_0")
        look = LookItems(raw, first_call(raw))
        _, answer_done, answer_item = reply_to(raw, look)
        started = index_of(raw, "out", "input_audio_buffer.speech_started")
        decoder = codec.Decoder()
        replay(decoder, raw[: started + 1])
        decoder.interrupt_events(1200, 1)  # the session's cut of the preamble, as in UnheardCancelTest
        decoder.take_outgoing()
        out = replay(decoder, raw[started + 1 : answer_done + 1], started + 1)
        self.assertEqual(decoder.take_outgoing(), [codec.item_delete(answer_item), *look.deletes()])
        self.assertEqual(removed(out), [(look.call_id, codec.REMOVED_REPLY_CANCELLED)])

    def test_an_answer_that_ends_unfinished_before_its_first_audio_removes_the_look(self) -> None:
        # No recorded response ended so (0 of 848 on 2026-12-19): case 9's events up to the answer's
        # response.created, then a done that ends it with no output.
        raw = load_raw("t11_s9_halt_changed_no_frame_0")
        look = LookItems(raw, first_call(raw))
        answer_id, _, _ = reply_to(raw, look)
        answer_created = index_of(raw, "out", "response.created", look.echo)
        for status in ("failed", "incomplete"):
            with self.subTest(status=status):
                decoder = codec.Decoder()
                replay(decoder, raw[: answer_created + 1])
                out = decoder.decode(response_done(answer_id, status, []), 9)
                self.assertEqual(decoder.take_outgoing(), look.deletes())
                self.assertEqual(removed(out), [(look.call_id, codec.REMOVED_REPLY_FAILED)])

    def test_a_reconnect_in_between_removes_nothing_in_the_new_conversation(self) -> None:
        raw = load_raw("t11_s9_halt_changed_no_frame_0")
        look = LookItems(raw, first_call(raw))
        answer_id, _, _ = reply_to(raw, look)
        decoder = codec.Decoder()
        replay(decoder, raw[: index_of(raw, "out", "response.output_audio.delta", response_id=answer_id) + 1])
        decoder.connection_lost(1)
        self.assertEqual((decoder.interrupt_events(0, None), decoder.interrupt_events(0, 2)), ([], []))
        out = decode_all(decoder, [{"type": "session.created", "session": {"id": "s2"}}, {"type": "session.updated", "session": {"id": "s2"}}])
        self.assertEqual((decoder.take_outgoing(), removed(out), decoder.take_removed_results(9)), ([], [], []))

    def test_the_deletes_wait_for_the_response_that_made_the_call(self) -> None:
        # An "interrupt" result: sent while the call's own response still runs, its reply held for that
        # response's done. A halt then drops the reply; the call item is deleted only after that done.
        call = {"id": "fc1", "type": "function_call", "call_id": "call_1", "name": "look_closely", "arguments": ""}
        decoder = codec.Decoder()
        decode_all(
            decoder,
            [
                created("r1"),
                item_added("r1", call),
                {"type": "conversation.item.added", "previous_item_id": None, "item": call},
                {"type": "response.function_call_arguments.done", "response_id": "r1", "item_id": "fc1", "call_id": "call_1", "name": "look_closely", "arguments": "{}"},
            ],
        )
        self.assertTrue(decoder.take_call("call_1", starts_reply=True))
        self.assertEqual(decoder.cancel_active(), [codec.response_cancel()])
        output = codec.tool_result("call_1", {"answer": "4817"})
        decoder.note_sent(output)
        decoder.request_response()
        echo = {"id": "fco1", "type": "function_call_output", "call_id": "call_1", "output": output["item"]["output"]}
        decoder.decode({"type": "conversation.item.added", "previous_item_id": "fc1", "item": echo}, 4)
        self.assertEqual((decoder.interrupt_events(0, None), decoder.take_outgoing()), ([], []))
        out = decoder.decode(response_done("r1", "cancelled", [call]), 5)
        self.assertEqual(decoder.take_outgoing(), [codec.item_delete("fc1"), codec.item_delete("fco1")])  # and no response.create
        self.assertEqual(removed(out), [("call_1", codec.REMOVED_NO_REPLY)])

    def test_a_silent_result_is_never_removed(self) -> None:
        call = {"id": "fc1", "type": "function_call", "call_id": "call_1", "name": "look_closely", "arguments": ""}
        decoder = codec.Decoder()
        decode_all(
            decoder,
            [
                created("r1"),
                item_added("r1", call),
                {"type": "conversation.item.added", "previous_item_id": None, "item": call},
                {"type": "response.function_call_arguments.done", "response_id": "r1", "item_id": "fc1", "call_id": "call_1", "name": "look_closely", "arguments": "{}"},
                response_done("r1", "completed", [call]),
            ],
        )
        self.assertTrue(decoder.take_call("call_1", starts_reply=False))
        output = codec.tool_result("call_1", {"error": "busy"})
        decoder.note_sent(output)
        echo = {"id": "fco1", "type": "function_call_output", "call_id": "call_1", "output": output["item"]["output"]}
        decoder.decode({"type": "conversation.item.added", "previous_item_id": "fc1", "item": echo}, 4)
        self.assertEqual(decoder.interrupt_events(0, None), [])
        decode_all(decoder, [created("r2"), item_added("r2", message("m2")), response_done("r2", "cancelled", [message("m2")])])
        self.assertEqual(decoder.take_outgoing(), [codec.item_delete("m2")])
        self.assertEqual(decoder.take_removed_results(9), [])


class HeardWordsTest(unittest.TestCase):
    SECOND = codec.RATE  # samples in one second

    def test_spoken_units_weigh_codes_more_than_prose_words(self) -> None:
        cases = {
            "the": 1, "equals": 2, "I’ll": 1, "Okay,": 2, "4807": 4, "fetch_invoice": 5, "v1.2.4": 6,
            "KX-4471": 7, "#": 1, "48,215": 5, "—": 1,
        }
        self.assertEqual({word: codec.spoken_units(word) for word in cases}, cases)

    def test_a_whole_item_played_in_full_keeps_every_word(self) -> None:
        self.assertEqual(codec.heard_words("Two plus two equals four. ", 2 * self.SECOND, 2 * self.SECOND, whole=True), "Two plus two equals four.")

    def test_a_whole_item_spreads_its_units_after_the_lead_and_drops_the_word_in_progress(self) -> None:
        text = "Two plus two equals four."  # 6 units over the 1.7 s after the 0.3 s lead
        self.assertEqual(codec.heard_words(text, self.SECOND, 2 * self.SECOND, whole=True), "Two plus")  # 2.5 units
        self.assertEqual(codec.heard_words(text, int(0.3 * self.SECOND), 2 * self.SECOND, whole=True), "")

    def test_a_code_counts_by_how_long_it_takes_to_say(self) -> None:
        # 8 units over 2.0 s after the lead; 1.2 s of them is 4.8 units, so "4807" (units 2-5) is not
        # complete. Spread by word count it would have been: 4 words x 1.5 / 2.3 = 2.6 words.
        text = "Say 4807 now please"
        self.assertEqual(codec.heard_words(text, int(1.5 * self.SECOND), int(2.3 * self.SECOND), whole=True), "Say")

    def test_an_item_cut_while_generated_keeps_to_the_slowest_measured_pace(self) -> None:
        # f2_partial_0: 11 words generated with 2.8 s of audio when the response ended; at most 1.8
        # units per second after the first 0.3 s.
        text = "The secret word is pineapple, the color is teal, the animal"
        audio = int(2.8 * self.SECOND)
        self.assertEqual(codec.heard_words(text, int(0.4 * self.SECOND), audio, whole=False), "")
        self.assertEqual(codec.heard_words(text, 2 * self.SECOND, audio, whole=False), "The secret")  # 3.06 units
        # All generated audio was played, yet the transcript ran ahead of it.
        self.assertEqual(codec.heard_words(text, audio, audio, whole=False), "The secret word")  # 4.5 units

    def test_text_is_cut_after_a_whole_word_and_keeps_its_own_spacing(self) -> None:
        # 10 units after the lead over 1 s; 0.9 s of them is 9 units: "4807" and "fetch_invoice".
        text = "4807\nfetch_invoice\nowner"
        self.assertEqual(codec.heard_words(text, int(1.2 * self.SECOND), int(1.3 * self.SECOND), whole=True), "4807\nfetch_invoice")
        self.assertEqual(codec.heard_words("", self.SECOND, self.SECOND, whole=True), "")
        self.assertEqual(codec.heard_words("words", 0, self.SECOND, whole=True), "")


def completed_items(raw: list[dict[str, Any]]) -> list[tuple[str, int]]:
    """(transcript, audio samples) of every audio item of a completed response in a raw log."""
    samples: dict[str, int] = {}
    text: dict[str, str] = {}
    of_response: dict[str, str] = {}
    out = []
    for event in (d["event"] for d in raw if d["dir"] == "out"):
        if event["type"] == "response.output_audio.delta":
            samples[event["item_id"]] = samples.get(event["item_id"], 0) + len(base64.b64decode(event["delta"])) // 2
            of_response[event["item_id"]] = event["response_id"]
        elif event["type"] == "response.output_audio_transcript.done":
            text[event["item_id"]] = event["transcript"]
        elif event["type"] == "response.done" and event["response"]["status"] == "completed":
            out.extend((text[i], n) for i, n in samples.items() if of_response[i] == event["response"]["id"])
    return out


class ReadCodeTest(unittest.TestCase):
    """The slowest speech measured: the model reading codes and values off the screen (m2a read_code)."""

    def test_every_read_code_item_keeps_to_the_slowest_pace_bound(self) -> None:
        lead = codec.HEARD_LEAD_MS * codec.RATE // 1000
        for name in ("m2a_read_code_0", "m2a_read_code_1", "m2a_read_code_2"):
            for text, samples in completed_items(load_raw(name)):
                with self.subTest(name=name, text=text[:30]):
                    units = sum(codec.spoken_units(w) for w in text.split())
                    self.assertGreaterEqual(units * codec.RATE / (samples - lead), codec.HEARD_UNITS_PER_S)

    def test_a_code_list_cut_while_generated_is_never_overstated(self) -> None:
        # read_code_2: an intro item (3.6 s), then 11 codes and values over 17.05 s (0.65 words per
        # second). The list is cut once 8 s of it was generated; the user heard 2, 4 or 6 s of it.
        raw = load_raw("m2a_read_code_2")
        events = [d["event"] for d in raw if d["dir"] == "out"]
        codes = "item_EwlI4jvy0jQtvQBOi6NOn"
        response = next(e["response_id"] for e in events if e.get("item_id") == codes)
        decoder = codec.Decoder()
        intro = generated = 0
        for event in events:
            if event["type"] == "response.output_audio.delta" and event["response_id"] == response:
                n = len(base64.b64decode(event["delta"])) // 2
                if event["item_id"] != codes:
                    intro += n
                elif generated >= 8 * codec.RATE:
                    break
                else:
                    generated += n
            decoder.decode(event, 0)
        decoder.take_outgoing()
        number = max(decoder._audio)
        for heard_s, expected in ((2, ""), (4, "4807"), (6, "4807\nfetch_invoice\n#")):
            with self.subTest(heard_s=heard_s):
                cut = copy.deepcopy(decoder)
                cut.interrupt_events((intro + heard_s * codec.RATE) * 1000 // codec.RATE, number)
                cut.decode(response_done(response, "cancelled", []), 1)
                created = [e for e in cut.take_outgoing() if e["type"] == "conversation.item.create"]
                text = created[0]["item"]["content"][0]["text"]
                self.assertTrue(text.startswith("Okay, let me read those values carefully from your screen."))
                heard_codes = text.removeprefix("Okay, let me read those values carefully from your screen.").strip()
                self.assertEqual(heard_codes, expected)
                # Never more than the list's own average pace: 11 values in 17.05 s.
                self.assertLessEqual(len(heard_codes.split()), 11 * heard_s / 17.05)


class PartialCutTest(unittest.TestCase):
    """played_ms > 0: delete the response's assistant items, then re-create only the heard words (F2b)."""

    def test_running_response_in_the_measured_f2_partial_order(self) -> None:
        # The live run: interrupt(400, response=1) 400 ms after the first audio; one more audio delta
        # arrived after the cancel, then response.done (cancelled).
        before, after = server_events_around(load_raw("f2_partial_0"), "response.cancel")
        user, assistant = "item_Ewl4yM0w6daIWJqhzmZ1j", "item_Ewl4yZBfIXWEvx06yNaye"
        for played_ms, heard in ((400, None), (2000, "The secret")):
            with self.subTest(played_ms=played_ms):
                decoder = codec.Decoder()
                decode_all(decoder, before)
                self.assertEqual(decoder.interrupt_events(played_ms, 1), [codec.response_cancel()])
                done_at = next(i for i, e in enumerate(after) if e["type"] == "response.done")
                decode_all(decoder, after[:done_at])
                self.assertEqual(decoder.take_outgoing(), [])
                decode_all(decoder, after[done_at : done_at + 1])
                expected = [codec.item_delete(assistant)] + ([codec.assistant_text(heard, user)] if heard else [])
                self.assertEqual(decoder.take_outgoing(), expected)

    def test_heard_words_go_before_a_turn_that_came_later(self) -> None:
        # The interrupting user turn is already in the conversation when the cut arrives, as with typed
        # text, whose item is added before the client's flushed reply comes back.
        events = load_recording("barge_in_after_done")
        first_user, assistant, later_user = "item_XC6D1KhvxWlhHWtFikA10", "item_7Ln2PPKplg6RJ475I1U9e", "item_v3yEm64GfuXnnT4DEOZQU"
        added = next(
            i for i, e in enumerate(events) if e["type"] == "conversation.item.added" and e["item"]["id"] == later_user
        )
        decoder = codec.Decoder()
        decode_all(decoder, events[: added + 1])
        # The response completed: 6 units over the 1.65 s after the lead, so 1 s is 2.5 units, "Two plus".
        self.assertEqual(
            decoder.interrupt_events(1000, 1), [codec.item_delete(assistant), codec.assistant_text("Two plus", first_user)]
        )
        decoder.decode({"type": "conversation.item.deleted", "item_id": assistant}, 1)
        decoder.decode(
            {
                "type": "conversation.item.added",
                "previous_item_id": first_user,
                "item": {"id": "item_heard", "type": "message", "role": "assistant"},
            },
            2,
        )
        # A later cut of a response placed after the re-created item finds it in the right place.
        decode_all(
            decoder,
            [
                created("r2"),
                {"type": "conversation.item.added", "previous_item_id": later_user, "item": message("m2")},
                item_added("r2", message("m2")),
                transcript_delta("r2", "m2", "Four"),
                audio("r2", "m2", 48000),
                response_done("r2", "completed", [message("m2")]),
            ],
        )
        self.assertEqual(decoder.interrupt_events(1, 2), [codec.item_delete("m2")])

    def test_a_function_call_of_the_cut_response_is_never_touched(self) -> None:
        events = load_recording("tool_call")
        first_done = next(i for i, e in enumerate(events) if e["type"] == "response.done")
        decoder = codec.Decoder()
        decode_all(decoder, events[: first_done + 1])
        # 10 words over 3.2 s; the function_call item after the message stays as it is.
        self.assertEqual(
            decoder.interrupt_events(1000, 1),
            [
                codec.item_delete("item_5MVLLaIodgXcq64HcgFty"),
                codec.assistant_text("Let me check", "item_7Yev8s12hhY6WryanXcBi"),
            ],
        )

    def test_a_completed_response_heard_in_full_is_left_alone(self) -> None:
        decoder = codec.Decoder()
        decode_all(decoder, load_recording("barge_in_after_done"))
        self.assertEqual(decoder.interrupt_events(1950, 1), [])
        self.assertEqual(decoder.interrupt_events(10, 1), [])  # cut once

    def test_the_first_item_of_a_conversation_is_re_created_at_its_root(self) -> None:
        decoder = codec.Decoder()
        decode_all(
            decoder,
            [
                created("r1"),
                {"type": "conversation.item.added", "previous_item_id": None, "item": message("m1")},
                item_added("r1", message("m1")),
                transcript_delta("r1", "m1", "Hello there, I am Jarvis."),
                audio("r1", "m1", 96000),  # 2 s
                {"type": "conversation.item.added", "previous_item_id": "m1", "item": {"id": "u1", "type": "message", "role": "user"}},
                response_done("r1", "completed", [message("m1")]),
            ],
        )
        self.assertEqual(
            decoder.interrupt_events(1000, 1), [codec.item_delete("m1"), codec.assistant_text("Hello", "root")]
        )

    def test_an_item_deleted_on_our_side_is_never_the_anchor(self) -> None:
        # An image the adapter has just deleted, whose deleted ack has not arrived yet.
        decoder = codec.Decoder()
        user = {"id": "u1", "type": "message", "role": "user"}
        image = {"id": "img_1", "type": "message", "role": "user"}
        decode_all(
            decoder,
            [
                {"type": "conversation.item.added", "previous_item_id": None, "item": user},
                {"type": "conversation.item.added", "previous_item_id": "u1", "item": image},
                created("r1"),
                {"type": "conversation.item.added", "previous_item_id": "img_1", "item": message("m1")},
                item_added("r1", message("m1")),
                transcript_delta("r1", "m1", "One two three four"),
                audio("r1", "m1", 96000),
                response_done("r1", "completed", [message("m1")]),
            ],
        )
        self.assertEqual(decoder.delete_item("img_1"), codec.item_delete("img_1"))
        self.assertEqual(
            decoder.interrupt_events(1000, 1), [codec.item_delete("m1"), codec.assistant_text("One", "u1")]
        )


def abandoned_silence() -> list[dict[str, Any]]:
    """What ends an abandoned turn under default server_vad: twice its 500 ms window, at least 1 s."""
    return codec.silence(1000)


class AbandonedTurnTest(unittest.TestCase):
    """interrupt(0, None) while the user is speaking."""

    def test_the_buffer_is_cleared_and_followed_by_silence_once(self) -> None:
        decoder = codec.Decoder()
        decoder.decode(SPEECH_STARTED, 1)
        self.assertEqual(decoder.interrupt_events(0, None), [codec.audio_clear(), *abandoned_silence()])
        self.assertTrue(decoder.discard_pending)
        self.assertEqual(decoder.interrupt_events(0, None), [])  # the turn is already being ended

    def test_measured_order_after_a_clear(self) -> None:
        # clear_on_halt_0: speech_started (item X), clear, then speech_stopped and commit under a new id,
        # a response for the emptied turn, and an empty transcript.
        before, after = server_events_around(load_raw("clear_on_halt_0"), "input_audio_buffer.clear")
        decoder = codec.Decoder()
        out = decode_all(decoder, before)
        self.assertIsInstance(out[-1], SpeechStarted)
        self.assertEqual(decoder.interrupt_events(0, None), [codec.audio_clear(), *abandoned_silence()])
        out = decode_all(decoder, after)
        self.assertEqual([type(e) for e in out], [SpeechStopped, Usage, Idle])  # no transcript, audio or ResponseDone
        stale_user, answer = "item_EwlEZiA66PZ1clppDQfuW", "item_EwlEa9q3ZvKwICzIK5k6q"
        self.assertEqual(
            decoder.take_outgoing(), [codec.response_cancel(), codec.item_delete(answer), codec.item_delete(stale_user)]
        )
        self.assertFalse(decoder.discard_pending)
        # The next turn is answered as usual.
        out = decode_all(
            decoder,
            [
                {**SPEECH_STARTED, "item_id": "u2"},
                {**SPEECH_STOPPED, "item_id": "u2"},
                {"type": "conversation.item.input_audio_transcription.completed", "item_id": "u2", "transcript": "Hi."},
                created("r2"),
                audio("r2", "m2"),
            ],
        )
        self.assertEqual([type(e) for e in out], [SpeechStarted, SpeechStopped, Transcript, AudioOut])
        self.assertEqual(out[-1].response, 1)
        self.assertEqual(decoder.take_outgoing(), [])

    def test_the_mark_survives_a_turn_ended_without_a_clear(self) -> None:
        # halt_mid_speech_0: no clear was sent, so the turn kept its id; it ended about 0.7 s after
        # resume and was answered. With the mark, nothing of that answer reaches the session.
        raw = load_raw("halt_mid_speech_0")
        events = [d["event"] for d in raw if d["dir"] == "out"]
        started = next(i for i, e in enumerate(events) if e["type"] == "input_audio_buffer.speech_started")
        first_done = next(i for i, e in enumerate(events) if e["type"] == "response.done")
        decoder = codec.Decoder()
        decode_all(decoder, events[: started + 1])
        decoder.interrupt_events(0, None)
        out = decode_all(decoder, events[started + 1 : first_done + 1])
        self.assertEqual([type(e) for e in out], [SpeechStopped, Usage, Idle])
        self.assertEqual(
            decoder.take_outgoing(),
            [
                codec.response_cancel(),
                codec.item_delete("item_Ewl6O9Cy6oBR2jIK4M3kX"),
                codec.item_delete("item_Ewl6LvEAOz3nqyLL5kQuM"),
            ],
        )

    def test_new_speech_or_a_brain_request_clears_the_mark(self) -> None:
        for clear in ("speech", "request"):
            with self.subTest(clear):
                decoder = codec.Decoder()
                decoder.decode(SPEECH_STARTED, 1)
                decoder.interrupt_events(0, None)
                if clear == "speech":
                    decoder.decode({**SPEECH_STARTED, "item_id": "u2"}, 2)
                else:
                    decoder.response_requested()
                self.assertFalse(decoder.discard_pending)
                out = decode_all(decoder, [{**SPEECH_STOPPED, "item_id": "u2"}, created("r1"), audio("r1", "m1")])
                self.assertEqual([type(e) for e in out], [SpeechStopped, AudioOut])
                self.assertEqual(decoder.take_outgoing(), [])

    def test_silence_follows_the_configured_turn_detection(self) -> None:
        cases = {
            codec.TurnDetection(): 1000,
            codec.TurnDetection(silence_duration_ms=300): 1000,
            codec.TurnDetection(silence_duration_ms=700): 1400,
            codec.TurnDetection(type="semantic_vad"): 8000,
            codec.TurnDetection(type="semantic_vad", eagerness="high"): 4000,
            codec.TurnDetection(type="semantic_vad", eagerness="low"): 16000,
        }
        for td, ms in cases.items():
            with self.subTest(td):
                self.assertEqual(td.end_of_turn_silence_ms(), ms)
                decoder = codec.Decoder(td)
                decoder.decode(SPEECH_STARTED, 1)
                sent = decoder.interrupt_events(0, None)
                self.assertEqual(sent[0], codec.audio_clear())
                pcm = b"".join(base64.b64decode(e["audio"]) for e in sent[1:])
                self.assertEqual(pcm, bytes(2 * codec.RATE * ms // 1000))

    def test_silence_comes_in_200_ms_pieces(self) -> None:
        pieces = codec.silence(1000)
        self.assertEqual(len(pieces), 5)
        self.assertEqual({len(base64.b64decode(p["audio"])) for p in pieces}, {2 * codec.RATE // 5})
        with self.assertRaises(ValueError):
            codec.silence(0)


class DecoderStateTest(unittest.TestCase):
    def test_requested_response_blocks_idle(self) -> None:
        decoder = codec.Decoder()
        self.assertTrue(decoder.idle)
        decoder.response_requested()
        self.assertFalse(decoder.idle)
        decoder.decode({"type": "response.created", "response": {"id": "r1"}}, 1)
        self.assertEqual(decoder.active_response_id, "r1")
        decoder.response_requested()
        out = decoder.decode({"type": "response.done", "response": {"id": "r1", "status": "completed"}}, 2)
        self.assertEqual(out, [])  # another response is on its way: not idle
        out = decoder.decode(
            {"type": "error", "error": {"type": "invalid_request_error", "code": "x", "message": "m"}}, 3
        )
        self.assertTrue(decoder.idle)

    def test_benign_error_keeps_the_request_pending(self) -> None:
        decoder = codec.Decoder()
        decoder.response_requested()
        benign = {"type": "error", "error": {"type": "invalid_request_error", "code": "response_cancel_not_active"}}
        self.assertEqual(decoder.decode(benign, 1), [])
        self.assertFalse(decoder.idle)

    def test_speech_state(self) -> None:
        decoder = codec.Decoder()
        decoder.decode({"type": "input_audio_buffer.speech_started", "audio_start_ms": 0, "item_id": "u"}, 10)
        self.assertTrue(decoder.speaking)
        decoder.decode({"type": "input_audio_buffer.speech_stopped", "audio_end_ms": 900, "item_id": "u"}, 20)
        self.assertFalse(decoder.speaking)
        self.assertEqual(decoder.last_speech_stopped_us, 20)

    def test_connection_lost_closes_open_state(self) -> None:
        decoder = codec.Decoder()
        events = load_synthetic("two_audio_items")
        decode_all(decoder, events)
        decoder.decode(
            {
                "type": "response.function_call_arguments.done",
                "response_id": "resp_syn_t",
                "call_id": "c1",
                "name": "f",
                "arguments": "{}",
            },
            5,
        )
        out = decoder.connection_lost(99, ("c0",))
        self.assertEqual(
            out, [ResponseDone(1, 12000, recv_t_us=99), ToolCancel(("c1", "c0"), recv_t_us=99), Idle(recv_t_us=99)]
        )
        self.assertTrue(decoder.idle)
        self.assertIsNone(decoder.session_id)
        self.assertEqual(decoder.interrupt_events(0, 1), [])  # that conversation is gone
        out = decode_all(decoder, events)  # numbering continues on the next connection
        self.assertEqual({a.response for a in out if isinstance(a, AudioOut)}, {2})
        self.assertEqual(codec.Decoder().connection_lost(1), [])

    def test_a_repeated_done_for_an_ended_response_is_ignored(self) -> None:
        # halt_mid_speech_1: the completed response got a second response.done (cancelled,
        # turn_detected) with the same usage once the user spoke.
        raw = load_raw("halt_mid_speech_1")
        events = [d["event"] for d in raw if d["dir"] == "out"]
        decoder = codec.Decoder()
        out = decode_all(decoder, events)
        created_count = sum(1 for e in events if e["type"] == "response.created")
        self.assertEqual(created_count, 2)
        self.assertEqual(sum(1 for e in events if e["type"] == "response.done"), 3)
        self.assertEqual(sum(1 for e in out if isinstance(e, Usage)), created_count)
        self.assertEqual(sum(1 for e in out if isinstance(e, ResponseDone)), created_count)
        self.assertEqual(decoder.repeated_done, 1)

    def test_unknown_types_are_counted(self) -> None:
        decoder = codec.Decoder()
        self.assertEqual(decoder.decode({"type": "brand.new"}, 1), [])
        decoder.decode({"type": "brand.new"}, 2)
        decoder.decode({"no_type": True}, 3)
        self.assertEqual(dict(decoder.unknown_types), {"brand.new": 2, "None": 1})

    def test_ready_once_per_connection(self) -> None:
        decoder = codec.Decoder()
        decoder.decode({"type": "session.created", "session": {"id": "s1"}}, 1)
        self.assertEqual(
            decoder.decode({"type": "session.updated", "session": {"id": "s1"}}, 2), [Ready("s1", recv_t_us=2)]
        )
        self.assertEqual(decoder.decode({"type": "session.updated", "session": {"id": "s1"}}, 3), [])


if __name__ == "__main__":
    unittest.main()
