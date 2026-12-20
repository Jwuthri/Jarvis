"""Gemini Live codec: config and client messages, sdk_call translation, and the decoder over synthetic fixtures."""

import base64
import json
import unittest
from pathlib import Path
from typing import Any

from jarvis.live import gemini_codec as codec
from jarvis.live.base import (
    AudioOut,
    Error,
    Idle,
    Interrupted,
    Ready,
    ResponseDone,
    ResumeToken,
    SessionConfig,
    SpeechStarted,
    SpeechStopped,
    ToolCall,
    ToolCancel,
    Transcript,
    Usage,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "gemini_synthetic"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
TOOL = {
    "name": "look_closely",
    "description": "Read the shared window closely.",
    "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"], "additionalProperties": False},
}
CFG = SessionConfig(model="gemini-live-1", instructions="Be brief.", voice="Kore", language="en-US", tools=[TOOL])
LIVE1 = codec.MODELS["gemini-live-1"]
S = 1_000_000  # one second in microseconds


def load(name: str) -> list[dict[str, Any]]:
    data = json.loads((FIXTURES / f"{name}.json").read_text())
    assert data["source"].startswith("synthetic"), name
    return data["messages"]


def replay(decoder: codec.Decoder, messages: list[dict[str, Any]], start_us: int = 0) -> list[Any]:
    events: list[Any] = []
    for i, message in enumerate(messages):
        events.extend(decoder.decode(message, start_us + i * 1000))
    return events


def audio_message(samples: int) -> dict[str, Any]:
    data = base64.b64encode(b"\x01\x00" * samples).decode()
    return {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": data}}]}}}


def text_message(text: str) -> dict[str, Any]:
    return {"serverContent": {"outputTranscription": {"text": text}}}


def sent_texts(messages: list[dict[str, Any]]) -> list[str]:
    return [p["text"] for m in messages if "clientContent" in m for t in m["clientContent"]["turns"] for p in t["parts"]]


class ProfileTest(unittest.TestCase):
    def test_default_is_the_newest_ga_model(self) -> None:
        self.assertEqual(codec.DEFAULT_MODEL, "gemini-live-1")
        self.assertEqual(codec.profile("gemini-live-1", "developer").max_connection_s, 3600)
        self.assertEqual(codec.profile(codec.DEFAULT_VERTEX_MODEL, "vertex").model, "gemini-3.8-live")

    def test_unknown_model_or_platform_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "unknown Gemini Live model"):
            codec.profile("gemini-live-duplex-1", "developer")
        with self.assertRaisesRegex(ValueError, "not documented on the vertex platform"):
            codec.profile("gemini-4-live", "vertex")


class ConfigTest(unittest.TestCase):
    def test_connect_config_shape(self) -> None:
        config = codec.connect_config(CFG, LIVE1)
        self.assertEqual(config["responseModalities"], ["AUDIO"])
        self.assertEqual(config["speechConfig"], {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Kore"}}, "languageCode": "en-US"})
        self.assertEqual(config["systemInstruction"], {"parts": [{"text": "Be brief."}]})
        self.assertEqual(config["thinkingConfig"], {"thinkingLevel": "MINIMAL"})
        self.assertEqual(config["sessionResumption"], {})
        self.assertEqual(config["contextWindowCompression"], {"slidingWindow": {}})
        self.assertEqual(config["realtimeInputConfig"]["activityHandling"], "START_OF_ACTIVITY_INTERRUPTS")
        declaration = config["tools"][0]["functionDeclarations"][0]
        self.assertEqual(declaration["behavior"], "NON_BLOCKING")
        self.assertEqual(declaration["parametersJsonSchema"], TOOL["parameters"])
        self.assertNotIn("mediaResolution", config)
        self.assertNotIn("customVocabulary", config["inputAudioTranscription"])

    def test_options(self) -> None:
        cfg = SessionConfig(model="gemini-3.8-live", instructions="x", voice="Puck", language="de-DE", vocabulary=["Jarvis"])
        config = codec.connect_config(
            cfg,
            codec.MODELS["gemini-3.8-live"],
            vad=codec.Vad(start_sensitivity="START_SENSITIVITY_LOW", silence_duration_ms=500),
            compression=codec.Compression(trigger_tokens=67000, target_tokens=42000),
            media_resolution="MEDIA_RESOLUTION_LOW",
            resume_handle="h1",
        )
        self.assertNotIn("thinkingConfig", config)  # 3.8-live takes no thinking level
        self.assertNotIn("tools", config)
        self.assertEqual(config["inputAudioTranscription"], {"customVocabulary": ["Jarvis"]})
        self.assertEqual(
            config["realtimeInputConfig"]["automaticActivityDetection"],
            {"startOfSpeechSensitivity": "START_SENSITIVITY_LOW", "silenceDurationMs": 500},
        )
        self.assertEqual(config["contextWindowCompression"], {"slidingWindow": {"targetTokens": 42000}, "triggerTokens": 67000})
        self.assertEqual(config["mediaResolution"], "MEDIA_RESOLUTION_LOW")
        self.assertEqual(config["sessionResumption"], {"handle": "h1"})

    def test_invalid_config_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "does not match"):
            codec.connect_config(CFG, codec.MODELS["gemini-4-live"])
        with self.assertRaisesRegex(ValueError, "BCP-47"):
            codec.connect_config(SessionConfig(model="gemini-live-1", instructions="", voice="Kore", language="en"), LIVE1)
        with self.assertRaisesRegex(ValueError, "lacks description"):
            codec.connect_config(SessionConfig(model="gemini-live-1", instructions="", voice="Kore", language="en-US", tools=[{"name": "x", "parameters": {}}]), LIVE1)
        with self.assertRaises(ValueError):
            codec.Vad(start_sensitivity="HIGH")
        with self.assertRaises(ValueError):
            codec.Vad(silence_duration_ms=0)
        with self.assertRaises(ValueError):
            codec.Compression(trigger_tokens=100, target_tokens=100)
        with self.assertRaises(ValueError):
            codec.connect_config(CFG, LIVE1, media_resolution="MEDIA_RESOLUTION_HUGE")


class MessageTest(unittest.TestCase):
    def test_audio_video_and_text(self) -> None:
        audio = codec.audio_input(b"\x01\x02\x03\x04")
        self.assertEqual(audio, {"realtimeInput": {"audio": {"data": "AQIDBA==", "mimeType": "audio/pcm;rate=16000"}}})
        with self.assertRaises(ValueError):
            codec.audio_input(b"\x01")
        self.assertEqual(codec.video_frame(JPEG)["realtimeInput"]["video"]["mimeType"], "image/jpeg")
        with self.assertRaises(ValueError):
            codec.video_frame(b"\x89PNG")
        self.assertEqual(codec.audio_stream_end(), {"realtimeInput": {"audioStreamEnd": True}})
        self.assertEqual(
            codec.client_turns(["a", "b"], turn_complete=False),
            {"clientContent": {"turns": [{"role": "user", "parts": [{"text": "a"}]}, {"role": "user", "parts": [{"text": "b"}]}], "turnComplete": False}},
        )

    def test_tool_responses(self) -> None:
        message = codec.tool_responses([("c1", "look_closely", {"answer": "42"})], "when_idle")
        self.assertEqual(
            message,
            {"toolResponse": {"functionResponses": [{"id": "c1", "name": "look_closely", "response": {"answer": "42"}, "scheduling": "WHEN_IDLE"}]}},
        )
        self.assertEqual(codec.tool_responses([("c", "n", {})], "silent")["toolResponse"]["functionResponses"][0]["scheduling"], "SILENT")
        with self.assertRaises(ValueError):
            codec.tool_responses([("c", "n", {})], "later")  # type: ignore[arg-type]

    def test_sdk_call(self) -> None:
        self.assertEqual(
            codec.sdk_call(codec.audio_input(b"\x01\x02")),
            ("send_realtime_input", {"audio": {"data": b"\x01\x02", "mime_type": "audio/pcm;rate=16000"}}),
        )
        method, kwargs = codec.sdk_call(codec.video_frame(JPEG))
        self.assertEqual((method, kwargs["video"]["data"]), ("send_realtime_input", JPEG))
        self.assertEqual(codec.sdk_call(codec.audio_stream_end()), ("send_realtime_input", {"audio_stream_end": True}))
        self.assertEqual(
            codec.sdk_call(codec.client_turns(["hi"], turn_complete=True)),
            ("send_client_content", {"turns": [{"role": "user", "parts": [{"text": "hi"}]}], "turn_complete": True}),
        )
        self.assertEqual(
            codec.sdk_call(codec.tool_responses([("c1", "n", {"ok": True})], "interrupt")),
            ("send_tool_response", {"function_responses": [{"id": "c1", "name": "n", "response": {"ok": True}, "scheduling": "INTERRUPT"}]}),
        )
        with self.assertRaises(ValueError):
            codec.sdk_call({"setup": {}})

    def test_redact_and_duration(self) -> None:
        self.assertEqual(codec.redact("wss://x/y?key=AIzaSyA1234567890abcdefghijklmnopqrstu&alt=1"), "wss://x/y?key=<redacted>&alt=1")
        self.assertEqual(codec.redact("token eyJhbGciOi.payload.sig"), "token <redacted>")
        self.assertEqual(codec.parse_duration_s("50s"), 50.0)
        self.assertEqual(codec.parse_duration_s("1.5s"), 1.5)
        with self.assertRaises(ValueError):
            codec.parse_duration_s(50)


class DecoderFixtureTest(unittest.TestCase):
    def test_plain_turn(self) -> None:
        decoder = codec.Decoder()
        decoder.open_connection("gemini-live-1#1")
        events = replay(decoder, load("plain_turn"))
        kinds = [type(e).__name__ for e in events]
        self.assertEqual(kinds[:2], ["Ready", "SpeechStarted"])
        self.assertEqual(events[0].session_id, "gemini-live-1#1")
        audio = [e for e in events if isinstance(e, AudioOut)]
        self.assertEqual([e.response for e in audio], [1, 1])
        done = [e for e in events if isinstance(e, ResponseDone)]
        self.assertEqual([(d.response, d.total_samples) for d in done], [(1, 7200)])
        user_finals = [e.text for e in events if isinstance(e, Transcript) and e.role == "user" and e.final]
        self.assertEqual(user_finals, ["What is two plus two?"])
        model = [e for e in events if isinstance(e, Transcript) and e.role == "model"]
        # Text before the first audio is held until the response has a number.
        self.assertEqual([(e.text, e.final, e.response) for e in model], [
            ("Two plus", False, 1), ("Two plus two is four.", False, 1), ("Two plus two is four.", True, 1),
        ])
        self.assertIn(SpeechStopped, map(type, events))
        self.assertEqual(sum(isinstance(e, Idle) for e in events), 1)
        usage = next(e for e in events if isinstance(e, Usage))
        self.assertEqual(usage.tokens_by_modality, {"text_in": 300, "audio_in": 112, "audio_out": 96})
        self.assertEqual(usage.context_tokens, 412)
        self.assertEqual([e.token for e in events if isinstance(e, ResumeToken)], ["handle-plain-1"])
        self.assertEqual(decoder.resume_handle, "handle-plain-1")
        self.assertEqual(decoder.voice_activity_seen, 2)
        self.assertEqual(dict(decoder.unknown_fields), {})

    def test_barge_in(self) -> None:
        decoder = codec.Decoder()
        events = replay(decoder, load("barge_in"))
        self.assertEqual([e.response for e in events if isinstance(e, Interrupted)], [1])
        self.assertFalse(any(isinstance(e, ResponseDone) for e in events))
        # The first utterance is final at the new speech; the second at no boundary yet.
        user_finals = [e.text for e in events if isinstance(e, Transcript) and e.role == "user" and e.final]
        self.assertEqual(user_finals, ["Tell me a story."])
        self.assertFalse(any(isinstance(e, Transcript) and e.role == "model" and e.final for e in events))
        self.assertFalse(decoder.generating())

    def test_tool_call_then_answer(self) -> None:
        decoder = codec.Decoder()
        events = replay(decoder, load("tool_call"))
        calls = [e for e in events if isinstance(e, ToolCall)]
        self.assertEqual([(c.call_id, c.name, c.args) for c in calls], [("function-call-1", "look_closely", {"question": "What is the error?"})])
        self.assertTrue(decoder.has_open_calls)
        self.assertEqual([d.response for d in events if isinstance(d, ResponseDone)], [1, 2])
        self.assertEqual([e for e in events if isinstance(e, ResumeToken)], [])
        self.assertTrue(decoder.take_call("function-call-1"))
        self.assertFalse(decoder.take_call("function-call-1"))

    def test_tool_cancel(self) -> None:
        decoder = codec.Decoder()
        events = replay(decoder, load("tool_cancel"))
        self.assertEqual([e.ids for e in events if isinstance(e, ToolCancel)], [("function-call-7",)])
        self.assertFalse(decoder.has_open_calls)

    def test_go_away(self) -> None:
        decoder = codec.Decoder()
        events = replay(decoder, load("go_away"))
        self.assertEqual([e.token for e in events if isinstance(e, ResumeToken)], ["handle-go-away-2"])
        self.assertEqual(decoder.go_away_s, 50.0)
        events = decoder.decode({"goAway": {"timeLeft": "soon"}}, 0)
        self.assertEqual([e.code for e in events if isinstance(e, Error)], ["bad_go_away"])
        self.assertEqual(decoder.go_away_s, 0.0)

    def test_declined_turn_ends_the_wait(self) -> None:
        decoder = codec.Decoder()
        events = replay(decoder, load("declined_turn"))
        self.assertTrue(decoder.idle(10 * 1000))
        self.assertIsInstance(events[-1], Idle)
        self.assertEqual([e.text for e in events if isinstance(e, Transcript) and e.final], ["Hmm, never mind."])


class DecoderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.decoder = codec.Decoder(reply_wait_us=3 * S)
        self.decoder.open_connection("c")

    def feed(self, *messages: dict[str, Any], t: int = 0) -> list[Any]:
        return [e for m in messages for e in self.decoder.decode(m, t)]

    def start_turn(self, text: str = "Hello there, how are you today?", samples: int = 24000) -> None:
        self.feed(text_message(text), audio_message(samples))

    def test_cut_running_response_sends_note_and_cut_transcript(self) -> None:
        self.start_turn("One two three four five six seven eight nine ten.", samples=4 * 24000)
        out = self.decoder.interrupt_events(1500, 1, 0)
        cuts = self.decoder.take_cut_transcripts(0)
        self.assertEqual(len(cuts), 1)
        self.assertTrue(cuts[0].cut and cuts[0].final and cuts[0].response == 1)
        heard = cuts[0].text
        self.assertTrue("One two three four five six seven eight nine ten.".startswith(heard))
        self.assertLess(len(heard.split()), 10)
        self.assertEqual(len(out), 1)
        self.assertFalse(out[0]["clientContent"]["turnComplete"])
        self.assertIn(f'"{heard}"', sent_texts(out)[0])
        # Each response is cut once; later text of it is not shown.
        self.assertEqual(self.decoder.interrupt_events(2000, 1, 0), [])
        self.assertFalse(any(isinstance(e, Transcript) for e in self.feed(text_message(" more"))))

    def test_cut_with_nothing_heard(self) -> None:
        self.start_turn()
        out = self.decoder.interrupt_events(0, 1, 0)
        self.assertEqual(self.decoder.take_cut_transcripts(0)[0].text, "")
        self.assertEqual(sent_texts(out), [codec.NONE_HEARD_NOTE])

    def test_cut_heard_in_full_changes_nothing(self) -> None:
        self.start_turn(samples=2400)
        self.feed({"serverContent": {"generationComplete": True}}, {"serverContent": {"turnComplete": True}})
        self.assertEqual(self.decoder.interrupt_events(100, 1, 0), [])
        self.assertEqual(self.decoder.take_cut_transcripts(0), [])

    def test_note_for_ended_response_waits_for_newer_generation(self) -> None:
        self.start_turn()
        self.feed({"serverContent": {"generationComplete": True}}, {"serverContent": {"turnComplete": True}})
        self.start_turn("A newer answer.")  # response 2 is generating
        self.assertEqual(self.decoder.interrupt_events(0, 1, 0), [])
        self.feed({"serverContent": {"generationComplete": True}})
        self.assertEqual(self.decoder.take_outgoing(), [])
        self.feed({"serverContent": {"turnComplete": True}})
        self.assertEqual(sent_texts(self.decoder.take_outgoing()), [codec.NONE_HEARD_NOTE])

    def test_unknown_response_number_gives_nothing(self) -> None:
        self.assertEqual(self.decoder.interrupt_events(100, 5, 0), [])

    def test_discard_running_response_without_audio(self) -> None:
        self.feed(text_message("I was about to say"))
        out = self.decoder.interrupt_events(0, None, 0)
        self.assertEqual(sent_texts(out), [codec.DISCARDED_NOTE])
        later = self.feed(audio_message(2400), text_message(" more"), {"toolCall": {"functionCalls": [{"id": "x", "name": "look_closely", "args": {}}]}})
        self.assertEqual(later, [])
        # The call of the discarded reply is closed with a silent result instead of reaching the session.
        closing = self.decoder.take_outgoing()
        self.assertEqual(closing[0]["toolResponse"]["functionResponses"][0]["scheduling"], "SILENT")
        self.assertFalse(self.decoder.has_open_calls)
        events = self.feed({"serverContent": {"interrupted": True}}, {"serverContent": {"turnComplete": True}})
        self.assertEqual([type(e) for e in events], [Idle])

    def test_discard_running_response_with_audio_only_cancels(self) -> None:
        self.start_turn()
        out = self.decoder.interrupt_events(0, None, 0)
        self.assertEqual(sent_texts(out), [codec.STOPPED_NOTE])
        self.assertEqual(self.decoder.take_cut_transcripts(0), [])
        events = self.feed({"serverContent": {"interrupted": True}})
        self.assertIn(Interrupted(1, recv_t_us=0), events)

    def test_discard_marks_the_expected_reply(self) -> None:
        self.feed({"voiceActivity": {"type": "ACTIVITY_START"}}, {"voiceActivity": {"type": "ACTIVITY_END"}}, t=0)
        self.assertEqual(self.decoder.interrupt_events(0, None, S), [])
        self.assertTrue(self.decoder.discard_pending)
        events = self.feed(audio_message(2400), text_message("Sure."), t=S)
        self.assertEqual(events, [])
        self.assertEqual(sent_texts(self.decoder.take_outgoing()), [codec.DISCARDED_NOTE])
        self.assertFalse(self.decoder.discard_pending)

    def test_new_speech_clears_the_pending_discard(self) -> None:
        self.feed({"voiceActivity": {"type": "ACTIVITY_END"}}, t=0)
        self.decoder.interrupt_events(0, None, S)
        self.feed({"voiceActivity": {"type": "ACTIVITY_START"}}, t=S)
        self.assertFalse(self.decoder.discard_pending)
        self.assertTrue(any(isinstance(e, AudioOut) for e in self.feed(audio_message(2400))))

    def test_brain_request_clears_the_pending_discard(self) -> None:
        self.feed({"voiceActivity": {"type": "ACTIVITY_END"}}, t=0)
        self.decoder.interrupt_events(0, None, S)
        self.decoder.reply_requested(S, results=False)
        self.assertFalse(self.decoder.discard_pending)

    def test_discard_after_the_wait_ran_out_marks_nothing(self) -> None:
        self.feed({"voiceActivity": {"type": "ACTIVITY_END"}}, t=0)
        self.assertEqual(self.decoder.interrupt_events(0, None, 4 * S), [])
        self.assertFalse(self.decoder.discard_pending)

    def test_discard_while_user_speaks_ends_and_mutes_the_utterance(self) -> None:
        self.feed({"voiceActivity": {"type": "ACTIVITY_START"}}, {"serverContent": {"inputTranscription": {"text": "Jarvis st"}}})
        out = self.decoder.interrupt_events(0, None, 0)
        self.assertIn(codec.audio_stream_end(), out)
        self.assertTrue(self.decoder.discard_pending)
        self.assertEqual(self.feed({"serverContent": {"inputTranscription": {"text": "op"}}}), [])
        events = self.feed({"voiceActivity": {"type": "ACTIVITY_END"}}, audio_message(2400))
        self.assertEqual([type(e) for e in events], [SpeechStopped])
        self.assertEqual(sent_texts(self.decoder.take_outgoing()), [codec.DISCARDED_NOTE])
        # New speech is heard again.
        events = self.feed({"voiceActivity": {"type": "ACTIVITY_START"}}, {"serverContent": {"inputTranscription": {"text": "Hi"}}})
        self.assertEqual([type(e) for e in events], [SpeechStarted, Transcript])

    def test_recorded_results_are_told(self) -> None:
        out = self.decoder.interrupt_events(0, None, 0, recorded=True)
        self.assertEqual(sent_texts(out), [codec.TOOLS_NOTE])

    def test_results_for_reply_mark_the_note(self) -> None:
        self.decoder.reply_requested(0, results=True)
        self.feed(text_message("The file"))  # the reply to the results, no audio yet
        out = self.decoder.interrupt_events(0, None, 0)
        self.assertEqual(sent_texts(out), [codec.DISCARDED_NOTE + codec.UNHEARD_TOOLS])

    def test_cut_reply_to_results_with_no_word_heard_mentions_tools(self) -> None:
        self.decoder.reply_requested(0, results=True)
        self.start_turn()
        out = self.decoder.interrupt_events(0, 1, 0)
        self.assertEqual(sent_texts(out), [codec.NONE_HEARD_NOTE + codec.UNHEARD_TOOLS])

    def test_replace_running(self) -> None:
        self.assertEqual(self.decoder.replace_running(), [])
        self.feed(text_message("thinking aloud"))
        self.assertEqual(self.decoder.replace_running(), [codec.DISCARDED_NOTE])
        self.assertEqual(self.decoder.replace_running(), [])
        self.decoder = codec.Decoder()
        self.start_turn()
        self.assertEqual(self.decoder.replace_running(), [])  # with audio: the session cuts it by number

    def test_reply_wait_and_expiry(self) -> None:
        self.decoder.reply_requested(0, results=False)
        self.assertFalse(self.decoder.idle(S))
        self.assertEqual(self.decoder.wait_ends_us(), 3 * S)
        self.assertEqual(self.decoder.expire_wait(S), [])
        self.assertEqual([type(e) for e in self.decoder.expire_wait(3 * S)], [Idle])
        self.assertTrue(self.decoder.idle(3 * S))
        self.assertIsNone(self.decoder.wait_ends_us())

    def test_output_after_generation_complete_starts_a_new_response(self) -> None:
        self.start_turn()
        self.feed({"serverContent": {"generationComplete": True}})
        events = self.feed(audio_message(2400))
        self.assertEqual([e.response for e in events if isinstance(e, AudioOut)], [2])

    def test_audio_format_and_parts(self) -> None:
        wrong = {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=16000", "data": "AAAA"}}]}}}
        self.assertEqual([e.code for e in self.feed(wrong) if isinstance(e, Error)], ["unexpected_audio_format"])
        raw = {"serverContent": {"modelTurn": {"parts": [{"text": "thinking"}, {"inlineData": {"mimeType": "audio/pcm", "data": b"\x00\x00\x01\x00"}}]}}}
        audio = [e for e in self.feed(raw) if isinstance(e, AudioOut)]
        self.assertEqual(audio[0].pcm, b"\x00\x00\x01\x00")
        self.assertEqual(self.decoder.ignored_fields["modelTurn.part"], 1)

    def test_bad_tool_calls(self) -> None:
        events = self.feed({"toolCall": {"functionCalls": [{"id": "a", "name": "n", "args": [1]}, {"name": "n"}]}})
        self.assertEqual([e.code for e in events], ["bad_tool_arguments", "bad_tool_call"])
        self.assertFalse(self.decoder.has_open_calls)
        self.decoder.reopen_call("a", "n")
        self.assertTrue(self.decoder.take_call("a"))

    def test_unknown_and_ignored_fields_are_counted(self) -> None:
        self.feed({"somethingNew": {}}, {"serverContent": {"waitingForInput": True, "brandNew": 1}})
        self.assertEqual(self.decoder.unknown_fields["somethingNew"], 1)
        self.assertEqual(self.decoder.unknown_fields["serverContent.brandNew"], 1)
        self.assertEqual(self.decoder.ignored_fields["waitingForInput"], 1)

    def test_connection_lost(self) -> None:
        self.feed({"toolCall": {"functionCalls": [{"id": "c1", "name": "n", "args": {}}]}})
        self.start_turn(samples=2400)
        events = self.decoder.connection_lost(5, ("held",))
        self.assertEqual(events, [ResponseDone(1, 2400, recv_t_us=5), ToolCancel(("c1", "held"), recv_t_us=5), Idle(recv_t_us=5)])
        self.assertFalse(self.decoder.generating())
        # Numbers continue on the next connection.
        self.assertEqual([e.response for e in self.feed(audio_message(10)) if isinstance(e, AudioOut)], [2])

    def test_transcript_after_turn_complete_belongs_to_that_turn(self) -> None:
        self.start_turn("Two plus two", samples=2400)
        self.feed({"serverContent": {"generationComplete": True}}, {"serverContent": {"turnComplete": True}})
        events = self.feed(text_message(" is four."))
        self.assertEqual(events, [Transcript("model", "is four.", True, 1, recv_t_us=0)])
        self.assertEqual(self.decoder.late_transcripts, 1)
        self.assertFalse(self.decoder.generating())
        # When a reply is expected, text starts the new turn instead.
        self.decoder.reply_requested(0, results=False)
        self.feed(text_message("Next."))
        self.assertTrue(self.decoder.generating())
        self.assertEqual([e.response for e in self.feed(audio_message(10)) if isinstance(e, AudioOut)], [2])

    def test_text_parts_alone_start_no_turn(self) -> None:
        self.feed({"serverContent": {"modelTurn": {"parts": [{"text": "**Thinking**"}]}}})
        self.assertFalse(self.decoder.generating())

    def test_voice_activity_type_field_names(self) -> None:
        events = self.feed({"voiceActivity": {"voiceActivityType": "ACTIVITY_START"}}, {"voiceActivity": {"type": "ACTIVITY_END"}})
        self.assertEqual([type(e) for e in events], [SpeechStarted, SpeechStopped])
        self.assertEqual(self.feed({"voiceActivity": {"type": "TYPE_UNSPECIFIED"}}), [])
        self.assertEqual(self.decoder.ignored_fields["voiceActivity.TYPE_UNSPECIFIED"], 1)

    def test_ready_once_per_connection(self) -> None:
        self.assertEqual(len(self.feed({"setupComplete": {}}, {"setupComplete": {}})), 1)
        self.decoder.open_connection("d")
        self.assertEqual(self.feed({"setupComplete": {}}), [Ready("d", recv_t_us=0)])


def tool_call(*ids: str, name: str = "delete_file") -> dict[str, Any]:
    return {"toolCall": {"functionCalls": [{"id": i, "name": name, "args": {}} for i in ids]}}


def handle(value: str) -> dict[str, Any]:
    return {"sessionResumptionUpdate": {"newHandle": value, "resumable": True}}


class ToolCallTurnTest(unittest.TestCase):
    """A toolCall joins or opens a model turn (review finding gem-01)."""

    def setUp(self) -> None:
        self.decoder = codec.Decoder(reply_wait_us=3 * S)
        self.decoder.open_connection("c")

    def feed(self, *messages: dict[str, Any], t: int = 0) -> list[Any]:
        return [e for m in messages for e in self.decoder.decode(m, t)]

    def test_a_reply_opening_with_a_call_after_a_halt_is_closed_not_forwarded(self) -> None:
        self.feed({"voiceActivity": {"type": "ACTIVITY_START"}}, {"voiceActivity": {"type": "ACTIVITY_END"}})
        self.assertEqual(self.decoder.interrupt_events(0, None, 1000), [])
        self.assertTrue(self.decoder.discard_pending)
        events = self.feed(tool_call("x1"), t=2000)
        self.assertFalse(any(isinstance(e, ToolCall) for e in events))
        self.assertFalse(self.decoder.discard_pending)
        self.assertFalse(self.decoder.has_open_calls)
        out = self.decoder.take_outgoing()
        self.assertEqual(sent_texts(out), [codec.DISCARDED_NOTE])
        self.assertIn(codec.tool_responses([("x1", "delete_file", codec.DISCARDED_CALL_RESULT)], "silent"), out)
        # The rest of that reply is dropped too.
        self.assertEqual([e for e in self.feed(audio_message(2400), t=3000) if isinstance(e, AudioOut)], [])

    def test_a_call_in_a_discarded_running_reply_is_closed(self) -> None:
        self.feed(text_message("Let me"))
        self.decoder.interrupt_events(0, None, 0)
        self.decoder.take_outgoing()
        events = self.feed(tool_call("x2"))
        self.assertFalse(any(isinstance(e, ToolCall) for e in events))
        self.assertEqual(self.decoder.take_outgoing(), [codec.tool_responses([("x2", "delete_file", codec.DISCARDED_CALL_RESULT)], "silent")])

    def test_a_call_only_turn_holds_client_content_until_it_ends(self) -> None:
        self.feed(text_message("Hello there."), audio_message(24000))
        self.feed({"serverContent": {"generationComplete": True}}, {"serverContent": {"turnComplete": True}})
        events = self.feed(tool_call("c1"), t=10 * S)
        self.assertEqual([e.call_id for e in events if isinstance(e, ToolCall)], ["c1"])
        self.assertTrue(self.decoder.generating())
        self.assertFalse(self.decoder.idle(10 * S))
        # A cut of the older reply would cancel the reply that just called the tool: its note waits.
        self.assertEqual(self.decoder.interrupt_events(500, 1, 10 * S), [])
        self.assertEqual(self.decoder.expire_wait(12 * S), [])
        events = self.decoder.expire_wait(13 * S)
        self.assertEqual(events, [Idle(recv_t_us=13 * S)])
        self.assertFalse(self.decoder.generating())
        self.assertEqual(len(sent_texts(self.decoder.take_outgoing())), 1)  # the held note goes out
        self.assertTrue(self.decoder.has_open_calls)

    def test_a_call_only_turn_ends_with_its_turn_complete(self) -> None:
        self.feed(tool_call("c1"), t=0)
        events = self.feed({"serverContent": {"turnComplete": True}}, t=S)
        self.assertEqual(events, [Idle(recv_t_us=S)])
        self.assertFalse(self.decoder.generating())

    def test_speech_after_the_call_continues_the_same_reply(self) -> None:
        self.feed(tool_call("c1"), t=0)
        events = self.feed(text_message("Checking."), audio_message(2400), t=S)
        self.assertEqual([e.response for e in events if isinstance(e, AudioOut)], [1])
        self.assertEqual(self.decoder.expire_wait(10 * S), [])  # no longer bounded by the reply wait
        self.assertTrue(self.decoder.generating())

    def test_new_input_does_not_discard_a_call_only_turn(self) -> None:
        self.feed(tool_call("c1"))
        self.assertEqual(self.decoder.replace_running(), [])


class ResumptionStateTest(unittest.TestCase):
    """Handles the conversation moved past, and responses kept across a resumed reconnect (gem-03, gem-04)."""

    def setUp(self) -> None:
        self.decoder = codec.Decoder(reply_wait_us=3 * S)
        self.decoder.open_connection("c")

    def feed(self, *messages: dict[str, Any], t: int = 0) -> list[Any]:
        return [e for m in messages for e in self.decoder.decode(m, t)]

    def reply(self, text: str = "Hello there, how are you today?") -> None:
        self.feed(text_message(text), audio_message(24000 * 4))
        self.feed({"serverContent": {"generationComplete": True}}, {"serverContent": {"turnComplete": True}})

    def test_handle_staleness(self) -> None:
        self.feed(handle("h1"))
        self.assertFalse(self.decoder.handle_stale)
        self.reply()
        self.assertTrue(self.decoder.handle_stale)
        self.feed(handle("h2"))
        self.assertFalse(self.decoder.handle_stale)
        self.feed({"sessionResumptionUpdate": {"resumable": False}})
        self.assertTrue(self.decoder.handle_stale)
        self.assertEqual(self.decoder.resume_handle, "h2")
        self.feed(handle("h3"), tool_call("c1"))
        self.assertTrue(self.decoder.handle_stale)
        self.decoder.connection_lost(0)
        self.assertTrue(self.decoder.handle_stale)  # the adapter reads it before reconnecting
        self.decoder.open_connection("d", resumed=True)
        self.assertFalse(self.decoder.handle_stale)

    def test_a_resumed_connection_can_still_cut_a_saved_reply(self) -> None:
        self.reply()
        self.feed(handle("h1"))
        self.decoder.connection_lost(0)
        self.decoder.open_connection("d", resumed=True)
        out = self.decoder.interrupt_events(1500, 1, 0)
        self.assertEqual(len(sent_texts(out)), 1)
        cuts = self.decoder.take_cut_transcripts(0)
        self.assertEqual([(c.response, c.cut) for c in cuts], [(1, True)])
        self.assertTrue(cuts[0].text and "today" not in cuts[0].text)

    def test_a_new_conversation_or_an_unsaved_reply_cannot_be_cut(self) -> None:
        self.reply()
        self.feed(handle("h1"))
        self.reply("A second reply nobody saved.")
        self.decoder.connection_lost(0)
        self.decoder.open_connection("d", resumed=True)
        self.assertEqual(self.decoder.interrupt_events(500, 2, 0), [])  # after h1: not in the resumed state
        self.decoder.connection_lost(0)
        self.decoder.open_connection("e", resumed=False)
        self.decoder.connection_lost(0)
        self.decoder.open_connection("f", resumed=True)
        self.assertEqual(self.decoder.interrupt_events(500, 1, 0), [])  # a fresh connection forgot them


class SetupFailureTest(unittest.TestCase):
    def test_refused_and_transient_codes(self) -> None:
        refused = [1007, 1008, 400, 401, 403, 404]
        transient = [None, 1000, 1006, 1011, 408, 429, 500, 503]
        self.assertEqual([codec.setup_refused(c) for c in refused], [True] * len(refused))
        self.assertEqual([codec.setup_refused(c) for c in transient], [False] * len(transient))

    def test_default_voice_is_sent(self) -> None:
        cfg = SessionConfig(model="gemini-live-1", instructions="x", voice=codec.DEFAULT_VOICE, language="en-US")
        voice = codec.connect_config(cfg, LIVE1)["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"]
        self.assertEqual(voice, "Zephyr")


if __name__ == "__main__":
    unittest.main()
