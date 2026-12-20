"""The voice wake: the energy gate on mic audio in standby and the audio window kept for the new connection."""

import math
import struct
import unittest

from jarvis.lifecycle.wake import (
    MIN_SPEECH_DBFS,
    SILENCE_DBFS,
    EnergyGate,
    PcmWindow,
    level_dbfs,
    pcm_bytes,
)

RATE = 24000
CHUNK_MS = 20


def tone(ms: int, dbfs: float, hz: float = 300.0) -> bytes:
    """A sine tone whose RMS level is ``dbfs``."""
    amplitude = 32768 * 10 ** (dbfs / 20) * math.sqrt(2)
    n = RATE * ms // 1000
    step = 2 * math.pi * hz / RATE
    return struct.pack(f"<{n}h", *(int(amplitude * math.sin(step * i)) for i in range(n)))


def chunks(pcm: bytes) -> list[bytes]:
    size = 2 * RATE * CHUNK_MS // 1000
    return [pcm[i : i + size] for i in range(0, len(pcm), size)]


def opened_at(gate: EnergyGate, pcm: bytes) -> int | None:
    """The time in ms at the end of the chunk that opened the gate, or None."""
    for index, chunk in enumerate(chunks(pcm)):
        if gate.feed(chunk):
            return (index + 1) * CHUNK_MS
    return None


class LevelTest(unittest.TestCase):
    def test_levels(self) -> None:
        self.assertEqual(level_dbfs(b""), SILENCE_DBFS)
        self.assertEqual(level_dbfs(bytes(960)), SILENCE_DBFS)
        self.assertAlmostEqual(level_dbfs(tone(100, -20.0)), -20.0, delta=0.1)
        self.assertAlmostEqual(level_dbfs(tone(100, -45.0)), -45.0, delta=0.2)

    def test_pcm_bytes(self) -> None:
        self.assertEqual(pcm_bytes(24000, 2.0), 96000)
        self.assertEqual(pcm_bytes(16000, 0.5), 16000)


class EnergyGateTest(unittest.TestCase):
    def quiet(self, ms: int) -> bytes:
        return tone(ms, -65.0, hz=50.0)

    def test_silence_and_room_noise_never_open_it(self) -> None:
        gate = EnergyGate(RATE)
        self.assertIsNone(opened_at(gate, bytes(2 * RATE * 5)))
        self.assertIsNone(opened_at(gate, self.quiet(5000)))

    def test_300_ms_of_speech_opens_it(self) -> None:
        gate = EnergyGate(RATE)
        self.assertIsNone(opened_at(gate, self.quiet(1000)))
        self.assertEqual(opened_at(gate, tone(600, -25.0)), 300)

    def test_280_ms_of_speech_does_not(self) -> None:
        gate = EnergyGate(RATE)
        opened_at(gate, self.quiet(1000))
        self.assertIsNone(opened_at(gate, tone(280, -25.0) + self.quiet(2000)))

    def test_speech_with_short_pauses_counts_within_500_ms(self) -> None:
        gate = EnergyGate(RATE)
        opened_at(gate, self.quiet(1000))
        speech = tone(100, -25.0)
        self.assertEqual(opened_at(gate, speech + self.quiet(100) + speech + self.quiet(100) + speech), 500)

    def test_loud_parts_further_apart_than_500_ms_do_not_add_up(self) -> None:
        gate = EnergyGate(RATE)
        opened_at(gate, self.quiet(1000))
        speech = tone(160, -25.0)
        self.assertIsNone(opened_at(gate, speech + self.quiet(400) + speech + self.quiet(400) + speech + self.quiet(400)))

    def test_a_level_below_the_speech_minimum_never_counts(self) -> None:
        gate = EnergyGate(RATE)
        opened_at(gate, bytes(2 * RATE))  # the floor goes down to digital silence
        self.assertIsNone(opened_at(gate, tone(1000, MIN_SPEECH_DBFS - 5)))

    def test_the_floor_follows_steady_noise(self) -> None:
        gate = EnergyGate(RATE)
        opened_at(gate, self.quiet(500))
        floor = gate.floor_dbfs
        assert floor is not None
        self.assertAlmostEqual(floor, -65.0, delta=0.5)
        # A fan that is 8 dB louder (under the 10 dB margin) is no speech, and the floor rises to it.
        self.assertIsNone(opened_at(gate, tone(10_000, -57.0, hz=50.0)))
        self.assertAlmostEqual(gate.floor_dbfs, -57.0, delta=0.5)
        # The floor drops at once to a quieter level.
        opened_at(gate, self.quiet(20))
        self.assertAlmostEqual(gate.floor_dbfs, -65.0, delta=0.5)

    def test_it_starts_over_after_opening(self) -> None:
        gate = EnergyGate(RATE)
        opened_at(gate, self.quiet(1000))
        self.assertEqual(opened_at(gate, tone(300, -25.0)), 300)
        self.assertIsNone(opened_at(gate, tone(20, -25.0)))

    def test_bad_settings_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            EnergyGate(0)
        with self.assertRaises(ValueError):
            EnergyGate(RATE, speech_ms=600, window_ms=500)
        with self.assertRaises(ValueError):
            EnergyGate(RATE, floor_rise_s=0)


class PcmWindowTest(unittest.TestCase):
    def test_keeps_the_newest_chunks_that_fit(self) -> None:
        window = PcmWindow(10)
        for chunk in (b"aaaa", b"bbbb", b"cccc"):
            window.append(chunk)
        self.assertEqual(window.size, 8)
        self.assertEqual([window.popleft(), window.popleft()], [b"bbbb", b"cccc"])
        self.assertFalse(window)

    def test_resized_copies_the_newest_audio(self) -> None:
        window = PcmWindow(12)
        for chunk in (b"aaaa", b"bbbb", b"cccc"):
            window.append(chunk)
        bigger = window.resized(100)
        bigger.append(b"dddd")
        self.assertEqual(bigger.size, 16)
        smaller = window.resized(4)
        self.assertEqual(smaller.popleft(), b"cccc")
        self.assertEqual(window.size, 12)  # the original is unchanged

    def test_size_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            PcmWindow(0)


if __name__ == "__main__":
    unittest.main()
