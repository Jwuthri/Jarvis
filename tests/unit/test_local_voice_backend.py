import asyncio
import json
import logging
import unittest
from collections.abc import Callable
from typing import Any

from jarvis.live.base import (
    AudioOut,
    BackendClosedError,
    Closed,
    Error,
    Idle,
    Interrupted,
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
from jarvis.live.local_voice.backend import CONTEXT_FULL, STILL_RUNNING, TALK_FAILED_SPEECH, LocalVoiceBackend
from jarvis.live.local_voice.base import LocalVoiceError, TalkError
from jarvis.live.openai_codec import heard_words

from tests.unit.local_voice_fakes import (
    FakeClock,
    FakeSpeechToText,
    FakeTalk,
    FakeTextToSpeech,
    StreamingTextToSpeech,
    noise,
    samples_of,
    speech,
    talk_reply,
)

TOOLS = [
    {
        "name": "look_closely",
        "description": "Look at the shared window.",
        "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
    },
    {
        "name": "run_task",
        "description": "Start a job.",
        "parameters": {"type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"]},
    },
]
LONG = "This answer is long enough for the user to cut it off."


def quiet(ms: int, seed: int = 0) -> bytes:
    return noise(ms, -70.0, seed=seed)


def user_texts(messages: list[dict[str, Any]]) -> list[str]:
    return [m["content"] for m in messages if m["role"] == "user"]


class LocalVoiceTestCase(unittest.IsolatedAsyncioTestCase):
    def make(
        self,
        *,
        texts: tuple[str, ...] = (),
        replies: tuple[Any, ...] = (),
        pace: float = 1000.0,
        stt: FakeSpeechToText | None = None,
        tts: FakeTextToSpeech | None = None,
        clock: FakeClock | None = None,
    ) -> LocalVoiceBackend:
        self.stt = stt if stt is not None else FakeSpeechToText(texts)
        self.tts = tts if tts is not None else FakeTextToSpeech()
        self.talk = FakeTalk(replies)
        timing: dict[str, Any] = {} if clock is None else {"clock": clock, "sleep": clock.sleep}
        self.backend = LocalVoiceBackend(stt=self.stt, tts=self.tts, talk=self.talk, pace=pace, **timing)
        self.events: list[Any] = []
        self.reader: asyncio.Task[None] | None = None
        self.seed = 1
        return self.backend

    async def connect(self, *, floor_dbfs: float = -70.0) -> str:
        await self.backend.connect(
            SessionConfig(model="fake", instructions="Be brief.", voice="default", language="en-US", vocabulary=["Jarvis"], tools=TOOLS)
        )
        self.reader = asyncio.create_task(self._read())
        self.floor_dbfs = floor_dbfs
        await self.backend.send_audio(noise(1000, floor_dbfs))  # sets the noise floor
        ready = await self.wait_for(Ready)
        return ready.session_id

    async def _read(self) -> None:
        async for event in self.backend.events():
            self.events.append(event)

    async def asyncTearDown(self) -> None:
        if not hasattr(self, "backend"):
            return
        await self.backend.close()
        if self.reader is not None:
            await asyncio.wait_for(self.reader, 2.0)
        for messages, _ in self.talk.requests:
            self.check_request(messages)

    def check_request(self, messages: list[dict[str, Any]]) -> None:
        """Every request is valid Chat Completions: assistant messages hold text or calls; results follow their call;
        the last message is never an assistant message, which the model would go on with instead of answering."""
        self.assertEqual(messages[0], {"role": "system", "content": "Be brief."})
        self.assertNotEqual(messages[-1]["role"], "assistant", messages[-1])
        answered: set[str] = set()
        expected: list[str] = []
        for message in messages[1:]:
            if message["role"] == "assistant":
                self.assertTrue(message.get("content") or message.get("tool_calls"), message)
                self.assertNotEqual(message.get("tool_calls"), [])
                self.assertEqual(expected, [], "every call is answered before the next message")
                expected = [c["id"] for c in message.get("tool_calls", ())]
            elif message["role"] == "tool":
                self.assertIn(message["tool_call_id"], expected)
                self.assertNotIn(message["tool_call_id"], answered)
                answered.add(message["tool_call_id"])
                expected.remove(message["tool_call_id"])
            else:
                self.assertEqual(expected, [], "every call is answered before the next message")

    async def utter(self, ms: int = 600, *, dbfs: float = -20.0) -> None:
        """One utterance and the silence that ends it."""
        self.seed += 1
        await self.backend.send_audio(speech(ms, dbfs=dbfs) + noise(800, self.floor_dbfs, seed=self.seed))

    async def until(self, probe: Callable[[], Any], timeout: float = 2.0) -> Any:
        async with asyncio.timeout(timeout):
            while not (value := probe()):
                await asyncio.sleep(0.002)
        return value

    async def wait_for(self, kind: type, count: int = 1, **fields: Any) -> Any:
        matches = lambda: [e for e in self.events if isinstance(e, kind) and all(getattr(e, k) == v for k, v in fields.items())]  # noqa: E731
        await self.until(lambda: len(matches()) >= count)
        return matches()[count - 1]

    async def settle(self) -> None:
        """Let every task run until nothing changes."""
        for _ in range(20):
            await asyncio.sleep(0.005)

    def of(self, kind: type) -> list[Any]:
        return [e for e in self.events if isinstance(e, kind)]

    def names(self, after: int = 0) -> list[str]:
        """Event names from index ``after``; consecutive AudioOut events count once."""
        names: list[str] = []
        for event in self.events[after:]:
            name = type(event).__name__
            if event.__class__ is Transcript:
                name = f"Transcript.{event.role}"
            if not (name == "AudioOut" and names and names[-1] == "AudioOut"):
                names.append(name)
        return names

    def audio_samples(self, response: int) -> int:
        return sum(len(e.pcm) // 2 for e in self.of(AudioOut) if e.response == response)

    def model_lines(self) -> list[Transcript]:
        return [e for e in self.of(Transcript) if e.role == "model"]


class PreviewTest(LocalVoiceTestCase):
    async def test_second_pass_keeps_the_edit_type_and_graph_target(self):
        original = "In my knowledge, graph links am to Rocket with the relationship own."
        retry = 'In my knowledge graph, link Sam to Rocket with the relationship "owns".'
        edit = "Change the message of my last reminder to water the plant."
        for first, second, expected in (
            (original, retry, retry),
            (original, retry.replace("Rocket", "Launch"), original),
            (original, retry.replace("link ", "unlink "), original),
            (edit, edit[:-1] + "s.", edit[:-1] + "s."),
            (edit, edit.replace("plant", "garden"), edit),
        ):
            stt = FakeSpeechToText((first, second))
            stt.engine = "qwen3-asr-test"
            backend = self.make(stt=stt)
            backend._language = "en-US"
            backend._tools = [{"function": {"name": tool}} for tool in ("knowledge_graph", "revise_reminder")]
            backend._direct_read = lambda _: None
            result = await backend._recognize(speech(500) + noise(120, -70), 120)
            self.assertEqual(result, expected)
            await backend.close()


    async def test_skill_retry_requires_same_operation_and_matching_stored_name(self):
        original = "Run my saved skill called fros."
        for other, accept in (("Run my saved skill called Frost.", True),
                              ("Delete my saved skill called Frost.", False),
                              ("Run my saved skill called Fresh.", False),
                              ("Run my saved skill called Sun.", False)):
            stt = FakeSpeechToText((original, other))
            stt.engine = "qwen3-asr-test"
            backend = self.make(stt=stt)
            backend._language = "en-US"
            backend._direct_read = lambda _: None
            backend._known_skill = {"frost", "sun"}.__contains__
            result = await backend._recognize(speech(500) + noise(120, -70), 120)
            self.assertEqual(result, other if accept else original)
            await backend.close()

    async def test_ambiguous_final_word_cannot_change_target_or_action(self):
        for alternative, expected in (
            ("What is in my local seed? Note.", "What is in my local seed? Note."),
            ("What is in my local secret note?", "What is in my local seed?"),
            ("Delete my local seed note.", "What is in my local seed?"),
        ):
            stt = FakeSpeechToText(("What is in my local seed?", alternative))
            stt.engine = "qwen3-asr-test"
            backend = self.make(stt=stt)
            backend._language = "en-US"
            backend._direct_read = lambda _: None
            result = await backend._recognize(speech(500) + noise(120, -70), 120)
            self.assertEqual(result, expected)
            self.assertEqual(len(stt.calls), 2)
            await backend.close()

    async def test_preview_waits_for_endpoint_and_reuses_unchanged_audio(self):
        stt = FakeSpeechToText(("hello there",))
        stt.engine = "qwen3-asr-test"
        self.make(stt=stt, replies=(talk_reply("Hello again."),))
        await self.connect()
        await self.backend.send_audio(speech(600) + noise(300, -70.0))
        await self.until(lambda: stt.calls)
        self.assertFalse(self.talk.requests)
        self.assertFalse(self.of(ToolCall))
        await self.backend.send_audio(noise(600, -70.0))
        await self.wait_for(ResponseDone)
        self.assertEqual(len(stt.calls), 1)
        self.assertEqual(self.backend.preview_hits, 1)

    async def test_resumed_speech_replaces_preview_before_any_action(self):
        stt = FakeSpeechToText(("what is two plus two", "what is two plus two times three"))
        stt.engine = "qwen3-asr-test"
        self.make(stt=stt, replies=(talk_reply("Eight."),))
        await self.connect()
        await self.backend.send_audio(speech(600) + noise(300, -70.0))
        await self.until(lambda: stt.calls)
        await self.backend.send_audio(speech(500) + noise(900, -70.0))
        await self.wait_for(ResponseDone)
        self.assertEqual(len(stt.calls), 2)
        self.assertEqual(user_texts(self.talk.requests[0][0]), ["what is two plus two times three"])


class TurnTest(LocalVoiceTestCase):
    async def test_repeat_and_pause_do_not_run_another_model_turn(self):
        self.make(texts=("What is the weather?", "Repeat that.", "Hold on."), replies=(talk_reply("Sunny."),))
        await self.connect()
        for count in range(1, 4):
            await self.utter()
            await self.wait_for(Idle, count=count)
        self.assertEqual(self.tts.texts, ["Sunny.", "Sunny."])
        self.assertEqual(len(self.of(ResponseDone)), 2)


    async def test_one_turn_in_order(self) -> None:
        answer = "It is three o'clock in the afternoon. Shall I set a timer for you?"
        self.make(texts=("what time is it",), replies=(talk_reply(answer),))
        session_id = await self.connect()
        self.assertTrue(session_id.startswith("local-"))
        mark = len(self.events)
        await self.utter()
        await self.wait_for(Idle)
        self.assertEqual(
            self.names(mark),
            ["SpeechStarted", "SpeechStopped", "Transcript.user", "Usage", "AudioOut", "Transcript.model",
             "AudioOut", "Transcript.model", "ResponseDone", "Idle"],
        )
        done = self.of(ResponseDone)[0]
        first, second = "It is three o'clock in the afternoon.", "Shall I set a timer for you?"
        self.assertEqual(done.total_samples, samples_of(first) + samples_of(second))
        self.assertEqual(done.total_samples, self.audio_samples(1))
        self.assertEqual([(t.text, t.response, t.final) for t in self.model_lines()], [(first, 1, True), (second, 1, True)])
        self.assertTrue(all(len(e.pcm) <= 4800 for e in self.of(AudioOut)))
        self.assertEqual(self.tts.texts, [first, second])
        messages, tools = self.talk.requests[0]
        self.assertEqual(messages[1:], [{"role": "user", "content": "what time is it"}])
        self.assertEqual([t["function"]["name"] for t in tools], ["look_closely", "run_task"])
        self.assertEqual(tools[0]["type"], "function")
        self.assertEqual(tools[0]["function"]["parameters"], TOOLS[0]["parameters"])
        self.assertEqual(self.stt.languages, ["en-US"])

    async def test_an_empty_transcript_ends_the_turn(self) -> None:
        self.make(texts=("[BLANK_AUDIO]",))
        await self.connect()
        mark = len(self.events)
        await self.utter()
        await self.wait_for(Idle)
        self.assertEqual(self.names(mark), ["SpeechStarted", "SpeechStopped", "Transcript.user", "Idle"])
        self.assertEqual(self.of(Transcript)[0].text, "")
        self.assertEqual(self.talk.requests, [])

    async def test_a_noise_phrase_from_a_quiet_utterance_is_dropped(self) -> None:
        self.make(texts=("Thank you.",))
        await self.connect(floor_dbfs=-60.0)
        await self.utter(dbfs=-44.0)
        await self.wait_for(Idle)
        self.assertEqual(self.of(Transcript)[0].text, "")
        self.assertEqual(self.talk.requests, [])

    async def test_the_same_words_said_loud_are_answered(self) -> None:
        self.make(texts=("Thank you.",), replies=(talk_reply("You are welcome."),))
        await self.connect(floor_dbfs=-60.0)
        await self.utter(dbfs=-20.0)
        await self.wait_for(ResponseDone)
        self.assertEqual(self.of(Transcript)[0].text, "Thank you.")
        self.assertEqual(user_texts(self.talk.requests[0][0]), ["Thank you."])

    async def test_a_short_loud_noise_phrase_is_dropped(self) -> None:
        # A door or a knock: loud, but too short to be words.
        self.make(texts=("you",))
        await self.connect(floor_dbfs=-60.0)
        await self.utter(300, dbfs=-12.0)
        await self.wait_for(Idle)
        self.assertEqual(self.of(Transcript)[0].text, "")
        self.assertEqual(self.talk.requests, [])

    async def test_text_typed_while_words_are_transcribed_comes_after_them(self) -> None:
        self.make(stt=FakeSpeechToText(("spoken first",), delay_s=0.1), replies=(talk_reply("Both are noted now."),))
        await self.connect()
        await self.utter()
        await self.backend.send_text("typed second", "user")
        await self.wait_for(ResponseDone)
        self.assertEqual(len(self.talk.requests), 1)
        self.assertEqual(user_texts(self.talk.requests[0][0]), ["spoken first", "typed second"])

    async def test_speech_to_text_failure_then_the_earlier_utterance_is_answered_once(self) -> None:
        self.make(texts=("what is on my calendar",), replies=(talk_reply("You have nothing planned today at all."),))
        self.talk.gate = asyncio.Event()
        await self.connect()
        await self.utter()
        await self.until(lambda: self.talk.requests)  # thinking about the first utterance
        self.stt.fail_with = "the speech-to-text server answered HTTP 500"
        await self.utter()
        error = await self.wait_for(Error)
        self.assertEqual((error.code, error.fatal, error.message), ("speech_to_text_failed", False, "the speech-to-text server answered HTTP 500"))
        self.talk.gate.set()
        await self.wait_for(ResponseDone)
        await self.wait_for(Idle)
        self.assertEqual(self.talk.cancelled, 1)
        self.assertEqual(len(self.talk.requests), 2)
        self.assertEqual(user_texts(self.talk.requests[1][0]), ["what is on my calendar"])
        self.assertEqual([t.text for t in self.of(Transcript) if t.role == "user"], ["what is on my calendar", ""])
        self.assertEqual({e.response for e in self.of(AudioOut)}, {1})

    async def test_no_idle_while_another_utterance_waits_for_speech_to_text(self) -> None:
        self.make(stt=FakeSpeechToText(("", ""), delay_s=0.05))
        await self.connect()
        mark = len(self.events)
        await self.utter()
        await self.utter()
        await self.wait_for(Transcript, 2)
        await self.wait_for(Idle)
        await self.settle()
        names = self.names(mark)
        self.assertEqual(names[-3:], ["Transcript.user", "Transcript.user", "Idle"])
        self.assertEqual(names.count("Idle"), 1)


class TalkFailureTest(LocalVoiceTestCase):
    async def test_a_talk_error_is_spoken_and_its_results_are_removed(self) -> None:
        self.make(texts=("look at this",), replies=(
            talk_reply(calls=(("look_closely", {"question": "what is it"}),)),
            TalkError("no local server answers at 127.0.0.1:11434: start Ollama or LM Studio"),
            talk_reply("Okay, I am listening again now."),
        ))
        await self.connect()
        await self.utter()
        call = await self.wait_for(ToolCall)
        await self.wait_for(Idle)
        self.assertTrue(await self.backend.send_tool_result(call.call_id, "look_closely", {"answer": "a cat"}, "when_idle"))
        error = await self.wait_for(Error)
        self.assertEqual(error.code, "talk_failed")
        self.assertIn("no local server answers", error.message)
        removed = await self.wait_for(ToolResultRemoved)
        self.assertEqual((removed.call_id, removed.reason), (call.call_id, "the user heard no reply to this result"))
        done = await self.wait_for(ResponseDone)
        self.assertEqual(done.total_samples, samples_of(TALK_FAILED_SPEECH))
        self.assertEqual([t.text for t in self.model_lines()], [TALK_FAILED_SPEECH])
        await self.backend.send_text("are you there", "user")
        await self.wait_for(ResponseDone, 2)
        # The call, its result and the empty assistant message are gone; the user message stays.
        self.assertEqual(self.talk.requests[2][0][1:], [
            {"role": "user", "content": "look at this"},
            {"role": "user", "content": "are you there"},
        ])

    async def test_an_answer_that_used_every_token_is_a_failure_with_its_reason(self) -> None:
        self.make(texts=("hello",), replies=(talk_reply("<think>", finish="max_tokens"), talk_reply("Hello to you, how are you?")))
        self.talk.replies[0] = talk_reply("", finish="max_tokens")
        await self.connect()
        await self.utter()
        error = await self.wait_for(Error)
        self.assertEqual(
            error.message,
            "the talk model fake-talk used all 512 tokens before answering (it may be thinking): choose an instruct model",
        )
        await self.wait_for(ResponseDone)
        await self.backend.send_text("hello again", "user")
        await self.wait_for(ResponseDone, 2)
        self.assertEqual([m["role"] for m in self.talk.requests[1][0][1:]], ["user", "user"])

    async def test_an_empty_answer_is_a_failure(self) -> None:
        self.make(texts=("hello",), replies=(talk_reply("**  **"),))
        await self.connect()
        await self.utter()
        error = await self.wait_for(Error)
        self.assertEqual(error.message, "the talk model fake-talk gave an empty answer")

    async def test_a_full_context_is_retried_once_with_half_the_history(self) -> None:
        replies = [talk_reply(f"Answer number {n} is here for you.") for n in range(4)]
        too_long = TalkError("the prompt is longer than the model fake-talk can read", too_long=True)
        self.make(replies=(*replies, too_long, too_long))
        await self.connect()
        for n in range(4):
            await self.backend.send_text(f"question number {n} " + "x" * 200, "user")
            await self.wait_for(ResponseDone, n + 1)
        with self.assertLogs("jarvis.live.local_voice", logging.WARNING) as logs:
            await self.backend.send_text("the last question", "user")
            error = await self.wait_for(Error)
        self.assertEqual(logs.output, [f"WARNING:jarvis.live.local_voice.backend:{CONTEXT_FULL}"])
        self.assertEqual(error.code, "talk_failed")
        first, second = self.talk.requests[-2][0], self.talk.requests[-1][0]
        self.assertEqual(len(self.talk.requests), 6)
        self.assertLess(len(json.dumps(second)), len(json.dumps(first)) // 2 + 200)
        self.assertEqual(second[1]["role"], "user")
        self.assertEqual(second[-1], {"role": "user", "content": "the last question"})
        await self.wait_for(ResponseDone, 5)
        self.assertEqual(self.model_lines()[-1].text, TALK_FAILED_SPEECH)


class SynthesisFailureTest(LocalVoiceTestCase):
    async def test_failure_on_the_second_sentence_keeps_the_first(self) -> None:
        first, second = "The first sentence is spoken well.", "The second one breaks the voice."
        self.make(texts=("talk to me",), replies=(talk_reply(f"{first} {second}"),), tts=FakeTextToSpeech(fail_on=1))
        await self.connect()
        await self.utter()
        done = await self.wait_for(ResponseDone)
        error = self.of(Error)[0]
        self.assertEqual((error.code, error.message), ("text_to_speech_failed", "say failed: the fake voice broke"))
        self.assertLess(self.events.index(error), self.events.index(done))
        self.assertEqual(done.total_samples, samples_of(first))
        self.assertEqual([t.text for t in self.model_lines()], [first])
        await self.backend.send_text("go on", "user")
        await self.until(lambda: len(self.talk.requests) == 2)
        self.assertEqual(self.talk.requests[1][0][2], {"role": "assistant", "content": first})
        self.assertNotIn(TALK_FAILED_SPEECH, self.tts.texts)

    async def test_failure_on_the_first_sentence_shows_the_text(self) -> None:
        text = "Nothing of this can be spoken aloud."
        self.make(texts=("talk to me",), replies=(talk_reply(text),), tts=FakeTextToSpeech(fail_on=0))
        await self.connect()
        await self.utter()
        await self.wait_for(Error)
        await self.wait_for(Idle)
        self.assertEqual(self.of(AudioOut), [])
        self.assertEqual(self.of(ResponseDone), [])
        self.assertEqual([(t.text, t.response) for t in self.model_lines()], [(text, None)])
        self.assertNotIn(TALK_FAILED_SPEECH, self.tts.texts)
        await self.backend.send_text("go on", "user")
        await self.until(lambda: len(self.talk.requests) == 2)
        self.assertEqual(self.talk.requests[1][0][2], {"role": "assistant", "content": text})


class BargeInTest(LocalVoiceTestCase):
    async def test_speech_stops_the_reply_and_a_cut_keeps_the_heard_words(self) -> None:
        self.make(texts=("tell me a story", ""), replies=(talk_reply(LONG),), pace=1.0)
        await self.connect()
        await self.utter()
        await self.wait_for(AudioOut, 10)
        await self.utter()
        interrupted = await self.wait_for(Interrupted)
        self.assertEqual(interrupted.response, 1)
        self.assertLess(self.events.index(self.of(SpeechStarted)[1]), self.events.index(interrupted))
        await self.backend.interrupt(900, response=1)
        cut = await self.wait_for(Transcript, cut=True)
        heard = heard_words(LONG, 900 * 24, samples_of(LONG), whole=True)
        self.assertTrue(heard)
        self.assertEqual((cut.text, cut.response, cut.final), (heard, 1, True))
        self.assertEqual(self.of(ResponseDone), [])
        self.assertGreaterEqual(self.tts.cancelled + len(self.tts.texts), 1)
        await self.backend.send_text("and then", "user")
        await self.until(lambda: len(self.talk.requests) == 2)
        self.assertEqual(self.talk.requests[1][0][2], {"role": "assistant", "content": heard})

    async def test_a_cut_to_nothing_removes_the_answer(self) -> None:
        self.make(texts=("tell me a story",), replies=(talk_reply(LONG),), pace=1.0)
        await self.connect()
        await self.utter()
        await self.wait_for(AudioOut)
        await self.backend.interrupt(0, response=1)
        await self.wait_for(Interrupted)
        cut = await self.wait_for(Transcript, cut=True)
        self.assertEqual(cut.text, "")
        await self.backend.send_text("hello", "user")
        await self.until(lambda: len(self.talk.requests) == 2)
        self.assertEqual(user_texts(self.talk.requests[1][0]), ["tell me a story", "hello"])
        self.assertEqual([m["role"] for m in self.talk.requests[1][0][1:]], ["user", "user"])

    async def test_a_late_interrupt_of_a_reply_heard_in_full_changes_nothing(self) -> None:
        self.make(texts=("hello",), replies=(talk_reply("Hello there, nice to hear you."),))
        await self.connect()
        await self.utter()
        done = await self.wait_for(ResponseDone)
        await self.backend.interrupt(done.total_samples // 24 + 5, response=1)
        await self.settle()
        self.assertEqual([e for e in self.of(Transcript) if e.cut], [])

    async def test_speech_while_thinking_gets_one_reply_for_both(self) -> None:
        self.make(texts=("what is the weather", "in Paris"), replies=(talk_reply("It is sunny in Paris today."),))
        self.talk.gate = asyncio.Event()
        await self.connect()
        await self.utter()
        await self.until(lambda: self.talk.requests)
        await self.utter()
        await self.wait_for(Transcript, 2, role="user")
        self.talk.gate.set()
        await self.wait_for(ResponseDone)
        await self.settle()
        self.assertEqual(self.talk.cancelled, 1)
        self.assertEqual(len(self.talk.requests), 2)
        self.assertEqual(user_texts(self.talk.requests[1][0]), ["what is the weather", "in Paris"])
        self.assertEqual(len(self.of(ResponseDone)), 1)

    async def test_typed_text_before_the_first_audio_replaces_the_reply(self) -> None:
        self.make(texts=("first question",), replies=(talk_reply("The first answer that nobody hears."), talk_reply("The typed answer here.")),
                  tts=FakeTextToSpeech(delay_s=0.3))
        await self.connect()
        await self.utter()
        await self.until(lambda: self.tts.texts)
        await self.backend.send_text("typed question", "user")
        await self.wait_for(ResponseDone)
        await self.settle()
        self.assertEqual(self.tts.cancelled, 1)
        self.assertEqual(self.of(Interrupted), [])
        self.assertEqual(len(self.talk.requests), 2)
        self.assertEqual(self.talk.requests[1][0][1:], [
            {"role": "user", "content": "first question"},
            {"role": "user", "content": "typed question"},
        ])
        self.assertEqual([t.text for t in self.model_lines()], ["The typed answer here."])
        self.assertEqual(self.of(ResponseDone)[0].response, 1)


class FakeTurnModels:
    """turn.TurnModels that is always ``sure`` this much."""

    def __init__(self, sure: float) -> None:
        self.sure, self.asked = sure, 0

    async def load(self) -> Any:
        return self

    def speech_gate(self) -> Callable[[bytes], bool]:
        return lambda frame: True

    async def finished(self, pcm: bytes) -> float:
        self.asked += 1
        return self.sure


class FinishedTurnTest(LocalVoiceTestCase):
    async def test_a_finished_sentence_ends_the_turn_early_and_an_unfinished_one_waits(self) -> None:
        for sure, silence_ms, ended in ((0.95, 340, True), (0.2, 1300, False), (0.2, 1440, True)):
            with self.subTest(sure=sure, silence_ms=silence_ms):
                self.events = []
                self.make(texts=("open my calendar",))
                models = FakeTurnModels(sure)
                self.backend._load_turn = models.load
                await self.connect()
                await self.backend.send_audio(speech(600) + noise(silence_ms, self.floor_dbfs, seed=1))
                await self.until(lambda: models.asked)
                await asyncio.sleep(0.02)
                self.assertEqual(bool(self.of(SpeechStopped)), ended)
                await self.backend.close()


class WritingTest(LocalVoiceTestCase):
    async def test_a_sentence_is_spoken_while_the_model_still_writes(self) -> None:
        answer = "You have two meetings today. The first is at ten."
        self.make(texts=("what is on today",), replies=(talk_reply(answer),))
        self.talk.written, self.talk.finish = ["You have two mee", "tings today. The", " first is at ten."], asyncio.Event()
        await self.connect()
        await self.utter()
        await self.wait_for(Transcript, role="model")
        self.assertEqual([t.text for t in self.model_lines()], ["You have two meetings today."])
        self.assertEqual(self.of(Usage), [])  # the model is not done
        self.talk.finish.set()
        await self.wait_for(ResponseDone)
        self.assertEqual([t.text for t in self.model_lines()], ["You have two meetings today.", "The first is at ten."])
        await self.backend.send_text("go on", "user")
        await self.until(lambda: len(self.talk.requests) == 2)
        self.assertEqual(self.talk.requests[1][0][2], {"role": "assistant", "content": answer})

    async def test_talking_over_a_reply_that_is_still_written_keeps_what_was_heard(self) -> None:
        self.make(texts=("tell me", "stop there"), replies=(talk_reply("Fine, I stopped there now."),))
        self.talk.written, self.talk.finish = ["This is the first sentence. And the se"], asyncio.Event()
        await self.connect()
        await self.utter()
        await self.wait_for(Transcript, role="model")
        await self.utter()
        await self.wait_for(Interrupted)
        await self.backend.interrupt(60000, response=1)
        await self.until(lambda: len(self.talk.requests) == 2)
        self.assertEqual(self.talk.cancelled, 1)
        self.assertEqual(self.talk.requests[1][0][2:], [
            {"role": "assistant", "content": "This is the first sentence."}, {"role": "user", "content": "stop there"},
        ])

    async def test_a_model_that_breaks_off_keeps_what_it_said(self) -> None:
        self.make(texts=("tell me",), replies=(TalkError("the talk model broke off its answer"),))
        self.talk.written = ["This is the first sentence. And the se"]
        await self.connect()
        await self.utter()
        await self.wait_for(ResponseDone)
        self.assertEqual([e.code for e in self.of(Error)], ["talk_failed"])
        self.assertEqual([t.text for t in self.model_lines()], ["This is the first sentence."])


class StreamingTest(LocalVoiceTestCase):
    async def test_a_streaming_voice_plays_a_sentence_before_it_is_made(self) -> None:
        self.make(texts=("hello",), replies=(talk_reply("Hello there."),), tts=StreamingTextToSpeech(delay_s=0.3))
        await self.connect()
        await self.utter()
        await self.wait_for(AudioOut)
        self.assertEqual(self.tts.made, [])  # the first sound came while the sentence was still being made
        done = await self.wait_for(ResponseDone)
        self.assertEqual(self.tts.made, ["Hello there."])
        self.assertEqual(done.total_samples, samples_of("Hello there."))
        self.assertEqual(sum(len(e.pcm) for e in self.of(AudioOut)) // 2, samples_of("Hello there."))

    async def test_speech_over_a_streaming_reply_stops_its_stream_and_cuts_by_the_whole_sentence(self) -> None:
        self.make(texts=("tell me a story", ""), replies=(talk_reply(LONG),), tts=StreamingTextToSpeech(), pace=1.0)
        await self.connect()
        await self.utter()
        await self.wait_for(AudioOut, 10)
        await self.utter()
        await self.wait_for(Interrupted)
        await self.backend.interrupt(900, response=1)
        cut = await self.wait_for(Transcript, cut=True)
        self.assertEqual(cut.text, heard_words(LONG, 900 * 24, samples_of(LONG), whole=True))
        self.assertEqual(self.of(ResponseDone), [])


class ToolTest(LocalVoiceTestCase):
    async def test_calls_come_before_the_audio_with_ids_unique_across_turns(self) -> None:
        self.make(texts=("look and start", "again"), replies=(
            talk_reply("On it, give me a second.", calls=(("look_closely", {"question": "what is it"}), ("run_task", {"task": "sort"}))),
            talk_reply("Done with all of that now."),
            talk_reply("Looking again for you now.", calls=(("look_closely", {"question": "and now"}),)),
        ))
        session_id = await self.connect()
        await self.utter()
        first_audio = await self.wait_for(AudioOut)
        calls = self.of(ToolCall)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(self.events.index(c) < self.events.index(first_audio) for c in calls))
        self.assertEqual([c.call_id for c in calls], [f"{session_id}-1", f"{session_id}-2"])
        self.assertEqual(calls[0].args, {"question": "what is it"})
        await self.wait_for(ResponseDone)
        self.assertTrue(await self.backend.send_tool_result(calls[0].call_id, "look_closely", {"answer": "a cat"}, "when_idle"))
        await self.settle()
        self.assertEqual(len(self.talk.requests), 1, "a result waits for the other open call")
        self.assertTrue(await self.backend.send_tool_result(calls[1].call_id, "run_task", {"status": "started"}, "when_idle"))
        await self.wait_for(ResponseDone, 2)
        self.assertFalse(await self.backend.send_tool_result(calls[1].call_id, "run_task", {"status": "again"}, "when_idle"))
        messages = self.talk.requests[1][0]
        self.assertEqual(messages[2]["tool_calls"][0]["function"], {"name": "look_closely", "arguments": json.dumps({"question": "what is it"})})
        self.assertEqual(messages[3], {"role": "tool", "tool_call_id": calls[0].call_id, "content": json.dumps({"answer": "a cat"})})
        self.assertEqual(messages[4]["tool_call_id"], calls[1].call_id)
        await self.utter()
        third = await self.wait_for(ToolCall, 3)
        self.assertEqual(third.call_id, f"{session_id}-3")

    async def test_repeated_missing_argument_does_not_loop(self) -> None:
        invalid = talk_reply(calls=(("look_closely", {}),))
        self.make(texts=("read the label",), replies=(invalid, invalid))
        await self.connect()
        await self.utter()
        call = await self.wait_for(ToolCall)
        error = {"error": "Missing required fields for look_closely: question. Nothing ran."}
        await self.backend.send_tool_result(call.call_id, call.name, error, "when_idle")
        await self.wait_for(ResponseDone)
        self.assertEqual(sum(isinstance(e, ToolCall) for e in self.events), 1)

    async def test_direct_speech_read_uses_normal_tool_result_flow(self) -> None:
        self.make(texts=("read the label",), replies=(talk_reply("The label says Friday."),))
        await self.connect()
        self.backend._direct_read = lambda text: ("look_closely", {"question": text})
        await self.utter()
        call = await self.wait_for(ToolCall)
        self.assertEqual(call.args, {"question": "read the label"})
        self.assertFalse(self.talk.requests)
        await self.backend.send_tool_result(call.call_id, call.name, {"answer": "Friday"}, "when_idle")
        await self.wait_for(Transcript, text="The label says Friday.", final=True)
        self.assertEqual(len(self.talk.requests), 1)

    async def test_unavailable_direct_tool_falls_back_to_the_model(self) -> None:
        self.make(texts=("read the label",), replies=(talk_reply("Which label?"),))
        await self.connect()
        self.backend._direct_read = lambda text: ("disabled", {})
        await self.utter()
        await self.wait_for(Transcript, text="Which label?", final=True)
        self.assertFalse(any(isinstance(e, ToolCall) for e in self.events))

    async def test_lookup_announcement_follows_the_actual_routed_action(self) -> None:
        self.make(texts=("defer this for later",), replies=(talk_reply(calls=(("resume_lookup", {}),)),))
        await self.connect()
        await self.utter()
        call = await self.wait_for(ToolCall)
        await self.wait_for(Idle)
        saved = {"routed_tool": "defer_lookup", "saved": "m-1"}
        await self.backend.send_tool_result(call.call_id, "resume_lookup", saved, "when_idle")
        await self.wait_for(Transcript, text="Saved for later.", final=True)
        self.assertEqual(len(self.talk.requests), 1)

    async def test_background_lookup_start_needs_no_second_model_request(self) -> None:
        self.make(texts=("check in the background",), replies=(talk_reply(calls=(("resume_lookup", {}),)),))
        await self.connect()
        await self.utter()
        call = await self.wait_for(ToolCall)
        await self.wait_for(Idle)
        launch = {"status": "started", "job": "lookup-1", "jobs": ["lookup-1"]}
        await self.backend.send_tool_result(call.call_id, "resume_lookup", launch, "when_idle")
        await self.wait_for(Transcript, text="Started.", final=True)
        self.assertEqual(len(self.talk.requests), 1)

    async def test_a_silent_result_starts_no_reply(self) -> None:
        self.make(texts=("remember this",), replies=(talk_reply(calls=(("run_task", {"task": "x"}),)),))
        await self.connect()
        await self.utter()
        call = await self.wait_for(ToolCall)
        await self.wait_for(Idle)
        self.assertTrue(await self.backend.send_tool_result(call.call_id, "run_task", {"ok": True}, "silent"))
        await self.settle()
        self.assertEqual(len(self.talk.requests), 1)

    async def test_scenario_a_speech_during_a_call_is_answered_with_a_still_running_result(self) -> None:
        self.make(texts=("sort my files", "how long will it take"), replies=(
            talk_reply("On it.", calls=(("run_task", {"task": "sort the files"}),)),
            talk_reply("A minute or two, I would say."),
        ))
        await self.connect()
        await self.utter()
        call = await self.wait_for(ToolCall)
        await self.wait_for(ResponseDone)
        await self.utter()
        await self.wait_for(ResponseDone, 2)
        request = self.talk.requests[1][0]
        self.assertEqual(request[2:], [
            {"role": "assistant", "content": "On it.", "tool_calls": [
                {"id": call.call_id, "type": "function", "function": {"name": "run_task", "arguments": json.dumps({"task": "sort the files"})}}]},
            {"role": "tool", "tool_call_id": call.call_id, "content": STILL_RUNNING},
            {"role": "user", "content": "how long will it take"},
        ])
        self.assertTrue(await self.backend.send_tool_result(call.call_id, "run_task", {"status": "done"}, "silent"))
        await self.settle()
        self.assertEqual(len(self.talk.requests), 2)
        await self.backend.send_text("thanks", "user")
        await self.until(lambda: len(self.talk.requests) == 3)
        request = self.talk.requests[2][0]
        # The real result sits right after its call, before the later user message; no stand-in is stored.
        self.assertEqual([m["role"] for m in request[1:]], ["user", "assistant", "tool", "user", "assistant", "user"])
        self.assertEqual(request[3]["content"], json.dumps({"status": "done"}))

    async def test_scenario_b_two_looks_get_one_reply(self) -> None:
        self.make(texts=("compare the two",), replies=(
            talk_reply(calls=(("look_closely", {"question": "left"}), ("look_closely", {"question": "right"}))),
            talk_reply("The left one is larger than the right."),
        ))
        await self.connect()
        await self.utter()
        first = await self.wait_for(ToolCall)
        second = await self.wait_for(ToolCall, 2)
        self.assertTrue(await self.backend.send_tool_result(first.call_id, "look_closely", {"answer": "big"}, "when_idle"))
        self.assertTrue(await self.backend.send_tool_result(second.call_id, "look_closely", {"error": "busy"}, "silent"))
        await self.wait_for(ResponseDone)
        await self.settle()
        self.assertEqual(len(self.talk.requests), 2)
        self.assertEqual([m["role"] for m in self.talk.requests[1][0][1:]], ["user", "assistant", "tool", "tool"])

    async def test_an_interrupt_result_stops_the_running_reply(self) -> None:
        self.make(texts=("start the job",), replies=(
            talk_reply(calls=(("run_task", {"task": "x"}),)),
            talk_reply("The job needs your answer now."),
        ))
        self.talk.gate = asyncio.Event()
        self.talk.gate.set()
        await self.connect()
        await self.utter()
        call = await self.wait_for(ToolCall)
        await self.wait_for(Idle)
        self.talk.gate.clear()
        await self.backend.send_text("say something", "user")
        await self.until(lambda: len(self.talk.requests) == 2)
        self.assertTrue(await self.backend.send_tool_result(call.call_id, "run_task", {"question": "which one"}, "interrupt"))
        await self.until(lambda: len(self.talk.requests) == 3)
        self.assertEqual(self.talk.cancelled, 1)
        self.talk.gate.set()
        await self.wait_for(ResponseDone)
        self.assertEqual([t.text for t in self.model_lines()], ["The job needs your answer now."])

    async def test_a_result_after_a_later_answer_is_asked_for_with_a_note(self) -> None:
        self.make(replies=(
            talk_reply("Let me look.", calls=(("look_closely", {"question": "q"}),)),
            talk_reply("It is noon."),
            talk_reply("The window shows 4719."),
        ))
        await self.connect()
        await self.backend.send_text("what is on my screen", "user")
        call = await self.wait_for(ToolCall)
        await self.wait_for(ResponseDone)
        await self.backend.send_text("and what time is it", "user")
        await self.wait_for(ResponseDone, 2)
        await self.backend.send_tool_result(call.call_id, "look_closely", {"answer": "4719"}, "when_idle")
        await self.wait_for(ResponseDone, 3)
        request = self.talk.requests[2][0]
        self.assertEqual(request[-2], {"role": "assistant", "content": "It is noon."})
        self.assertEqual(request[-1], {"role": "user", "content": "(The result of look_closely came in above. Tell the user what it says.)"})
        await self.backend.send_text("thanks", "user")
        await self.wait_for(ResponseDone, 4)
        # The note is never stored.
        self.assertNotIn("came in above", json.dumps(self.talk.requests[3][0]))

    async def test_a_trim_keeps_the_call_whose_result_the_reply_answers(self) -> None:
        replies = [talk_reply("Let me look.", calls=(("look_closely", {"question": "q"}),))]
        replies += [talk_reply(f"Answer number {n} to your question.") for n in range(25)]
        replies += [talk_reply("The window shows 4719."), talk_reply("You are welcome.")]
        self.make(replies=tuple(replies))
        await self.connect()
        await self.backend.send_text("what is on my screen", "user")
        call = await self.wait_for(ToolCall)
        await self.wait_for(ResponseDone)
        for n in range(25):
            await self.backend.send_text(f"question {n}", "user")
            await self.wait_for(ResponseDone, n + 2)
        await self.backend.send_tool_result(call.call_id, "look_closely", {"answer": "4719"}, "when_idle")
        await self.wait_for(ResponseDone, 27)
        request = self.talk.requests[-1][0]
        self.assertIn({"role": "tool", "tool_call_id": call.call_id, "content": json.dumps({"answer": "4719"})}, request)
        self.assertEqual(self.of(ToolResultRemoved), [])
        # Once answered, the exchange may go at the next trim.
        await self.backend.send_text("thanks", "user")
        await self.wait_for(ResponseDone, 28)
        self.assertLessEqual(len(self.talk.requests[-1][0]) - 1, 40)

    async def test_the_retry_after_a_full_context_keeps_a_result_held_for_the_next_reply(self) -> None:
        replies = [talk_reply("Let me look.", calls=(("look_closely", {"question": "q"}),))]
        replies += [talk_reply(f"Answer number {n} is here for you.") for n in range(4)]
        too_long = TalkError("the prompt is longer than the model fake-talk can read", too_long=True)
        replies += [too_long, talk_reply("That is the last answer."), talk_reply("The window shows 4719.")]
        self.make(replies=tuple(replies))
        await self.connect()
        await self.backend.send_text("what is on my screen", "user")
        call = await self.wait_for(ToolCall)
        await self.wait_for(ResponseDone)
        for n in range(4):
            await self.backend.send_text(f"question number {n} " + "x" * 200, "user")
            await self.wait_for(ResponseDone, n + 2)
        self.talk.gate = asyncio.Event()
        with self.assertLogs("jarvis.live.local_voice", logging.WARNING):
            await self.backend.send_text("the last question", "user")
            await self.until(lambda: len(self.talk.requests) == 6)
            # The result comes in while the talk model reads the first, too long, request: it waits for the next reply.
            self.assertTrue(await self.backend.send_tool_result(call.call_id, "look_closely", {"answer": "4719"}, "when_idle"))
            self.talk.gate.set()
            await self.wait_for(ResponseDone, 7)
        result = {"role": "tool", "tool_call_id": call.call_id, "content": json.dumps({"answer": "4719"})}
        self.assertIn(result, self.talk.requests[6][0])
        self.assertEqual(self.of(ToolResultRemoved), [])
        request = self.talk.requests[7][0]
        self.assertIn(result, request)
        self.assertEqual(request[-1], {"role": "user", "content": "(The result of look_closely came in above. Tell the user what it says.)"})

    async def test_withdrawn_results_reopen_their_calls(self) -> None:
        self.make(texts=("two looks",), replies=(
            talk_reply(calls=(("look_closely", {"question": "a"}), ("look_closely", {"question": "b"}))),
        ))
        await self.connect()
        await self.utter()
        first = await self.wait_for(ToolCall)
        await self.wait_for(ToolCall, 2)
        await self.wait_for(Idle)
        self.assertTrue(await self.backend.send_tool_result(first.call_id, "look_closely", {"answer": "x"}, "when_idle"))
        self.assertEqual(self.backend.withdraw_tool_results(), (first.call_id,))
        self.assertEqual(self.backend.withdraw_tool_results(), ())
        self.assertTrue(await self.backend.send_tool_result(first.call_id, "look_closely", {"error": "halted"}, "silent"))


class DiscardTest(LocalVoiceTestCase):
    async def test_discard_while_thinking(self) -> None:
        self.make(texts=("Jarvis, stop",), replies=(talk_reply("Stopping.", calls=(("run_task", {"task": "x"}),)), talk_reply("Hello again to you.")))
        self.talk.gate = asyncio.Event()
        await self.connect()
        mark = len(self.events)
        await self.utter()
        await self.until(lambda: self.talk.requests)
        await self.backend.interrupt(0, response=None)
        self.talk.gate.set()
        await self.settle()
        self.assertEqual(self.of(ToolCall), [])
        self.assertEqual(self.names(mark), ["SpeechStarted", "SpeechStopped", "Transcript.user", "Idle"])
        await self.backend.send_text("hello", "user")
        await self.wait_for(ResponseDone)
        # The stop phrase is never answered later.
        self.assertEqual(user_texts(self.talk.requests[1][0]), ["hello"])

    async def test_discard_while_speaking_with_audio_leaves_the_cut_to_the_session(self) -> None:
        self.make(texts=("tell me",), replies=(talk_reply(LONG),), pace=1.0)
        await self.connect()
        await self.utter()
        await self.wait_for(AudioOut)
        await self.backend.interrupt(0, response=None)
        self.assertEqual((await self.wait_for(Interrupted)).response, 1)
        await self.wait_for(Idle)
        await self.backend.interrupt(1, response=1)
        cut = await self.wait_for(Transcript, cut=True)
        self.assertEqual(cut.text, "")

    async def test_discard_before_the_first_audio_removes_the_answer_and_its_answered_results(self) -> None:
        self.make(texts=("look",), replies=(
            talk_reply(calls=(("look_closely", {"question": "q"}),)),
            talk_reply("It is a cat on a mat.", calls=(("run_task", {"task": "y"}),)),
        ), tts=FakeTextToSpeech(delay_s=0.3))
        await self.connect()
        await self.utter()
        call = await self.wait_for(ToolCall)
        await self.wait_for(Idle)
        await self.backend.send_tool_result(call.call_id, "look_closely", {"answer": "cat"}, "when_idle")
        second = await self.wait_for(ToolCall, 2)
        await self.backend.interrupt(0, response=None)
        removed = await self.wait_for(ToolResultRemoved)
        self.assertEqual(removed.call_id, call.call_id)
        self.assertEqual(self.of(AudioOut), [])
        # The second call stays open: the halt closes it.
        self.assertTrue(await self.backend.send_tool_result(second.call_id, "run_task", {"error": "halted"}, "silent"))
        await self.backend.send_text("hi", "user")
        await self.until(lambda: len(self.talk.requests) == 3)
        roles = [(m["role"], m.get("content")) for m in self.talk.requests[2][0][1:]]
        # The question stays: the call it led to is still in the conversation.
        self.assertEqual(roles, [("user", "look"), ("assistant", None), ("tool", json.dumps({"error": "halted"})), ("user", "hi")])

    async def test_discard_removes_held_results_drops_the_turn_and_the_queue(self) -> None:
        self.make(texts=("two looks", "never answered"), replies=(
            talk_reply(calls=(("look_closely", {"question": "a"}), ("look_closely", {"question": "b"}))),
        ), stt=None)
        await self.connect()
        await self.utter()
        first = await self.wait_for(ToolCall)
        await self.wait_for(ToolCall, 2)
        await self.wait_for(Idle)
        await self.backend.send_tool_result(first.call_id, "look_closely", {"answer": "x"}, "when_idle")
        await self.backend.send_text("a notice", "notify")
        await self.backend.send_audio(speech(400))
        await self.wait_for(SpeechStarted, 2)
        await self.backend.interrupt(0, response=None)
        removed = await self.wait_for(ToolResultRemoved)
        self.assertEqual(removed.call_id, first.call_id)
        self.assertEqual(len(self.of(SpeechStopped)), 2)
        await self.backend.send_audio(noise(1000, -70.0, seed=9))
        await self.settle()
        self.assertEqual(len(self.of(SpeechStopped)), 2)
        self.assertEqual(self.stt.calls[1:], [])
        self.assertEqual(len(self.talk.requests), 1)

    async def test_discard_keeps_a_question_its_tool_only_reply_answered(self) -> None:
        self.make(texts=("what is on my screen", "Jarvis, stop"), replies=(
            talk_reply(calls=(("look_closely", {"question": "what is on the screen"}),)),
            talk_reply("Stopping now as you asked."),
            talk_reply("Hello to you as well."),
        ))
        self.talk.gate = asyncio.Event()
        self.talk.gate.set()
        await self.connect()
        await self.utter()
        call = await self.wait_for(ToolCall)
        await self.wait_for(Idle)
        self.talk.gate.clear()
        await self.utter()
        await self.until(lambda: len(self.talk.requests) == 2)
        await self.backend.interrupt(0, response=None)
        self.talk.gate.set()
        await self.backend.send_tool_result(call.call_id, "look_closely", {"error": "cancelled"}, "silent")
        await self.backend.send_text("hello", "user")
        await self.wait_for(ResponseDone)
        self.assertEqual(
            [(m["role"], m.get("content")) for m in self.talk.requests[-1][0][1:]],
            [("user", "what is on my screen"), ("assistant", None), ("tool", json.dumps({"error": "cancelled"})), ("user", "hello")],
        )

    async def test_text_typed_while_transcribing_is_kept_and_not_answered_after_a_discard(self) -> None:
        self.make(stt=FakeSpeechToText(("Jarvis, stop",), delay_s=0.1), replies=(talk_reply("Hello there to you."),))
        await self.connect()
        await self.utter()
        await self.backend.send_text("typed meanwhile", "user")
        await self.backend.interrupt(0, response=None)
        await self.wait_for(Transcript)
        await self.settle()
        self.assertEqual(self.talk.requests, [])
        await self.backend.send_text("hello", "user")
        await self.wait_for(ResponseDone)
        self.assertEqual(user_texts(self.talk.requests[0][0]), ["typed meanwhile", "hello"])

    async def test_discard_while_transcribing_shows_the_words_and_answers_nothing(self) -> None:
        self.make(stt=FakeSpeechToText(("Jarvis, stop",), delay_s=0.05))
        await self.connect()
        await self.utter()
        await self.backend.interrupt(0, response=None)
        transcript = await self.wait_for(Transcript)
        self.assertEqual(transcript.text, "Jarvis, stop")
        await self.settle()
        self.assertEqual(self.talk.requests, [])


class TextKindsTest(LocalVoiceTestCase):
    async def test_reminder_is_spoken_once_without_tools(self):
        from jarvis.live.base import REMINDER_PREFIX
        self.make()
        await self.connect()
        await self.backend.send_text(REMINDER_PREFIX + 'Check the oven."', "notify")
        await self.wait_for(ResponseDone)
        self.assertFalse(self.talk.requests)
        self.assertFalse(self.of(ToolCall))
        self.assertEqual([t.text for t in self.of(Transcript)], ["Check the oven."])


    async def test_notify_waits_until_every_call_has_its_result(self) -> None:
        self.make(texts=("start it",), replies=(talk_reply(calls=(("run_task", {"task": "x"}),)), talk_reply("The job has finished now.")))
        await self.connect()
        await self.utter()
        call = await self.wait_for(ToolCall)
        await self.wait_for(Idle)
        await self.backend.send_text("The job finished.", "notify")
        await self.settle()
        self.assertEqual(len(self.talk.requests), 1)
        await self.backend.send_tool_result(call.call_id, "run_task", {"status": "done"}, "silent")
        await self.wait_for(ResponseDone)
        self.assertEqual(self.talk.requests[1][0][-1], {"role": "user", "content": "The job finished."})

    async def test_context_is_recorded_and_never_answered(self) -> None:
        self.make(replies=(talk_reply("Hello, nice to meet you."),))
        await self.connect()
        await self.backend.send_text("The user said hello before.", "context")
        await self.settle()
        self.assertEqual(self.talk.requests, [])
        await self.backend.send_text("hi", "user")
        await self.wait_for(ResponseDone)
        self.assertEqual(user_texts(self.talk.requests[0][0]), ["The user said hello before.", "hi"])

    async def test_images_are_not_taken(self) -> None:
        self.make()
        await self.connect()
        self.assertFalse(await self.backend.send_image(b"\xff\xd8"))
        await self.backend.clear_images()


class LifecycleTest(LocalVoiceTestCase):
    async def test_audio_before_connect_and_after_close_is_refused(self) -> None:
        backend = self.make()
        self.assertEqual((backend.caps.audio_in_rate, backend.caps.audio_out_rate, backend.caps.video), (16000, 24000, "none"))
        self.assertFalse(backend.caps.tested)
        with self.assertRaises(BackendClosedError):
            await backend.send_audio(b"\x00\x00")
        await self.connect()
        await backend.close()
        await self.wait_for(Closed)
        with self.assertRaises(BackendClosedError):
            await backend.send_audio(b"\x00\x00")
        self.assertFalse(self.stt.closed or self.tts.closed)

    async def test_connect_failures_become_local_voice_errors(self) -> None:
        cases = (
            (FakeSpeechToText(load_error="the speech helper stopped (exit 1)"), None, "the speech helper stopped (exit 1)"),
            (FakeSpeechToText(), "no local server answers at 127.0.0.1:11434: start Ollama or LM Studio",
             "no local server answers at 127.0.0.1:11434: start Ollama or LM Studio"),
            (FakeSpeechToText(load_delay_s=1.0, load_timeout_s=0.05), None, "the speech engine fake did not load within 0.05 s"),
        )
        for stt, check_error, message in cases:
            with self.subTest(message=message):
                backend = self.make(stt=stt)
                self.talk.check_error = check_error
                with self.assertRaises(LocalVoiceError) as caught:
                    await backend.connect(SessionConfig(model="fake", instructions="x", voice="default", language="en-US"))
                self.assertEqual(str(caught.exception), message)
                with self.assertRaises(RuntimeError):
                    await backend.connect(SessionConfig(model="fake", instructions="x", voice="default", language="en-US"))
                await backend.close()

    async def test_a_voice_or_language_other_than_the_engines_is_refused(self) -> None:
        for voice, language, words in (("Samantha", "en-US", "voice set in Settings (Daniel)"), ("Daniel", "fr-FR", "language set in Settings (en-US)")):
            backend = LocalVoiceBackend(stt=FakeSpeechToText(()), tts=FakeTextToSpeech(), talk=FakeTalk(()), voice="Daniel", language="en-US")
            with self.assertRaises(LocalVoiceError) as caught:
                await backend.connect(SessionConfig(model="fake", instructions="x", voice=voice, language=language, vocabulary=[], tools=[]))
            self.assertIn(words, str(caught.exception))
        backend = LocalVoiceBackend(stt=FakeSpeechToText(()), tts=FakeTextToSpeech(), talk=FakeTalk(()), voice="Daniel", language="en-US")
        await backend.connect(SessionConfig(model="fake", instructions="x", voice="Daniel", language="en-US", vocabulary=[], tools=[]))
        await backend.close()

    async def test_a_muted_mic_ends_the_utterance_after_one_second(self) -> None:
        clock = FakeClock()
        self.make(clock=clock)
        await self.connect()
        await self.backend.send_audio(speech(400))
        await self.wait_for(SpeechStarted)
        for _ in range(9):
            clock.advance(0.1)
            await self.settle()
        self.assertEqual(self.of(SpeechStopped), [])
        clock.advance(0.15)
        await self.wait_for(SpeechStopped)
        await self.wait_for(Transcript)
        self.assertEqual(len(self.stt.calls), 1)

    async def test_an_unexpected_engine_failure_ends_the_backend(self) -> None:
        class BrokenSpeech(FakeSpeechToText):
            async def transcribe(self, pcm: bytes, *, language: str, vocabulary: Any) -> str:
                raise OSError("pipe closed")

        self.make(stt=BrokenSpeech())
        await self.connect()
        with self.assertLogs("jarvis.live.local_voice", logging.ERROR):
            await self.utter()
            error = await self.wait_for(Error)
        self.assertEqual((error.code, error.fatal, error.message), ("local_voice_failed", True, "the local voice stopped: OSError"))
        await self.wait_for(Closed)
        with self.assertRaises(BackendClosedError):
            await self.backend.send_audio(b"\x00\x00")

    async def test_usage_carries_the_cost_only_when_known(self) -> None:
        self.make(replies=(talk_reply("Priced answer is here.", cost_usd=0.0123), talk_reply("Unpriced answer is here.", cost_usd=None)))
        await self.connect()
        await self.backend.send_text("one", "user")
        await self.wait_for(ResponseDone)
        await self.backend.send_text("two", "user")
        await self.wait_for(ResponseDone, 2)
        first, second = self.of(Usage)
        self.assertEqual((first.tokens_by_modality, first.context_tokens), ({"text_in": 10, "text_out": 5, "cost_micro_usd": 12300}, 10))
        self.assertEqual(second.tokens_by_modality, {"text_in": 10, "text_out": 5})

    async def test_history_trim_keeps_tool_exchanges_whole_and_open_calls(self) -> None:
        replies = [talk_reply("First answer.", calls=(("run_task", {"task": "long job"}),))]
        replies += [talk_reply(f"Answer number {n} for you.") for n in range(30)]
        self.make(replies=tuple(replies))
        await self.connect()
        await self.backend.send_text("start the long job", "user")
        open_call = await self.wait_for(ToolCall)
        await self.wait_for(ResponseDone)
        for n in range(12):
            await self.backend.send_text(f"question {n} " + "y" * 900, "user")
            await self.wait_for(ResponseDone, n + 2)
        request = self.talk.requests[-1][0]
        # The open call is never cut away, so nothing is trimmed in front of it.
        self.assertEqual(request[1], {"role": "user", "content": "start the long job"})
        self.assertEqual(request[3], {"role": "tool", "tool_call_id": open_call.call_id, "content": STILL_RUNNING})
        await self.backend.send_tool_result(open_call.call_id, "run_task", {"status": "done"}, "silent")
        await self.backend.send_text("last one", "user")
        await self.wait_for(ResponseDone, 14)
        request = self.talk.requests[-1][0]
        chars = sum(len(m.get("content") or "") for m in request[1:])
        self.assertLessEqual(chars, 8000)
        self.assertEqual(request[1]["role"], "user")
        self.assertNotIn(open_call.call_id, json.dumps(request))

    async def test_logs_hold_timings_and_never_words(self) -> None:
        self.make(texts=("my secret plan",), replies=(talk_reply("Your hidden answer is ready."),))
        await self.connect()
        with self.assertLogs("jarvis.live.local_voice", logging.DEBUG) as logs:
            await self.utter()
            await self.wait_for(ResponseDone)
        output = "\n".join(logs.output)
        self.assertIn("local voice turn 1: speech ", output)
        self.assertIn("(fake-talk, prompt 10 tokens, 5 out), cold, first audio ", output)
        for words in ("secret", "plan", "hidden", "answer is ready"):
            self.assertNotIn(words, output)


if __name__ == "__main__":
    unittest.main()
