"""The brain's echo canceller (WebRTC AEC3): it removes played audio from the mic and keeps a voice over it."""

import math
import random
import unittest
from array import array

from jarvis.lifecycle import aec
from jarvis.lifecycle.echo_guard import pcm16_dbfs

RATE = 24000
BLOCK = 480  # 20 ms, as the client sends


def _speechlike(seconds: float, seed: int) -> array:
    """Noise shaped by a syllable-rate envelope, like speech to a canceller."""
    rnd = random.Random(seed)
    out, smooth = array("h"), 0.0
    for n in range(int(seconds * RATE)):
        smooth = 0.6 * smooth + 0.4 * rnd.uniform(-1, 1)
        envelope = 0.5 + 0.5 * math.sin(2 * math.pi * 4 * n / RATE)
        out.append(int(8000 * envelope * smooth))
    return out


def _echo(ref: array, delay_s: float, gain: float) -> array:
    d = int(delay_s * RATE)
    return array("h", (int(gain * ref[n - d]) if n >= d else 0 for n in range(len(ref))))


def _run(canceller: aec.EchoCanceller, ref: array, mic: array) -> array:
    out = array("h")
    for i in range(0, len(mic) - BLOCK + 1, BLOCK):
        canceller.played(ref[i : i + BLOCK].tobytes())
        out.frombytes(canceller.mic(mic[i : i + BLOCK].tobytes()))
    return out


@unittest.skipUnless(aec.available(), "livekit is not installed")
class EchoCancellerTest(unittest.TestCase):
    def test_echo_is_removed_and_a_voice_over_it_is_kept(self):
        ref = _speechlike(8.0, seed=1)
        echo = _echo(ref, delay_s=0.12, gain=0.5)
        voice = _speechlike(2.0, seed=2)
        mic = array("h", echo)
        start = int(6.0 * RATE)  # the user talks over the last 2 s
        for n, s in enumerate(voice):
            mic[start + n] = max(-32768, min(32767, mic[start + n] + s))

        out = _run(aec.EchoCanceller(in_rate=RATE, out_rate=RATE), ref, mic)

        echo_only = slice(int(3.0 * RATE), int(6.0 * RATE))  # after convergence, before the voice
        before = pcm16_dbfs(mic[echo_only].tobytes())
        after = pcm16_dbfs(out[echo_only].tobytes())
        self.assertGreaterEqual(before - after, 25, (before, after))
        talk = slice(start, start + len(voice))
        self.assertGreaterEqual(pcm16_dbfs(out[talk].tobytes()), pcm16_dbfs(voice.tobytes()) - 10)

    def test_mic_comes_out_in_whole_blocks(self):
        canceller = aec.EchoCanceller(in_rate=RATE, out_rate=RATE)
        self.assertEqual(canceller.mic(bytes(300)), b"")  # less than 10 ms waits
        self.assertEqual(len(canceller.mic(bytes(300))), 480)  # 10 ms at 24 kHz
