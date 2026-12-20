"""The echo gate: quiet mic frames are silenced while Jarvis plays; loud speech and anything while silent pass."""

import math
import struct
import unittest

from jarvis.lifecycle.echo_gate import HOLD_S, EchoGate, pcm16_dbfs


def tone(dbfs: float, samples: int = 480) -> bytes:
    """A sine at this RMS level, as little-endian PCM16."""
    amplitude = 32768 * math.sqrt(2) * 10 ** (dbfs / 20)
    return struct.pack(f"<{samples}h", *(round(amplitude * math.sin(i / 7)) for i in range(samples)))


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class EchoGateTest(unittest.TestCase):
    def test_level(self) -> None:
        self.assertAlmostEqual(pcm16_dbfs(tone(-20)), -20, delta=0.2)
        self.assertEqual(pcm16_dbfs(bytes(960)), -120)
        self.assertEqual(pcm16_dbfs(b""), -120)

    def test_quiet_frames_are_dropped_while_playing_and_loud_ones_pass(self) -> None:
        gate = EchoGate(-30, clock=Clock())
        self.assertFalse(gate.passes(tone(-40), playing=True), "echo below the threshold")
        self.assertTrue(gate.passes(tone(-20), playing=True), "barge-in above it")

    def test_everything_passes_when_nothing_plays(self) -> None:
        gate = EchoGate(-30, clock=Clock())
        self.assertTrue(gate.passes(tone(-60), playing=False))
        self.assertTrue(gate.passes(bytes(960), playing=False))

    def test_a_passed_phrase_stays_open_for_the_hold_then_closes(self) -> None:
        clock = Clock()
        gate = EchoGate(-30, clock=clock)
        self.assertTrue(gate.passes(tone(-20), playing=True))
        clock.now += HOLD_S / 2
        self.assertTrue(gate.passes(tone(-40), playing=True), "a quieter syllable of the same phrase")
        clock.now += HOLD_S
        self.assertFalse(gate.passes(tone(-40), playing=True))

    def test_one_log_line_per_playback_stretch(self) -> None:
        gate = EchoGate(-30, clock=Clock())
        gate.passes(tone(-40), playing=True)
        gate.passes(tone(-20), playing=True)
        with self.assertLogs("jarvis.lifecycle.echo_gate", "INFO") as logs:
            gate.passes(tone(-40), playing=False)
            gate.passes(tone(-40), playing=False)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("1 of 2 mic frames dropped", logs.output[0])


if __name__ == "__main__":
    unittest.main()
