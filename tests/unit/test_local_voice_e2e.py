"""The local voice behind a real Session: mic frames in, spoken answers and transcripts out to a client."""

import asyncio
import json
from typing import Any

from jarvis.lifecycle import aec
from jarvis.live.local_voice.backend import LocalVoiceBackend
from jarvis.live.local_voice.vad import VadSettings
from jarvis.live.openai_codec import heard_words
from jarvis.session import Session
from jarvis.wire import FLAG_FIRST, FLAG_LAST, Kind, encode_frame

from tests.unit.local_voice_fakes import FakeSpeechToText, FakeTalk, FakeTextToSpeech, noise, samples_of, speech, talk_reply
from tests.unit.test_session import PIECE_PAYLOAD, MemoryLink, SessionTestCase, is_type, until
from tests.unit.test_tools import FakeVision

LONG = "This is a long story about a lighthouse keeper who counted every wave that reached the shore."


def quiet(ms: int, seed: int = 0) -> bytes:
    return noise(ms, -70.0, seed=seed)


def png(size: int) -> bytes:
    return (b"\x89PNG\r\n\x1a\n" + b"\x00" * size)[:size]


class LocalVoiceSessionTest(SessionTestCase):
    def make_local(self, *, texts: tuple[str, ...], replies: tuple[Any, ...], pace: float = 50.0, talk_delay_s: float = 0.0) -> Session:
        self.stt = FakeSpeechToText(texts)
        self.tts = FakeTextToSpeech()
        self.talk = FakeTalk(replies, delay_s=talk_delay_s)
        self.local_backends: list[LocalVoiceBackend] = []

        def factory() -> LocalVoiceBackend:
            backend = LocalVoiceBackend(stt=self.stt, tts=self.tts, talk=self.talk, vad=VadSettings(), pace=pace)
            self.local_backends.append(backend)
            return backend

        self.vision = FakeVision()
        # A headset: the echo guard is off, so the user can talk over Jarvis at any level.
        self.session = Session(
            backend_factory=factory, provider="local", model="fake", voice="default", language="en-US",
            instructions="test", client_grace_s=60.0, vision=self.vision, echo_guard="off",
        )
        self.links: list[MemoryLink] = []
        self.mic_seq = 0
        self.screen_seq = 0
        self.frame_id = 0
        self.seed = 0
        return self.session

    async def start(self) -> MemoryLink:
        link = await self.attach(mic_rates=[16000])
        await self.text(link, {"type": "live.start"})
        await link.wait_state("listening")
        await self.mic(link, quiet(1000))  # the room's noise sets the floor
        return link

    async def say(self, link: MemoryLink, ms: int = 600) -> None:
        self.seed += 1
        await self.mic(link, speech(ms) + quiet(800, seed=self.seed))

    async def played(self, link: MemoryLink, response: int) -> None:
        end = await link.wait_for(lambda m: is_type("audio.end")(m) and m["response"] == response)
        played_ms = end["total_samples"] * 1000 // 24000
        await self.text(link, {"type": "playback", "response": response, "played_ms": played_ms, "state": "done", "underruns": 0})

    def transcripts(self, link: MemoryLink, role: str) -> list[dict[str, Any]]:
        return [m for m in link.messages("transcript") if m["role"] == role]

    async def test_a_spoken_question_gets_a_spoken_answer(self) -> None:
        answer = "It is three o'clock in the afternoon."
        self.make_local(texts=("what time is it",), replies=(talk_reply(answer),))
        link = await self.start()
        welcome = link.messages("welcome")[0]
        self.assertEqual((welcome["provider"], welcome["model"], welcome["voice"]), ("local", "fake", "default"))
        self.assertEqual(welcome["audio"], {"in_rate": 16000, "out_rate": 24000, "echo_cancel": aec.available()})
        self.assertEqual(welcome["caps"], {"video": "none", "max_fps": 0.0})
        await self.say(link)
        end = await link.wait_for(is_type("audio.end"))
        self.assertEqual(end["total_samples"], samples_of(answer))
        self.assertEqual(sum(len(f.payload) for f in link.frames()) // 2, samples_of(answer))
        await self.played(link, 1)
        await until(lambda: any(m["final"] for m in self.transcripts(link, "model")))
        self.assertEqual([m["text"] for m in self.transcripts(link, "user")], ["what time is it"])
        self.assertEqual(self.transcripts(link, "model")[-1]["text"], answer)
        self.assertEqual(link.states()[:5], ["off", "connecting", "listening", "hearing", "thinking"])
        self.assertIn("speaking", link.states())
        await link.wait_state("listening")
        self.assertEqual(link.errors(), [])

    async def test_speech_over_a_long_answer_cuts_it_at_what_was_heard(self) -> None:
        self.make_local(texts=("tell me a story", ""), replies=(talk_reply(LONG),), pace=1.0)
        link = await self.start()
        await self.say(link)
        await until(lambda: len(link.frames()) >= 12)
        await self.say(link)
        flush = await link.wait_for(is_type("audio.flush"))
        self.assertEqual(flush["response"], 1)
        await self.text(link, {"type": "playback", "response": 1, "played_ms": 1000, "state": "flushed", "underruns": 0})
        cut = await link.wait_for(lambda m: is_type("transcript")(m) and m.get("cut"))
        heard = heard_words(LONG, 24000, samples_of(LONG), whole=True)
        self.assertTrue(heard)
        self.assertEqual((cut["text"], cut["final"]), (heard, True))
        self.assertEqual(link.messages("audio.end"), [])
        await self.text(link, {"type": "text", "text": "go on"})
        await until(lambda: len(self.talk.requests) == 2)
        self.assertEqual(self.talk.requests[1][0][2], {"role": "assistant", "content": heard})

    async def test_a_look_closely_answer_is_spoken(self) -> None:
        self.make_local(texts=("what is on my screen",), replies=(
            talk_reply("Let me look.", calls=(("look_closely", {"question": "What is the value?"}),)),
            talk_reply("Your screen shows the value 4719."),
        ))
        link = await self.start()
        await self.share(link, True)
        await self.say(link)
        request = await link.wait_for(is_type("snapshot.request"))
        data = png(20_000)
        for seq, offset in enumerate(range(0, len(data), PIECE_PAYLOAD)):
            flags = (FLAG_FIRST if offset == 0 else 0) | (FLAG_LAST if offset + PIECE_PAYLOAD >= len(data) else 0)
            frame = encode_frame(Kind.SNAPSHOT, data[offset : offset + PIECE_PAYLOAD], stream=request["id"], seq=seq, t_us=0, flags=flags)
            await self.session.handle_binary(link, frame)
        await self.played(link, 1)
        await self.played(link, 2)
        await until(lambda: [m["text"] for m in self.transcripts(link, "model") if m["final"]][-1:] == ["Your screen shows the value 4719."])
        self.assertEqual(self.vision.calls, [(20_000, "image/png", "What is the value?")])
        messages = self.talk.requests[1][0]
        # Before the question: the session's note that the window is shared (a context text).
        self.assertEqual([m["role"] for m in messages[-3:]], ["user", "assistant", "tool"])
        self.assertEqual(messages[-3]["content"], "what is on my screen")
        self.assertIn("4719", json.loads(messages[-1]["content"])["answer"])
        self.assertEqual([m["phase"] for m in link.messages("tool")], ["start", "ok"])

    async def test_the_stop_phrase_during_an_answer_halts_and_nothing_more_is_spoken(self) -> None:
        self.make_local(texts=("tell me a story", "Jarvis, stop."), replies=(talk_reply(LONG), talk_reply("This is never said.")),
                        pace=1.0, talk_delay_s=0.3)
        link = await self.start()
        await self.say(link)
        await until(lambda: len(link.frames()) >= 3)
        await self.say(link)
        await link.wait_for(lambda m: is_type("state")(m) and m["halted"])
        await asyncio.sleep(0.6)
        self.assertEqual([m["response"] for m in link.messages("audio.begin")], [1])
        self.assertNotIn("This is never said.", self.tts.texts)
        # The reply to the stop phrase is discarded before or during its talk call.
        self.assertLessEqual(len(self.talk.requests), 2)
        self.assertEqual(self.talk.cancelled, len(self.talk.requests) - 1)
