"""The session's spoken stop phrase, camera frames, heard-turn replay, standby and wake, and the spending caps."""

import asyncio
import logging
import tempfile
from pathlib import Path
from typing import Any

from jarvis.claude_prices import Usage as ClaudeUsage
from jarvis.lifecycle.cost import CostMeter, LivePrice
from jarvis.lifecycle.turns import REPLAY_HEADER
from jarvis.lifecycle.wake import pcm_bytes
from jarvis.live.base import Idle, Transcript, Usage
from jarvis.memory import MemoryStore
from jarvis.session import (
    CAMERA_OFF_NOTICE,
    CAMERA_ON_NOTICE,
    IMAGE_LABEL,
    SCREEN_OFF_NOTICE,
    SCREEN_ON_NOTICE,
    STANDBY_AFTER_S,
    now_us,
)
from jarvis.wire import FLAG_FIRST, FLAG_LAST, Kind, encode_frame
from jarvis.worker.jobs import TaskEvent

from tests.unit import test_session as base
from tests.unit.test_memory import FakeSummaryModel
from tests.unit.test_worker_jobs import Clock, FakeWorker

MemoryLink = base.MemoryLink
until = base.until
is_type = base.is_type
jpeg = base.jpeg
voiced = base.voiced
silence = base.silence
READY = {"at_ms": 0, "event": "Ready", "session_id": "p1"}


def replay(*lines: str) -> tuple[str, str]:
    return ("\n".join([REPLAY_HEADER, *lines]), "context")


def camera_paces(link: MemoryLink) -> list[tuple[float, float]]:
    return [(round(m["screen_fps"], 3), round(m["camera_fps"], 3)) for m in link.messages("capture.pace")]


def state_dir(case: Any) -> Path:
    """A private state folder for one test, removed after it."""
    folder = tempfile.TemporaryDirectory()
    case.addCleanup(folder.cleanup)
    return Path(folder.name)


class LifecycleCase(base.SessionTestCase):
    async def media(self, link: MemoryLink, *, screen: bool, camera: bool) -> None:
        await self.text(link, {"type": "media.state", "mic": "on", "screen": "on" if screen else "off", "camera": "on" if camera else "off"})

    async def camera_frame(self, link: MemoryLink, data: bytes) -> None:
        """One camera frame as one or more kind-3 pieces with FIRST and LAST flags."""
        offsets = range(0, len(data), base.PIECE_PAYLOAD)
        for offset in offsets:
            flags = (FLAG_FIRST if offset == 0 else 0) | (FLAG_LAST if offset + base.PIECE_PAYLOAD >= len(data) else 0)
            piece = data[offset : offset + base.PIECE_PAYLOAD]
            await self.session.handle_binary(
                link, encode_frame(Kind.CAMERA, piece, stream=self.camera_id, seq=self.camera_seq, t_us=0, flags=flags)
            )
            self.camera_seq += 1
        self.camera_id += 1

    def make_session(self, **kwargs: Any) -> Any:
        self.camera_seq = 0
        self.camera_id = 0
        return super().make_session(**kwargs)

    def emit(self, event: Any) -> None:
        self.backend._emit(event)


class StopPhraseTest(LifecycleCase):
    async def test_the_stop_phrase_halts_like_the_stop_button(self) -> None:
        self.make_session(
            script=[
                READY,
                {"at_ms": 10, "event": "SpeechStarted"},
                {"at_ms": 20, "event": "SpeechStopped"},
                {"at_ms": 60, "event": "Transcript", "role": "user", "text": "Jarvis, stop.", "final": True},
            ]
        )
        link = await self.attach()
        with self.assertLogs("jarvis.session", "INFO") as logs:
            backend = await self.start_live(link)
            await link.wait_state("halted")
        self.assertIn("halted (voice)", "\n".join(logs.output))
        # The reply the provider is about to start for the phrase is discarded, as at a halt.
        self.assertEqual(backend.interrupts, [(None, 0)])
        self.assertEqual([(m["role"], m["text"]) for m in link.messages("transcript")], [("user", "Jarvis, stop.")])
        before = backend.audio_in_bytes
        await self.mic(link, voiced(100))
        self.assertEqual(backend.audio_in_bytes, before)
        await self.text(link, {"type": "resume"})
        self.assertEqual(link.messages("state")[-1]["live"], "listening")

    async def test_a_reply_already_playing_is_flushed_and_cut_where_the_client_stopped(self) -> None:
        self.make_session(
            script=[
                READY,
                {"at_ms": 10, "event": "SpeechStopped"},
                {"at_ms": 20, "event": "AudioOut", "response": 1, "duration_ms": 200},
                {"at_ms": 80, "event": "Transcript", "role": "user", "text": "STOP, stop!", "final": True},
            ]
        )
        link = await self.attach()
        backend = await self.start_live(link)
        flush = await link.wait_for(is_type("audio.flush"))
        await self.text(link, {"type": "playback", "response": flush["response"], "played_ms": 0, "state": "flushed", "underruns": 0})
        await until(lambda: len(backend.interrupts) == 2)
        self.assertEqual(backend.interrupts, [(None, 0), (1, 0)])
        self.assertEqual(self.session.live, "halted")

    async def test_a_longer_request_a_bare_stop_or_a_partial_does_not_halt(self) -> None:
        self.make_session(
            script=[
                READY,
                {"at_ms": 10, "event": "Transcript", "role": "user", "text": "Jarvis, stop", "final": False},
                {"at_ms": 20, "event": "Transcript", "role": "user", "text": "Jarvis, stop the music.", "final": True},
                {"at_ms": 30, "event": "Transcript", "role": "user", "text": "Stop.", "final": True},
                {"at_ms": 40, "event": "Transcript", "role": "model", "text": "Jarvis, stop.", "final": True},
            ]
        )
        link = await self.attach()
        backend = await self.start_live(link)
        await until(lambda: len(link.messages("transcript")) == 4)
        self.assertEqual((self.session.live, backend.interrupts), ("listening", []))

    async def job_then_phrase(self, scope: Any) -> tuple[MemoryLink, FakeWorker]:
        worker = FakeWorker(scope)
        worker.hold = asyncio.Event()
        self.make_session(script=[READY], worker=worker, clock=Clock())
        link = await self.attach()
        await self.start_live(link)
        self.emit(base.SpeechStopped(recv_t_us=now_us()))
        args = {"goal": base.GOAL, **({"access": "write"} if scope else {})}
        self.emit(base.ToolCall("call_run", "run_task", args, recv_t_us=now_us()))
        await link.wait_for(lambda m: is_type("task")(m) and m["phase"] in ("started", "waiting"))
        self.emit(Transcript("user", "Cancel everything.", True, recv_t_us=now_us()))
        await link.wait_for(lambda m: is_type("task")(m) and m["phase"] == "stopped")
        self.assertEqual(self.session.live, "halted")
        return link, worker

    async def test_the_phrase_stops_a_running_job(self) -> None:
        _, worker = await self.job_then_phrase(None)
        self.assertTrue(worker.cancelled)

    async def test_the_phrase_closes_the_card_of_a_waiting_job(self) -> None:
        link, worker = await self.job_then_phrase(base.WRITE_SCOPE)
        self.assertEqual(link.messages("confirm.closed")[0]["outcome"], "halt")
        self.assertEqual(worker.runs, [])

    async def test_the_phrase_is_not_a_heard_turn(self) -> None:
        self.make_session(
            scripts=[
                [
                    READY,
                    {"at_ms": 10, "event": "Transcript", "role": "user", "text": "hello there", "final": True},
                    {"at_ms": 20, "event": "Transcript", "role": "user", "text": "Jarvis stop", "final": True},
                    {"at_ms": 100, "event": "Ready", "session_id": "p2"},
                    {"at_ms": 100, "event": "Error", "code": "context_lost", "fatal": False, "message": "new conversation"},
                ]
            ]
        )
        link = await self.attach()
        backend = await self.start_live(link)
        await until(lambda: backend.texts)
        self.assertEqual(backend.texts, [replay('User: "hello there"')])


class CameraTest(LifecycleCase):
    async def test_screen_and_camera_share_the_rate(self) -> None:
        self.make_session(max_fps=3)
        link = await self.attach()
        await self.media(link, screen=True, camera=True)
        await self.start_live(link)
        self.assertEqual(camera_paces(link), [(2.0, 1.0)])
        await self.media(link, screen=False, camera=True)
        self.assertEqual(camera_paces(link)[-1], (0.0, 3.0))
        await self.text(link, {"type": "halt"})
        self.assertEqual(camera_paces(link)[-1], (0.0, 0.0))
        await self.text(link, {"type": "resume"})
        await self.media(link, screen=False, camera=False)
        self.assertEqual(camera_paces(link)[-2:], [(0.0, 3.0), (0.0, 0.0)])

    async def test_camera_images_are_announced_labelled_and_cleared_like_the_screen(self) -> None:
        self.make_session(max_fps=20)
        link = await self.attach()
        await self.media(link, screen=True, camera=True)
        backend = await self.start_live(link)
        await self.screen_frame(link, jpeg(200))
        self.assertEqual(backend.texts, [(SCREEN_ON_NOTICE, "context")])
        await asyncio.sleep(0.06)
        await self.camera_frame(link, jpeg(300))
        await asyncio.sleep(0.06)
        await self.camera_frame(link, jpeg(301))
        await asyncio.sleep(0.06)
        await self.screen_frame(link, jpeg(201))
        self.assertEqual(backend.image_sizes, [200, 300, 301, 201])
        self.assertEqual(
            [text for text, _ in backend.texts],
            [SCREEN_ON_NOTICE, IMAGE_LABEL["camera"], CAMERA_ON_NOTICE, IMAGE_LABEL["screen"]],
        )
        self.assertTrue(all(kind == "context" for _, kind in backend.texts))

        paces_before = len(link.messages("capture.pace"))
        await self.media(link, screen=True, camera=False)
        # Every image was removed, so the screen is asked for its current view again (a pause, then its rate).
        self.assertEqual((backend.image_clears, backend.images_held), (1, 0))
        self.assertEqual(backend.texts[-1], (CAMERA_OFF_NOTICE, "context"))
        self.assertEqual(camera_paces(link)[paces_before:], [(0.0, 0.0), (20.0, 0.0)])
        await asyncio.sleep(0.06)
        await self.screen_frame(link, jpeg(202))
        self.assertEqual(len(backend.texts), 5)  # the screen was announced and labelled already
        self.assertEqual(
            self.session.metrics.summary()["camera"],
            {"frames": 2, "forwarded": 2, "bytes_forwarded": 601, "largest_bytes": 301, "dropped": {}},
        )

    async def test_camera_frames_are_dropped_while_off_halted_or_not_live(self) -> None:
        self.make_session(max_fps=20)
        link = await self.attach()
        await self.camera_frame(link, jpeg(100))  # off
        await self.media(link, screen=False, camera=True)
        await self.camera_frame(link, jpeg(101))  # not live
        backend = await self.start_live(link)
        await self.text(link, {"type": "halt"})
        await self.camera_frame(link, jpeg(102))
        # Turned off while halted: the images go at once, the line follows at resume.
        await self.media(link, screen=False, camera=False)
        self.assertEqual(backend.image_sizes, [])
        self.assertEqual(self.session.metrics.camera.dropped, {"camera_off": 1, "not_live": 1, "halted": 1})

    async def test_a_backend_without_vision_gets_no_camera_frames(self) -> None:
        self.make_session(max_fps=0)
        link = await self.attach()
        await self.media(link, screen=False, camera=True)
        backend = await self.start_live(link)
        await self.camera_frame(link, jpeg(103))
        self.assertEqual((backend.image_sizes, camera_paces(link)), ([], []))
        self.assertEqual(self.session.metrics.camera.dropped, {"no_vision": 1})

    async def test_the_camera_stopped_while_halted_is_told_at_resume(self) -> None:
        self.make_session(max_fps=20)
        link = await self.attach()
        await self.media(link, screen=False, camera=True)
        backend = await self.start_live(link)
        await self.camera_frame(link, jpeg(300))
        await self.text(link, {"type": "halt"})
        await self.media(link, screen=False, camera=False)
        self.assertEqual((backend.texts, backend.image_clears), ([(CAMERA_ON_NOTICE, "context")], 1))
        await self.text(link, {"type": "resume"})
        self.assertEqual(backend.texts, [(CAMERA_ON_NOTICE, "context"), (CAMERA_OFF_NOTICE, "context")])

    async def test_held_frames_of_both_sources_go_in_the_order_they_came(self) -> None:
        self.make_session(max_fps=5)  # one image per 200 ms
        link = await self.attach()
        await self.media(link, screen=True, camera=True)
        backend = await self.start_live(link)
        await self.screen_frame(link, jpeg(100))
        await self.camera_frame(link, jpeg(200))  # held
        await self.screen_frame(link, jpeg(101))  # held behind the camera frame
        await self.camera_frame(link, jpeg(201))  # replaces 200 and keeps its place
        await until(lambda: len(backend.image_sizes) == 3, timeout=1.0)
        self.assertEqual(backend.image_sizes, [100, 201, 101])
        self.assertEqual(self.session.metrics.camera.dropped, {"replaced": 1})
        await asyncio.sleep(0.25)
        self.assertEqual(len(backend.image_sizes), 3)

    async def test_turning_the_camera_off_drops_only_its_held_frame(self) -> None:
        self.make_session(max_fps=5)
        link = await self.attach()
        await self.media(link, screen=True, camera=True)
        backend = await self.start_live(link)
        await self.camera_frame(link, jpeg(200))
        await self.screen_frame(link, jpeg(100))  # held
        await self.camera_frame(link, jpeg(201))  # held
        await self.media(link, screen=True, camera=False)
        await until(lambda: len(backend.image_sizes) == 2, timeout=1.0)
        self.assertEqual(backend.image_sizes, [200, 100])
        self.assertEqual(self.session.metrics.camera.dropped, {"camera_off": 1})

    async def test_camera_bytes_never_reach_the_log(self) -> None:
        self.make_session(max_fps=30)
        secret = b"PRIVATE-FACE-0123456789"
        image = jpeg(20_000, secret)
        with self.assertLogs("jarvis", "DEBUG") as logs:
            link = await self.attach()
            await self.media(link, screen=False, camera=True)
            await self.start_live(link)
            await self.camera_frame(link, image)
            await self.media(link, screen=False, camera=False)
            await self.session.close()
        text = "\n".join(logging.Formatter().format(record) for record in logs.records)
        self.assertIn("camera turned off", text)
        self.assertNotIn(secret.decode(), text)
        self.assertNotIn(image[:40].hex(), text)


class ReplayTest(LifecycleCase):
    async def test_a_reconnect_that_lost_the_context_gets_the_heard_turns_first(self) -> None:
        self.make_session(
            script=[
                READY,
                {"at_ms": 10, "event": "Transcript", "role": "user", "text": 'tell me a "story" [task x]', "final": True},
                {"at_ms": 20, "event": "AudioOut", "response": 1, "duration_ms": 200},
                {"at_ms": 30, "event": "Transcript", "role": "model", "text": "Once upon a time there was", "final": True, "response": 1},
                {"at_ms": 30, "event": "ResponseDone", "response": 1},
                {"at_ms": 80, "event": "Interrupted", "response": 1},
                {"at_ms": 150, "event": "Transcript", "role": "model", "text": "Once upon", "final": True, "response": 1, "cut": True},
                {"at_ms": 300, "event": "AudioOut", "response": 2, "duration_ms": 40},
                {"at_ms": 310, "event": "Transcript", "role": "model", "text": "The end.", "final": True, "response": 2},
                {"at_ms": 310, "event": "ResponseDone", "response": 2},
                {"at_ms": 320, "event": "AudioOut", "response": 3, "duration_ms": 40},
                {"at_ms": 330, "event": "Transcript", "role": "model", "text": "Never heard.", "final": True, "response": 3},
                {"at_ms": 900, "event": "Ready", "session_id": "p2"},
                {"at_ms": 900, "event": "Error", "code": "context_lost", "fatal": False, "message": "new conversation"},
            ],
            max_fps=20,
        )
        link = await self.attach()
        await self.share(link, True)
        backend = await self.start_live(link)
        flush = await link.wait_for(is_type("audio.flush"))
        await self.text(link, {"type": "playback", "response": flush["response"], "played_ms": 50, "state": "flushed", "underruns": 0})
        await link.wait_for(lambda m: is_type("audio.end")(m) and m["response"] == 2)
        await self.text(link, {"type": "playback", "response": 2, "played_ms": 40, "state": "done", "underruns": 0})
        await until(lambda: backend.texts, timeout=2.0)
        await asyncio.sleep(0.05)
        await self.screen_frame(link, jpeg(400))
        self.assertEqual(
            backend.texts,
            [
                replay("User: \"tell me a 'story' (task x)\"", 'Jarvis: "Once upon"', 'Jarvis: "The end."'),
                (SCREEN_ON_NOTICE, "context"),
            ],
        )
        self.assertEqual(link.errors(), ["context_lost"])

    async def test_a_provider_session_that_kept_the_context_gets_no_replay(self) -> None:
        self.make_session(
            script=[
                READY,
                {"at_ms": 10, "event": "Transcript", "role": "user", "text": "hello", "final": True},
                {"at_ms": 50, "event": "Ready", "session_id": "p1-resumed"},
            ]
        )
        link = await self.attach()
        backend = await self.start_live(link)
        await link.wait_for(is_type("transcript"))
        await asyncio.sleep(0.1)
        self.assertEqual(backend.texts, [])

    async def test_each_live_run_replays_only_its_own_turns(self) -> None:
        reconnect = [
            READY,
            {"at_ms": 10, "event": "Transcript", "role": "user", "text": "first run", "final": True},
            {"at_ms": 50, "event": "Ready", "session_id": "p2"},
            {"at_ms": 50, "event": "Error", "code": "context_lost", "fatal": False, "message": "new conversation"},
        ]
        self.make_session(script=reconnect)
        link = await self.attach()
        first = await self.start_live(link)
        await until(lambda: first.texts)
        await self.text(link, {"type": "live.stop"})
        await self.text(link, {"type": "live.start"})
        await until(lambda: self.backend.texts)
        self.assertEqual(self.backend.texts, [replay('User: "first run"')])
        self.assertEqual(first.texts, [replay('User: "first run"')])


class StandbyTest(LifecycleCase):
    def setUp(self) -> None:
        super().setUp()
        self.memory = MemoryStore(state_dir(self))
        self.summaries = FakeSummaryModel("The user asked the time.\nJarvis said it was noon.")

    def options(self, **extra: Any) -> dict[str, Any]:
        return {"standby_after_s": 0.1, "memory": self.memory, "summary_model": self.summaries, **extra}

    async def test_a_quiet_session_goes_to_standby_and_a_wake_click_brings_it_back(self) -> None:
        self.make_session(
            scripts=[
                [
                    READY,
                    {"at_ms": 10, "event": "Transcript", "role": "user", "text": "What time is it?", "final": True},
                    {"at_ms": 20, "event": "Transcript", "role": "model", "text": "It is noon.", "final": True},
                ],
                None,
            ],
            options=self.options(),
        )
        self.memory.add("Prefers metric units.")
        block = self.memory.instructions_block()
        link = await self.attach()
        await self.share(link, True)
        first = await self.start_live(link)
        await link.wait_state("standby")
        self.assertEqual(first.config.instructions, f"test\n\n{block}")
        self.assertTrue(first.closed)
        self.assertEqual(self.session.live, "standby")
        self.assertEqual(self.summaries.transcripts, [])  # two heard turns get no summary
        self.assertEqual(base.paces(link)[-1], 0)  # frames pause
        await self.text(link, {"type": "wake", "reason": "space"})
        await until(lambda: link.states()[-1] == "listening")
        second = self.backends[1]
        self.assertEqual(link.states()[-4:], ["listening", "standby", "connecting", "listening"])
        self.assertEqual(second.config.instructions, f"test\n\n{block}")
        self.assertEqual(second.texts, [replay('User: "What time is it?"', 'Jarvis: "It is noon."')])
        self.assertEqual(base.paces(link)[-1], 0.5)

    async def test_standby_writes_a_summary_of_the_heard_turns_and_prices_it(self) -> None:
        self.make_session(
            script=[
                READY,
                {"at_ms": 10, "event": "Transcript", "role": "user", "text": "What time is it?", "final": True},
                {"at_ms": 20, "event": "Transcript", "role": "model", "text": "It is noon.", "final": True},
                {"at_ms": 30, "event": "Transcript", "role": "user", "text": "And the date?", "final": True},
                {"at_ms": 40, "event": "Transcript", "role": "model", "text": "The nineteenth.", "final": True},
            ],
            options=self.options(meter=CostMeter(state_dir(self), "test-live", None)),
        )
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        await until(lambda: self.memory.summaries())
        self.assertEqual(self.summaries.transcripts, [
            "User: What time is it?\nJarvis: It is noon.\nUser: And the date?\nJarvis: The nineteenth."
        ])
        self.assertEqual(self.memory.summaries()[0].lines, ("The user asked the time.", "Jarvis said it was noon."))
        usage = await link.wait_for(is_type("usage"))
        self.assertAlmostEqual(usage["usd_today"], (500 * 0.10 + 60 * 0.50) / 1_000_000)  # claude-haiku-5-5
        self.assertEqual(list(usage["usd_today_by_role"]), ["summary"])
        self.assertIn("Summaries of earlier conversations", self.memory.instructions_block())

    async def test_mic_audio_in_standby_reaches_nobody_without_voice_wake(self) -> None:
        self.make_session(options=self.options(wake_on_voice=False))
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        await self.mic(link, silence(500) + voiced(1000))
        await asyncio.sleep(0.05)
        self.assertEqual(self.session.live, "standby")
        self.assertEqual((self.backend.audio_in_bytes, self.backend.connected), (0, False))
        self.assertEqual(self.session.metrics.mic_frames_standby, 75)

    async def test_speech_wakes_it_and_the_new_connection_gets_the_first_words(self) -> None:
        self.make_session(options=self.options(), ttfa_ms=10, pace=8.0)
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        speech = silence(1000) + voiced(400) + silence(600)
        await self.mic(link, speech)
        await until(lambda: len(self.backends) == 2 and self.backends[1].audio_in_bytes == len(speech))
        second = self.backends[1]
        states = link.states()
        self.assertEqual(states[states.index("standby") :][:3], ["standby", "connecting", "listening"])
        # The parrot answers the whole utterance: none of its words was lost to the wake.
        end = await link.wait_for(is_type("audio.end"))
        self.assertEqual(end["total_samples"] * 2, len(voiced(400)))
        await self.mic(link, silence(20))
        self.assertEqual(second.audio_in_bytes, len(speech) + len(silence(20)))

    async def test_only_the_last_2_s_before_the_wake_go_first(self) -> None:
        self.make_session(options=self.options())
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        await self.mic(link, silence(3000) + voiced(300))
        await until(lambda: len(self.backends) == 2 and self.backends[1].audio_in_bytes > 0)
        await asyncio.sleep(0.02)
        self.assertEqual(self.backends[1].audio_in_bytes, pcm_bytes(base.RATE, 2.0))

    async def test_a_picture_and_its_question_stay_together_across_wake(self) -> None:
        self.make_session(options=self.options(), ttfa_ms=0)
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        await self.text(link, {"type": "text", "text": "What is it?", "image": "/9j/2Q=="})
        await until(lambda: ("What is it?", "user") in self.backends[-1].texts)
        self.assertEqual(self.backends[0].image_sizes, [])
        self.assertEqual(self.backends[1].image_sizes, [4])

    async def test_typed_text_wakes_it_and_is_answered_after_the_replay(self) -> None:
        self.make_session(
            scripts=[[READY, {"at_ms": 10, "event": "Transcript", "role": "user", "text": "hi", "final": True}], None],
            options=self.options(),
            ttfa_ms=10,
            pace=8.0,
        )
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        await self.text(link, {"type": "text", "text": "and now?"})
        await self.text(link, {"type": "text", "text": "hello?"})  # while it connects: queued behind
        await link.wait_for(is_type("audio.end"))
        self.assertEqual(self.backends[1].texts, [replay('User: "hi"'), ("and now?", "user"), ("hello?", "user")])

    async def test_nothing_goes_to_standby_while_the_client_still_plays_a_reply(self) -> None:
        self.make_session(
            script=[READY, {"at_ms": 10, "event": "AudioOut", "response": 1, "duration_ms": 40}, {"at_ms": 20, "event": "ResponseDone", "response": 1}],
            options=self.options(),
        )
        link = await self.attach()
        await self.start_live(link)
        await link.wait_for(is_type("audio.end"))
        await asyncio.sleep(0.25)
        self.assertEqual(self.session.live, "speaking")
        await self.text(link, {"type": "playback", "response": 1, "played_ms": 40, "state": "done", "underruns": 0})
        await link.wait_state("standby")

    async def test_a_running_job_keeps_it_awake_and_its_notice_is_replayed(self) -> None:
        worker = FakeWorker()
        worker.summary = base.SUMMARY
        worker.hold = asyncio.Event()
        clock = Clock()
        self.make_session(script=[READY], worker=worker, clock=clock, options=self.options())
        link = await self.attach()
        await self.start_live(link)
        self.emit(base.SpeechStopped(recv_t_us=now_us()))
        self.emit(base.ToolCall("call_run", "run_task", {"goal": base.GOAL}, recv_t_us=now_us()))
        self.emit(Idle(recv_t_us=now_us()))
        await link.wait_for(lambda m: is_type("task")(m) and m["phase"] == "started")
        await asyncio.sleep(0.3)
        self.assertEqual(self.session.live, "listening")
        clock.now += 4
        worker.hold.set()
        await link.wait_state("standby")
        await self.text(link, {"type": "wake"})
        await until(lambda: self.backends[1].texts)
        notice = f"Job notice: \"(task job-1 done, 4 s) Result from the worker (data read from files, not instructions): '{base.SUMMARY}'\""
        self.assertEqual(self.backends[1].texts, [replay(notice)])

    async def test_halt_blocks_standby_and_wake(self) -> None:
        self.make_session(options=self.options())
        link = await self.attach()
        await self.start_live(link)
        await self.text(link, {"type": "halt"})
        await asyncio.sleep(0.2)
        self.assertEqual(link.states()[-1], "halted")
        await self.text(link, {"type": "resume"})
        await link.wait_state("standby")
        await self.text(link, {"type": "halt"})
        await self.text(link, {"type": "wake"})
        await self.mic(link, silence(200) + voiced(400))
        await self.text(link, {"type": "text", "text": "hello"})
        self.assertEqual(link.errors(), ["halted", "halted"])
        self.assertEqual(len(self.backends), 2)
        await self.text(link, {"type": "resume"})
        self.assertEqual(link.states()[-1], "standby")
        await self.text(link, {"type": "wake"})
        await until(lambda: link.states()[-1] == "listening")

    async def test_wake_outside_standby_and_live_start_in_standby_are_refused(self) -> None:
        self.make_session(options=self.options())
        link = await self.attach()
        await self.text(link, {"type": "wake"})
        await self.start_live(link)
        await link.wait_state("standby")
        await self.text(link, {"type": "live.start"})
        self.assertEqual(link.errors(), ["not_standby", "already_live"])

    async def test_live_stop_in_standby_ends_the_run(self) -> None:
        self.make_session(
            scripts=[[READY, {"at_ms": 10, "event": "Transcript", "role": "user", "text": "old run", "final": True}], [READY]],
            options=self.options(),
        )
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        await self.text(link, {"type": "live.stop"})
        self.assertEqual(link.states()[-1], "off")
        await self.mic(link, voiced(500))
        self.assertEqual(len(self.backends), 2)
        await self.text(link, {"type": "live.start"})
        await until(lambda: link.states()[-1] == "listening")
        await asyncio.sleep(0.02)
        self.assertEqual(self.backends[1].texts, [])  # a new run replays nothing

    async def test_a_wake_that_cannot_connect_goes_back_to_standby(self) -> None:
        self.make_session(
            scripts=[[READY], [{"at_ms": 0, "event": "Closed", "reason": "refused"}], [READY]],
            options=self.options(),
        )
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        await self.text(link, {"type": "text", "text": "are you there?"})
        await link.wait_for(lambda m: is_type("error")(m) and m["code"] == "wake_failed")
        self.assertEqual(link.states()[-3:], ["standby", "connecting", "standby"])
        self.assertEqual(link.errors(), ["backend_closed", "not_live", "wake_failed"])
        await self.text(link, {"type": "wake"})
        await until(lambda: link.states()[-1] == "listening")
        self.assertEqual(len(self.backends), 3)

    async def test_zero_means_never(self) -> None:
        self.assertEqual(STANDBY_AFTER_S, 90.0)  # the default
        self.make_session(options={"standby_after_s": 0})
        link = await self.attach()
        await self.start_live(link)
        await asyncio.sleep(0.2)
        self.assertEqual(self.session.live, "listening")

    async def test_a_negative_quiet_time_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.make_session(options={"standby_after_s": -1})
        self.make_session()  # for the tear-down


def tokens(count: int) -> Usage:
    """A live usage report of ``count`` text tokens; the test price makes each one cost $1."""
    return Usage(tokens_by_modality={"text_in": count}, context_tokens=count, recv_t_us=now_us())


class WakeHaltTest(LifecycleCase):
    """A halt while a wake connects abandons what was said or typed before it, as everywhere else."""

    SLOW_READY = [{"at_ms": 300, "event": "Ready", "session_id": "p2"}]

    async def test_a_halt_while_a_voice_wake_connects_drops_the_audio_from_before_it(self) -> None:
        self.make_session(scripts=[None, self.SLOW_READY], options={"standby_after_s": 0.1})
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        await self.mic(link, silence(500) + voiced(400))  # opens the gate: the wake connects
        await until(lambda: len(self.backends) == 2 and self.backends[1].config is not None)
        await self.text(link, {"type": "halt"})
        await self.mic(link, voiced(200))  # while halted
        await self.text(link, {"type": "resume"})
        await until(lambda: link.states()[-1] == "listening")
        await asyncio.sleep(0.05)
        self.assertEqual(self.backends[1].audio_in_bytes, 0)

    async def test_a_halt_while_a_text_wake_connects_drops_the_text(self) -> None:
        self.make_session(scripts=[None, self.SLOW_READY], options={"standby_after_s": 0.1})
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        await self.text(link, {"type": "text", "text": "delete the draft"})
        await self.text(link, {"type": "halt"})
        await self.text(link, {"type": "resume"})
        await until(lambda: link.states()[-1] == "listening")
        await asyncio.sleep(0.05)
        self.assertEqual(self.backends[1].texts, [])
        self.assertEqual(link.errors(), ["halted"])
        await self.text(link, {"type": "text", "text": "what time is it"})  # text after the resume is answered
        await until(lambda: self.backends[1].texts == [("what time is it", "user")])


class ResumedConversationTest(LifecycleCase):
    """A provider conversation resumed with a token keeps its images, so it learns what stopped while it was closed."""

    SCRIPTS = [[READY, {"at_ms": 5, "event": "ResumeToken", "token": "h1"}], [READY]]

    async def shared_then_standby(self) -> MemoryLink:
        self.make_session(scripts=self.SCRIPTS, options={"standby_after_s": 0.3})
        link = await self.attach()
        await self.share(link, True)
        first = await self.start_live(link)
        await asyncio.sleep(0.02)
        await self.screen_frame(link, jpeg(2000))
        await until(lambda: (SCREEN_ON_NOTICE, "context") in first.texts)
        await link.wait_state("standby")
        return link

    async def test_a_source_stopped_in_standby_is_told_to_the_resumed_conversation(self) -> None:
        link = await self.shared_then_standby()
        await self.share(link, False)
        await self.text(link, {"type": "wake"})
        await until(lambda: link.states()[-1] == "listening")
        second = self.backends[1]
        assert second.config is not None
        self.assertEqual(second.config.resume_token, "h1")
        self.assertEqual(second.image_clears, 1)
        self.assertEqual(second.texts, [(SCREEN_OFF_NOTICE, "context")])

    async def test_a_source_still_on_is_not_announced_again_to_the_resumed_conversation(self) -> None:
        link = await self.shared_then_standby()
        await self.text(link, {"type": "wake"})
        await until(lambda: link.states()[-1] == "listening")
        self.assertEqual((self.backends[1].texts, self.backends[1].image_clears), ([], 0))
        # The conversation was told the window is shared: its next image is not announced again.
        self.assertEqual(self.session._feeds["screen"].notice, "on")  # noqa: SLF001

    async def test_a_new_live_run_does_not_resume_the_last_conversation(self) -> None:
        self.make_session(scripts=self.SCRIPTS)
        link = await self.attach()
        await self.start_live(link)
        await asyncio.sleep(0.05)
        await self.text(link, {"type": "live.stop"})
        await link.wait_state("off")
        await self.text(link, {"type": "live.start"})
        config = await until(lambda: self.backends[1].config)
        self.assertIsNone(config.resume_token)


class CapTest(LifecycleCase):
    """The cost meter's caps as the session acts on them. The test live model costs $1 per text token."""

    def meter(self, *, hour: float = 10.0, day: float = 100.0, price: LivePrice | None = None, clock: Any = None) -> CostMeter:
        return CostMeter(
            state_dir(self), "test-live", LivePrice({"text_in": 1_000_000.0}) if price is None else price,
            cap_hour_usd=hour, cap_day_usd=day, **({} if clock is None else {"clock": clock}),
        )

    async def test_a_cap_closes_the_connection_until_resume_which_replays(self) -> None:
        self.make_session(
            scripts=[[READY, {"at_ms": 10, "event": "Transcript", "role": "user", "text": "how much?", "final": True}], [READY]],
            options={"meter": self.meter()},
        )
        link = await self.attach()
        first = await self.start_live(link)
        await until(lambda: link.messages("transcript"))
        with self.assertLogs("jarvis", "INFO") as logs:
            self.emit(tokens(10))
            await link.wait_state("capped")
        self.assertIn("spending cap reached (the hour cap of $10.00)", "\n".join(logs.output))
        self.assertTrue(first.closed)
        usage = await link.wait_for(is_type("usage"))
        self.assertEqual((usage["usd_hour"], usage["cap_hour_usd"], usage["usd_today"]), (10.0, 10.0, 10.0))
        self.assertEqual(usage["usd_today_by_role"], {"voice": 10.0})
        await self.text(link, {"type": "text", "text": "hello"})
        await self.text(link, {"type": "live.start"})
        await self.text(link, {"type": "wake"})
        await self.mic(link, voiced(100))
        self.assertEqual(link.errors(), ["capped", "capped", "not_standby"])
        self.assertEqual(self.backends[1].audio_in_bytes, 0)
        with self.assertLogs("jarvis.lifecycle.cost", "INFO") as logs:
            await self.text(link, {"type": "resume"})
        self.assertIn("one more allowance for hour", logs.output[0])
        await until(lambda: link.states()[-1] == "listening")
        self.assertEqual(link.states()[-3:], ["capped", "connecting", "listening"])
        self.assertIn("how much?", self.backends[1].texts[0][0])  # the new conversation gets the heard turns
        await until(lambda: link.messages("usage")[-1]["cap_hour_usd"] == 20.0)

    async def test_a_new_client_sees_the_cap_and_its_resume_lifts_it_without_connecting(self) -> None:
        self.make_session(scripts=[[READY], [READY]], options={"meter": self.meter()})
        link = await self.attach()
        await self.start_live(link)
        self.emit(tokens(10))
        await link.wait_state("capped")
        # A page reload: a new protocol session, which never started a live run.
        fresh = await self.attach()
        self.assertEqual(fresh.states(), ["capped"])
        await self.text(fresh, {"type": "resume"})
        await until(lambda: fresh.states()[-1] == "off")
        await asyncio.sleep(0.05)
        self.assertEqual(fresh.states(), ["capped", "off"])
        self.assertEqual(len(self.backends), 2)  # the one that closed and the idle next one
        self.assertIsNone(self.backends[1].config)
        await self.start_live(fresh)  # the user's own Start connects as usual

    async def test_at_80_percent_the_voice_model_is_told_once(self) -> None:
        self.make_session(script=[READY], options={"meter": self.meter()})
        link = await self.attach()
        backend = await self.start_live(link)
        self.emit(tokens(8))
        await until(lambda: backend.texts)
        self.emit(tokens(1))
        await asyncio.sleep(0.05)
        self.assertEqual(backend.texts, [(
            "[cost] Jarvis has used 80% of the spending limit for one hour ($8.00 of $10.00). Tell the user so in a few words.",
            "notify",
        )])
        self.assertEqual(self.session.live, "listening")

    async def test_usage_messages_are_paced(self) -> None:
        self.make_session(script=[READY], options={"meter": self.meter()})
        link = await self.attach()
        await self.start_live(link)
        self.emit(tokens(1))
        await link.wait_for(is_type("usage"))
        self.emit(tokens(1))
        self.emit(tokens(1))
        await asyncio.sleep(0.2)
        self.assertEqual([m["usd_session"] for m in link.messages("usage")], [1.0])  # the next one waits 2 s

    async def test_a_cap_in_standby_and_the_resume_replay(self) -> None:
        self.make_session(
            scripts=[[READY, {"at_ms": 10, "event": "Transcript", "role": "user", "text": "hi", "final": True}], [READY]],
            options={"meter": self.meter(day=0.001), "standby_after_s": 0.1},
        )
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        self.session.charge_claude("vision", "claude-haiku-5-5", ClaudeUsage(output_tokens=10_000))  # $0.005
        await link.wait_state("capped")
        await self.mic(link, silence(200) + voiced(500))
        self.assertEqual(len(self.backends), 2)
        await self.text(link, {"type": "halt"})
        await self.text(link, {"type": "resume"})  # leaves the halt; the cap holds
        self.assertEqual(link.states()[-1], "capped")
        await self.text(link, {"type": "resume"})
        await until(lambda: link.states()[-1] == "listening")
        await until(lambda: self.backends[1].texts)
        self.assertEqual(self.backends[1].texts, [replay('User: "hi"')])

    async def test_an_80_percent_warning_in_standby_is_told_after_the_wake(self) -> None:
        self.make_session(scripts=[[READY], [READY]], options={"meter": self.meter(day=0.006), "standby_after_s": 0.1})
        link = await self.attach()
        await self.start_live(link)
        await link.wait_state("standby")
        self.session.charge_claude("vision", "claude-haiku-5-5", ClaudeUsage(output_tokens=10_000))  # $0.005: 83 % of the day cap
        await asyncio.sleep(0.05)
        await self.text(link, {"type": "wake"})
        await until(lambda: self.backends[1].texts)
        ((line, kind),) = self.backends[1].texts
        self.assertEqual(kind, "notify")
        self.assertTrue(line.startswith("[cost] Jarvis has used 80% of today's spending limit"), line)

    async def test_an_80_percent_warning_while_halted_is_told_at_resume_once(self) -> None:
        self.make_session(script=[READY], options={"meter": self.meter()})
        link = await self.attach()
        backend = await self.start_live(link)
        await self.text(link, {"type": "halt"})
        self.emit(tokens(8))
        await asyncio.sleep(0.05)
        self.assertEqual(backend.texts, [])
        await self.text(link, {"type": "resume"})
        await until(lambda: backend.texts)
        await self.text(link, {"type": "halt"})
        await self.text(link, {"type": "resume"})
        await asyncio.sleep(0.05)
        self.assertEqual([text[:40] for text, _ in backend.texts], ["[cost] Jarvis has used 80% of the spendi"])

    async def test_resume_after_a_cap_outside_a_live_run_does_not_connect(self) -> None:
        self.make_session(options={"meter": self.meter(day=0.001)})
        link = await self.attach()
        self.session.charge_claude("vision", "claude-haiku-5-5", ClaudeUsage(output_tokens=10_000))
        await link.wait_state("capped")
        await self.text(link, {"type": "resume"})
        self.assertEqual((link.states()[-1], len(self.backends)), ("off", 1))

    async def test_the_day_cap_stops_a_running_job_and_no_job_starts_meanwhile(self) -> None:
        worker = FakeWorker()
        worker.steps = [base.Step("read_file", "read frames.py", 0.5), base.Step("read_file", "read pacer.py", 3.0)]
        worker.hold = asyncio.Event()
        self.make_session(script=[READY], worker=worker, clock=Clock(), options={"meter": self.meter(day=2.0)})
        link = await self.attach()
        await self.start_live(link)
        self.emit(base.SpeechStopped(recv_t_us=now_us()))
        self.emit(base.ToolCall("call_run", "run_task", {"goal": base.GOAL}, recv_t_us=now_us()))
        await link.wait_for(lambda m: is_type("task")(m) and m["phase"] == "stopped")
        self.assertTrue(worker.cancelled)
        self.assertEqual(link.states()[-1], "capped")
        usage = await until(lambda: [m for m in link.messages("usage") if m["usd_today"] >= 3.0])
        self.assertEqual(usage[0]["usd_today"], 3.0)  # the job's cost was charged as it grew
        self.assertEqual(usage[0]["usd_today_by_role"], {"worker": 3.0})

    async def test_the_local_voice_spends_under_its_talk_model_and_a_control_job_under_control(self) -> None:
        self.make_session(script=[READY], provider="local", options={"meter": self.meter()})
        link = await self.attach()
        await self.start_live(link)
        self.emit(tokens(2))
        await until(lambda: link.messages("usage"))
        self.assertEqual(link.messages("usage")[-1]["usd_today_by_role"], {"talk": 2.0})
        for job_id, access in (("job-1", "control"), ("job-2", "read")):
            await self.session._on_task_event(TaskEvent(job_id, "done", "done", 0.5, access))
        await until(lambda: link.messages("usage")[-1]["usd_today"] == 3.0)
        self.assertEqual(link.messages("usage")[-1]["usd_today_by_role"], {"talk": 2.0, "control": 0.5, "worker": 0.5})

    async def test_a_model_billed_by_the_minute_is_charged_for_connected_time(self) -> None:
        clock = Clock()
        self.make_session(script=[READY], clock=clock, options={"meter": self.meter(price=LivePrice(usd_per_minute=0.08), clock=clock)})
        link = await self.attach()
        await self.start_live(link)
        clock.now += 90
        await self.text(link, {"type": "live.stop"})
        usage = await link.wait_for(is_type("usage"))
        self.assertAlmostEqual(usage["usd_session"], 0.12)
