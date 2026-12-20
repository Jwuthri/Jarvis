import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from jarvis.live.base import (
    AudioOut,
    Closed,
    Error,
    Idle,
    Interrupted,
    LiveBackend,
    Ready,
    ResponseDone,
    SessionConfig,
    SpeechStarted,
    SpeechStopped,
    ToolResultRemoved,
    Transcript,
)
from jarvis.live.fake import FakeBackend, load_script, rms, tone

RATE = 24000
CHUNK = RATE // 50  # samples in 20 ms
CFG = SessionConfig(model="parrot", instructions="test", voice="none", language="en-US")


def voiced(ms: int) -> bytes:
    return tone(RATE, ms, 300.0)


def silence(ms: int) -> bytes:
    return bytes(2 * (RATE * ms // 1000))


async def feed(backend: FakeBackend, pcm: bytes) -> None:
    for offset in range(0, len(pcm), 2 * CHUNK):
        await backend.send_audio(pcm[offset : offset + 2 * CHUNK])


async def collect(backend: FakeBackend, until: type, timeout: float = 3.0) -> list:
    """Events up to and including the first instance of ``until``."""
    events = []

    async def run() -> None:
        async for event in backend.events():
            events.append(event)
            if isinstance(event, until):
                return

    await asyncio.wait_for(run(), timeout)
    return events


def write_script(steps: list) -> Path:
    directory = tempfile.mkdtemp()
    path = Path(directory) / "script.json"
    path.write_text(json.dumps({"steps": steps}))
    return path


class HelpersTest(unittest.TestCase):
    def test_tone_length_and_energy(self) -> None:
        pcm = tone(RATE, 600)
        self.assertEqual(len(pcm), 2 * 14400)
        self.assertGreater(rms(pcm), 5000)
        self.assertEqual(rms(tone(RATE, 20, 0)), 0)
        self.assertEqual(rms(b""), 0)


class ParrotTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.backend = FakeBackend(ttfa_ms=20, pace=8.0)
        await self.backend.connect(CFG)

    async def asyncTearDown(self) -> None:
        await self.backend.close()

    def test_is_a_live_backend_with_default_caps(self) -> None:
        self.assertIsInstance(self.backend, LiveBackend)
        caps = self.backend.caps
        self.assertEqual((caps.audio_in_rate, caps.audio_out_rate, caps.tested), (24000, 24000, True))

    async def test_parrot_turn_repeats_the_utterance(self) -> None:
        utterance = voiced(400)
        await feed(self.backend, utterance + silence(520))
        events = await collect(self.backend, Idle)
        kinds = [type(e) for e in events]
        self.assertEqual(kinds[:4], [Ready, SpeechStarted, SpeechStopped, Transcript])
        self.assertEqual(events[3].role, "user")
        audio = [e for e in events if isinstance(e, AudioOut)]
        self.assertEqual(b"".join(a.pcm for a in audio), utterance)
        self.assertTrue(all(len(a.pcm) == 2 * CHUNK for a in audio))
        self.assertEqual({a.response for a in audio}, {1})
        done = [e for e in events if isinstance(e, ResponseDone)]
        self.assertEqual(done, [ResponseDone(1, len(utterance) // 2, recv_t_us=done[0].recv_t_us)])
        model = [e for e in events if isinstance(e, Transcript) and e.role == "model"]
        self.assertEqual((len(model), model[0].response), (1, 1))
        self.assertLess(kinds.index(Transcript, 4), kinds.index(ResponseDone))
        self.assertIsInstance(events[-1], Idle)
        self.assertTrue(all(isinstance(e.recv_t_us, int) for e in events))

    async def test_silence_alone_is_not_speech(self) -> None:
        await feed(self.backend, silence(2000))
        events = await collect(self.backend, Ready)
        self.assertEqual(len(events), 1)
        self.assertTrue(self.backend._queue.empty())

    async def test_utterance_ends_only_after_500_ms_of_silence(self) -> None:
        await feed(self.backend, voiced(200) + silence(480))
        await asyncio.sleep(0.05)
        kinds = [type(self.backend._queue.get_nowait()) for _ in range(self.backend._queue.qsize())]
        self.assertEqual(kinds, [Ready, SpeechStarted])
        await feed(self.backend, silence(20))
        self.assertIsInstance(await asyncio.wait_for(self.backend._queue.get(), 1), SpeechStopped)

    async def test_audio_is_paced_faster_than_real_time(self) -> None:
        backend = FakeBackend(ttfa_ms=0, pace=4.0)
        await backend.connect(CFG)
        await feed(backend, voiced(1000) + silence(500))
        events = await collect(backend, ResponseDone)
        audio = [e for e in events if isinstance(e, AudioOut)]
        span_s = (audio[-1].recv_t_us - audio[0].recv_t_us) / 1e6
        self.assertEqual(len(audio), 50)
        self.assertGreater(span_s, 0.8 * 49 * 0.005)  # 49 gaps of 20 ms / 4
        self.assertLess(span_s, 1.0)  # well under the 1 s of audio
        await backend.close()

    async def test_text_answers_with_a_600_ms_tone(self) -> None:
        await self.backend.send_text("hello", "user")
        events = await collect(self.backend, Idle)
        audio = b"".join(e.pcm for e in events if isinstance(e, AudioOut))
        self.assertEqual(len(audio), 2 * RATE * 600 // 1000)
        done = next(e for e in events if isinstance(e, ResponseDone))
        self.assertEqual((done.response, done.total_samples), (1, RATE * 600 // 1000))
        self.assertTrue(any(isinstance(e, Transcript) and e.role == "model" for e in events))
        self.assertEqual(self.backend.texts, [("hello", "user")])

    async def test_notify_text_is_only_recorded(self) -> None:
        await self.backend.send_text("job done", "notify")
        await asyncio.sleep(0.05)
        self.assertEqual(self.backend._queue.qsize(), 1)  # only Ready
        self.assertEqual(self.backend.texts, [("job done", "notify")])

    async def test_context_text_is_only_recorded(self) -> None:
        await self.backend.send_text("The user stopped sharing.", "context")
        await asyncio.sleep(0.05)
        self.assertEqual(self.backend._queue.qsize(), 1)  # only Ready
        self.assertEqual(self.backend.texts, [("The user stopped sharing.", "context")])

    async def test_discard_during_an_utterance_ends_the_turn_and_discards_its_response(self) -> None:
        # As the OpenAI adapter does it: the turn ends after the discard, with nothing in it.
        backend = FakeBackend(ttfa_ms=50, pace=8.0)
        await backend.connect(CFG)
        await feed(backend, voiced(300))
        await collect(backend, SpeechStarted)
        await backend.interrupt(0, response=None)
        events = await collect(backend, Idle)
        self.assertEqual([type(e) for e in events], [SpeechStopped, Idle])
        self.assertEqual(backend.discarded, 1)
        # Silence afterwards is not a turn; the next utterance is answered as response 1.
        await feed(backend, silence(600))
        await feed(backend, voiced(200) + silence(520))
        events = await collect(backend, ResponseDone)
        self.assertEqual([e.response for e in events if isinstance(e, ResponseDone)], [1])
        self.assertEqual(backend.discarded, 1)
        await backend.close()

    async def test_interrupt_stops_emission_at_once(self) -> None:
        backend = FakeBackend(ttfa_ms=0, pace=1.0)
        await backend.connect(CFG)
        await backend.send_text("long answer", "user")
        events = await collect(backend, AudioOut)
        await backend.interrupt(20, response=1)
        events += await collect(backend, Transcript)
        interrupted = next(e for e in events if isinstance(e, Interrupted))
        self.assertEqual(interrupted.response, 1)
        # The rewrite is reported like the OpenAI adapter does: 20 ms of 600 covers none of the words.
        self.assertEqual(events[-1], Transcript("model", "", True, 1, cut=True, recv_t_us=events[-1].recv_t_us))
        await asyncio.sleep(0.1)
        self.assertTrue(backend._queue.empty())
        self.assertFalse(any(isinstance(e, ResponseDone) for e in events))
        self.assertEqual(backend.interrupts, [(1, 20)])
        await backend.close()

    async def test_a_cut_of_an_ended_response_reports_the_heard_share_of_its_words(self) -> None:
        backend = FakeBackend(ttfa_ms=0, pace=8.0)
        await backend.connect(CFG)
        await backend.send_text("long answer", "user")
        events = await collect(backend, Idle)
        self.assertEqual(events[-3].text, "[parrot] a 600 ms tone for: long answer")
        await backend.interrupt(600, response=1)  # heard in full: nothing to rewrite
        await backend.interrupt(300, response=1)
        events = await collect(backend, Transcript)
        self.assertEqual([(e.text, e.cut) for e in events], [("[parrot] a 600 ms", True)])
        await backend.interrupt(100, response=1)  # each response is cut once
        await asyncio.sleep(0.05)
        self.assertTrue(backend._queue.empty())
        await backend.close()

    async def test_a_script_can_report_a_cut_reply(self) -> None:
        steps = load_script(
            write_script([{"at_ms": 0, "event": "Transcript", "role": "model", "text": "The code", "final": True, "response": 1, "cut": True}])
        )
        backend = FakeBackend(script=steps)
        await backend.connect(CFG)
        (event,) = await collect(backend, Transcript)
        self.assertEqual((event.text, event.response, event.cut), ("The code", 1, True))
        await backend.close()
        with self.assertRaisesRegex(ValueError, "step 0: a cut transcript must be a final model transcript"):
            load_script(write_script([{"at_ms": 0, "event": "Transcript", "role": "user", "text": "x", "final": True, "cut": True}]))

    async def test_a_script_can_report_a_removed_tool_result(self) -> None:
        steps = load_script(write_script([{"at_ms": 0, "event": "ToolResultRemoved", "call_id": "c1", "reason": "unheard"}]))
        backend = FakeBackend(script=steps)
        await backend.connect(CFG)
        (event,) = await collect(backend, ToolResultRemoved)
        self.assertEqual((event.call_id, event.reason), ("c1", "unheard"))
        await backend.close()

    async def test_interrupt_before_the_response_starts_discards_it_when_it_starts(self) -> None:
        backend = FakeBackend(ttfa_ms=100, pace=8.0)
        await backend.connect(CFG)
        await backend.send_text("first", "user")
        await backend.interrupt(0, response=None)  # the response does not exist yet
        events = await collect(backend, Idle)
        self.assertEqual([type(e) for e in events], [Ready, Idle])
        self.assertEqual(backend.discarded, 1)
        # The mark covered one response only.
        await backend.send_text("second", "user")
        events = await collect(backend, Idle)
        self.assertEqual({e.response for e in events if isinstance(e, AudioOut)}, {1})
        await backend.close()

    async def test_new_user_input_clears_a_pending_discard(self) -> None:
        backend = FakeBackend(ttfa_ms=100, pace=8.0)
        await backend.connect(CFG)
        await backend.send_text("first", "user")
        await backend.interrupt(0, response=None)
        await backend.send_text("instead", "user")  # wanted: neither response is discarded
        events = await collect(backend, ResponseDone)
        events += await collect(backend, ResponseDone)
        self.assertEqual([e.response for e in events if isinstance(e, ResponseDone)], [1, 2])
        self.assertEqual(backend.discarded, 0)
        await backend.close()

    async def test_interrupt_with_nothing_pending_marks_nothing(self) -> None:
        backend = FakeBackend(ttfa_ms=0, pace=8.0)
        await backend.connect(CFG)
        await backend.interrupt(0, response=None)
        await backend.send_text("hello", "user")
        events = await collect(backend, ResponseDone)
        self.assertEqual(events[-1].response, 1)
        self.assertEqual(backend.discarded, 0)
        await backend.close()

    async def test_response_numbers_increase(self) -> None:
        await self.backend.send_text("one", "user")
        first = await collect(self.backend, Idle)
        await self.backend.send_text("two", "user")
        second = await collect(self.backend, Idle)
        self.assertEqual({e.response for e in first if isinstance(e, AudioOut)}, {1})
        self.assertEqual({e.response for e in second if isinstance(e, AudioOut)}, {2})

    async def test_close_emits_closed_and_ends_events(self) -> None:
        await self.backend.close()
        events = await collect(self.backend, Closed)
        self.assertIsInstance(events[-1], Closed)
        with self.assertRaises(RuntimeError):
            await self.backend.send_audio(silence(20))
        with self.assertRaises(RuntimeError):
            await self.backend.connect(CFG)

    async def test_records_images_and_tool_results(self) -> None:
        await self.backend.send_image(b"\xff\xd8jpeg")
        await self.backend.send_tool_result("c1", "run_task", {"ok": True}, "silent")
        self.assertEqual(self.backend.image_sizes, [6])
        self.assertEqual(self.backend.tool_results, [("c1", "run_task", {"ok": True}, "silent")])

    async def test_accepts_images_and_clears_them(self) -> None:
        self.assertEqual((self.backend.caps.video, self.backend.caps.max_fps), ("images", 0.5))
        self.assertTrue(await self.backend.send_image(b"\xff\xd8\xffa"))
        await self.backend.send_image(b"\xff\xd8\xffbc")
        self.assertEqual((self.backend.image_sizes, self.backend.images_held), ([4, 5], 2))
        await self.backend.clear_images()
        self.assertEqual((self.backend.images_held, self.backend.image_clears), (0, 1))
        await self.backend.send_image(b"\xff\xd8\xffd")
        self.assertEqual((self.backend.image_sizes, self.backend.images_held), ([4, 5, 4], 1))
        await self.backend.close()
        with self.assertRaises(RuntimeError):
            await self.backend.clear_images()

    def test_max_fps_is_configurable(self) -> None:
        self.assertEqual(FakeBackend(max_fps=2.0).caps.max_fps, 2.0)
        self.assertEqual(FakeBackend(max_fps=0).caps.max_fps, 0)


class ScriptTest(unittest.IsolatedAsyncioTestCase):
    async def test_script_emits_every_event_kind_in_order(self) -> None:
        path = write_script(
            [
                {"at_ms": 0, "event": "Ready", "session_id": "fake-1"},
                {"at_ms": 10, "event": "SpeechStarted"},
                {"at_ms": 10, "event": "SpeechStopped"},
                {"at_ms": 20, "event": "Transcript", "role": "user", "text": "hi", "final": True},
                {"at_ms": 30, "event": "AudioOut", "response": 1, "duration_ms": 100},
                {"at_ms": 30, "event": "AudioOut", "response": 1, "duration_ms": 40, "tone_hz": 0},
                {"at_ms": 40, "event": "ResponseDone", "response": 1},
                {"at_ms": 40, "event": "Idle"},
                {"at_ms": 50, "event": "Error", "code": "connection_lost", "fatal": False, "message": "dropped"},
                {"at_ms": 60, "event": "Ready", "session_id": "fake-2"},
                {"at_ms": 70, "event": "ToolCall", "call_id": "c1", "name": "run_task", "args": {"goal": "x"}},
                {"at_ms": 70, "event": "ToolCall", "call_id": "c1", "name": "run_task", "args": {"goal": "x"}},
                {"at_ms": 80, "event": "ToolCancel", "ids": ["c1"]},
                {"at_ms": 80, "event": "Interrupted", "response": 1},
                {"at_ms": 80, "event": "ResumeToken", "token": "h1"},
                {"at_ms": 80, "event": "Usage", "tokens_by_modality": {"audio_in": 5}, "context_tokens": 9},
                {"at_ms": 90, "event": "Closed", "reason": "goAway"},
            ]
        )
        backend = FakeBackend(script=load_script(path))
        self.assertEqual(backend.mode, "script")
        await backend.connect(CFG)
        events = await collect(backend, Closed)
        names = [type(e).__name__ for e in events]
        self.assertEqual(
            names,
            [
                "Ready", "SpeechStarted", "SpeechStopped", "Transcript", "AudioOut", "AudioOut", "ResponseDone",
                "Idle", "Error", "Ready", "ToolCall", "ToolCall", "ToolCancel", "Interrupted", "ResumeToken",
                "Usage", "Closed",
            ],
        )
        self.assertEqual(events[6].total_samples, RATE * 140 // 1000)
        self.assertEqual(events[12].ids, ("c1",))
        self.assertEqual(events[10].call_id, events[11].call_id)
        self.assertIsInstance(events[8], Error)
        self.assertEqual(events[9].session_id, "fake-2")
        self.assertGreaterEqual(events[-1].recv_t_us - events[0].recv_t_us, 80_000)
        await backend.send_audio(silence(20))  # input is still accepted until close()
        await backend.close()

    async def test_explicit_total_samples_and_a_response_that_never_ends(self) -> None:
        path = write_script(
            [
                {"at_ms": 0, "event": "Ready", "session_id": "fake-1"},
                {"at_ms": 0, "event": "AudioOut", "response": 1, "duration_ms": 20},
                {"at_ms": 0, "event": "ResponseDone", "response": 1, "total_samples": 7},
                {"at_ms": 0, "event": "AudioOut", "response": 2, "duration_ms": 20},
            ]
        )
        backend = FakeBackend(script=load_script(path))
        await backend.connect(CFG)
        events = await collect(backend, ResponseDone)
        self.assertEqual(events[-1].total_samples, 7)
        last = await asyncio.wait_for(backend._queue.get(), 1)
        self.assertEqual((type(last), last.response), (AudioOut, 2))
        await asyncio.sleep(0.05)
        self.assertTrue(backend._queue.empty())
        await backend.interrupt(0, response=None)  # script mode records only
        self.assertEqual(backend.interrupts, [(None, 0)])
        await backend.close()
        self.assertIsInstance(await asyncio.wait_for(backend._queue.get(), 1), Closed)

    def test_bad_scripts_are_rejected(self) -> None:
        cases = {
            "not json": None,
            "no steps": {"nope": []},
            "unknown event": {"steps": [{"at_ms": 0, "event": "Bogus"}]},
            "missing field": {"steps": [{"at_ms": 0, "event": "Ready"}]},
            "unknown field": {"steps": [{"at_ms": 0, "event": "Idle", "x": 1}]},
            "negative time": {"steps": [{"at_ms": -1, "event": "Idle"}]},
            "time goes back": {"steps": [{"at_ms": 5, "event": "Idle"}, {"at_ms": 4, "event": "Idle"}]},
            "audio without duration": {"steps": [{"at_ms": 0, "event": "AudioOut", "response": 1}]},
            "raw pcm": {"steps": [{"at_ms": 0, "event": "AudioOut", "response": 1, "duration_ms": 20, "pcm": "00"}]},
            "bad cancel ids": {"steps": [{"at_ms": 0, "event": "ToolCancel", "ids": "c1"}]},
        }
        for name, document in cases.items():
            with self.subTest(name):
                path = Path(tempfile.mkdtemp()) / "s.json"
                path.write_text("{not json" if document is None else json.dumps(document))
                with self.assertRaises(ValueError):
                    load_script(path)


if __name__ == "__main__":
    unittest.main()
