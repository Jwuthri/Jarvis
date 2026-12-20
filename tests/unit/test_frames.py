"""Frame pacing and the forward-rate gate, driven by a hand-moved clock."""

import math
import unittest

from jarvis.lifecycle.frames import (
    HEARTBEAT_S,
    PAUSED,
    FrameCounters,
    Pace,
    Pacer,
    RateGate,
    is_jpeg,
)
from jarvis.live.base import Capabilities
from jarvis.live.openai_realtime import CAPS as OPENAI_CAPS


def caps(video: str = "images", max_fps: float = 0.5) -> Capabilities:
    return Capabilities(
        audio_in_rate=24000, audio_out_rate=24000, video=video, max_fps=max_fps,
        async_tools=False, resumption=False, max_connection_s=None, tested=True,
    )


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class PacerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        self.pacer = Pacer(self.clock)

    def fps(self, *, c: Capabilities = OPENAI_CAPS, live: bool = True, screen_on: bool = True, model_speaking: bool = False) -> float:
        return self.pacer.pace(c, live=live, screen_on=screen_on, model_speaking=model_speaking).screen_fps

    def test_openai_ceiling_is_half_an_image_per_second(self) -> None:
        self.assertEqual((OPENAI_CAPS.video, OPENAI_CAPS.max_fps), ("images", 0.5))

    def test_no_frames_unless_live_screen_on_and_vision(self) -> None:
        self.pacer.live_started()
        self.assertEqual(self.fps(live=False), 0)
        self.assertEqual(self.fps(screen_on=False), 0)
        self.assertEqual(self.fps(c=caps(video="none", max_fps=0.5)), 0)
        self.assertEqual(self.fps(c=caps(max_fps=0)), 0)
        self.assertEqual(self.fps(), 0.5)

    def test_paused_pace_keeps_the_heartbeat(self) -> None:
        pace = self.pacer.pace(OPENAI_CAPS, live=False, screen_on=True, model_speaking=False)
        self.assertEqual(pace, PAUSED)
        self.assertEqual(pace.to_json(), {"screen_fps": 0.0, "camera_fps": 0.0, "heartbeat_s": 30.0})
        self.assertEqual(HEARTBEAT_S, 30.0)

    def test_busy_for_4_s_after_live_start_then_idle_rate(self) -> None:
        self.pacer.live_started()
        self.assertEqual(self.fps(), 0.5)
        self.clock.now += 3.99
        self.assertEqual(self.fps(), 0.5)
        self.clock.now += 0.01
        self.assertEqual(self.fps(), 0.33)

    def test_user_speech_is_busy_while_it_lasts_and_2_s_after(self) -> None:
        self.pacer.live_started()
        self.clock.now += 10
        self.assertEqual(self.fps(), 0.33)
        self.pacer.speech_started()
        self.clock.now += 60  # a long utterance stays busy however long it lasts
        self.assertEqual(self.fps(), 0.5)
        self.pacer.speech_stopped()
        self.clock.now += 1.99
        self.assertEqual(self.fps(), 0.5)
        self.clock.now += 0.01
        self.assertEqual(self.fps(), 0.33)

    def test_model_speaking_is_busy(self) -> None:
        self.pacer.live_started()
        self.clock.now += 10
        self.assertEqual(self.fps(model_speaking=True), 0.5)
        self.assertEqual(self.fps(model_speaking=False), 0.33)

    def test_idle_rate_never_exceeds_the_ceiling(self) -> None:
        self.pacer.live_started()
        self.clock.now += 10
        self.assertEqual(self.fps(c=caps(max_fps=0.2)), 0.2)
        self.assertEqual(self.fps(c=caps(video="frames", max_fps=1.0)), 0.33)
        self.assertEqual(self.fps(c=caps(video="frames", max_fps=1.0), model_speaking=True), 1.0)

    def test_the_camera_alone_gets_the_whole_rate(self) -> None:
        self.pacer.live_started()
        pace = self.pacer.pace(OPENAI_CAPS, live=True, screen_on=False, camera_on=True, model_speaking=False)
        self.assertEqual((pace.screen_fps, pace.camera_fps), (0.0, 0.5))
        self.clock.now += 10
        pace = self.pacer.pace(OPENAI_CAPS, live=True, screen_on=False, camera_on=True, model_speaking=False)
        self.assertEqual((pace.screen_fps, pace.camera_fps), (0.0, 0.33))

    def test_screen_and_camera_share_the_rate_two_thirds_and_one_third(self) -> None:
        self.pacer.live_started()
        busy = self.pacer.pace(caps(max_fps=3.0), live=True, screen_on=True, camera_on=True, model_speaking=False)
        self.assertAlmostEqual(busy.screen_fps, 2.0)
        self.assertAlmostEqual(busy.camera_fps, 1.0)
        self.assertLessEqual(busy.screen_fps + busy.camera_fps, 3.0)
        self.clock.now += 10
        idle = self.pacer.pace(OPENAI_CAPS, live=True, screen_on=True, camera_on=True, model_speaking=False)
        self.assertAlmostEqual(idle.screen_fps, 0.22)
        self.assertAlmostEqual(idle.camera_fps, 0.11)
        self.assertLessEqual(idle.screen_fps + idle.camera_fps, 0.33)

    def test_no_camera_frames_when_not_live_or_without_vision(self) -> None:
        self.pacer.live_started()
        for c, live in ((OPENAI_CAPS, False), (caps(video="none"), True), (caps(max_fps=0), True)):
            with self.subTest(video=c.video, max_fps=c.max_fps, live=live):
                self.assertEqual(self.pacer.pace(c, live=live, screen_on=True, camera_on=True, model_speaking=True), PAUSED)

    def test_busy_ends_in(self) -> None:
        self.assertIsNone(self.pacer.busy_ends_in(model_speaking=False))  # never live: not busy
        self.pacer.live_started()
        self.assertEqual(self.pacer.busy_ends_in(model_speaking=False), 4.0)
        self.assertIsNone(self.pacer.busy_ends_in(model_speaking=True))  # ends with an event, not by time
        self.clock.now += 1
        self.pacer.speech_started()
        self.assertIsNone(self.pacer.busy_ends_in(model_speaking=False))
        self.pacer.speech_stopped()
        self.assertEqual(self.pacer.busy_ends_in(model_speaking=False), 3.0)  # the later of the two windows
        self.clock.now += 2.5
        self.pacer.speech_started()
        self.pacer.speech_stopped()
        self.assertEqual(self.pacer.busy_ends_in(model_speaking=False), 2.0)
        self.clock.now += 2
        self.assertIsNone(self.pacer.busy_ends_in(model_speaking=False))

    def test_live_start_forgets_speech_of_an_earlier_run(self) -> None:
        self.pacer.live_started()
        self.pacer.speech_started()  # the run ended before SpeechStopped came
        self.clock.now += 100
        self.pacer.live_started()
        self.clock.now += 4
        self.assertEqual(self.fps(), 0.33)

    def test_reset_forgets_everything(self) -> None:
        self.pacer.live_started()
        self.pacer.speech_started()
        self.pacer.reset()
        self.assertEqual(self.fps(), 0.33)
        self.assertIsNone(self.pacer.busy_ends_in(model_speaking=False))

    def test_custom_windows(self) -> None:
        pacer = Pacer(self.clock, speech_busy_s=0.5, start_busy_s=1.0, idle_fps=0.1, heartbeat_s=5)
        pacer.live_started()
        self.assertEqual(pacer.pace(OPENAI_CAPS, live=True, screen_on=True, model_speaking=False), Pace(0.5, 0.0, 5))
        self.clock.now += 1
        self.assertEqual(pacer.pace(OPENAI_CAPS, live=True, screen_on=True, model_speaking=False), Pace(0.1, 0.0, 5))


class RateGateTest(unittest.TestCase):
    def test_one_item_per_interval(self) -> None:
        clock = Clock()
        gate = RateGate(clock)
        self.assertEqual(gate.wait_s(0.5), 0)
        gate.passed()
        self.assertEqual(gate.wait_s(0.5), 2.0)
        clock.now += 1.5
        self.assertAlmostEqual(gate.wait_s(0.5), 0.5)
        clock.now += 0.5
        self.assertEqual(gate.wait_s(0.5), 0)
        gate.passed()
        clock.now += 1.0
        self.assertEqual(gate.wait_s(1.0), 0)  # the interval follows the fps asked for now

    def test_zero_fps_lets_nothing_through(self) -> None:
        gate = RateGate(Clock())
        self.assertEqual(gate.wait_s(0), math.inf)


class FrameCountersTest(unittest.TestCase):
    def test_summary_has_counts_and_sizes_only(self) -> None:
        counters = FrameCounters()
        counters.frame(5000)
        counters.frame(7000)
        counters.forward(5000)
        counters.drop("not_jpeg")
        counters.drop("halted")
        counters.drop("halted")
        self.assertEqual(
            counters.summary(),
            {"frames": 2, "forwarded": 1, "bytes_forwarded": 5000, "largest_bytes": 7000, "dropped": {"halted": 2, "not_jpeg": 1}},
        )


class JpegTest(unittest.TestCase):
    def test_magic(self) -> None:
        self.assertTrue(is_jpeg(b"\xff\xd8\xff\xe0rest"))
        self.assertFalse(is_jpeg(b"\x89PNG\r\n\x1a\n"))
        self.assertFalse(is_jpeg(b"\xff\xd8"))
        self.assertFalse(is_jpeg(b""))


if __name__ == "__main__":
    unittest.main()
