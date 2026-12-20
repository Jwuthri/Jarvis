"""The echo guard: Jarvis's own voice from the loudspeakers is held back, the user's voice gets through.

Most tests play a simulated room: speech-like reply audio leaves the speakers, comes back into the mic as a delayed,
quieter copy with a short decaying tail over a noise floor, and an independent user voice may join. The clock is
fake and the noise comes from a seeded random generator, so every run is the same.
"""

import math
import random
import struct
import unittest
from collections.abc import Callable

from jarvis.lifecycle.echo_guard import (
    DEFAULT_ECHO_GUARD,
    ECHO_GUARD_MODES,
    OWN_VOICE_RISE_DB,
    RISE_DB,
    SILENT_DBFS,
    SPEECH_LOOKBACK_S,
    TAIL_S,
    EchoGuard,
    has_words,
    own_words,
    pcm16_dbfs,
)

RATE = 16000
FRAME = 320  # mic samples in 20 ms
FRAME_S = FRAME / RATE
NOISE_DBFS = -65.0
# The room: delay of each reflection after the direct echo (s) and its relative gain.
REFLECTIONS = ((0.0, 1.0), (0.012, 0.6), (0.027, 0.4), (0.045, 0.25), (0.07, 0.15), (0.1, 0.08))
REFLECTIONS_RMS = math.sqrt(sum(gain * gain for _, gain in REFLECTIONS))


def amplitude(dbfs: float) -> float:
    return 32768 * 10 ** (dbfs / 20)


def pack(samples: list[float]) -> bytes:
    return struct.pack(f"<{len(samples)}h", *(max(-32768, min(32767, round(s))) for s in samples))


def tone(dbfs: float, seconds: float = FRAME_S) -> bytes:
    """A sine at this RMS level, as little-endian PCM16."""
    peak = amplitude(dbfs) * math.sqrt(2)
    return pack([peak * math.sin(i / 7) for i in range(round(seconds * RATE))])


def speech(rnd: random.Random, seconds: float, dbfs: float, *, sentences: bool = True) -> list[float]:
    """Speech-like audio: syllables of noise 120-300 ms long at about ``dbfs`` (each within 4 dB) with short gaps
    between them and, with ``sentences``, now and then the pause between two sentences."""
    total = round(seconds * RATE)
    out: list[float] = []
    while len(out) < total:
        sigma = amplitude(dbfs + rnd.uniform(-4, 4))
        out.extend(rnd.gauss(0, sigma) for _ in range(round(rnd.uniform(0.12, 0.3) * RATE)))
        gap = rnd.uniform(0.5, 0.9) if sentences and rnd.random() < 0.15 else rnd.uniform(0.04, 0.25)
        out.extend([0.0] * round(gap * RATE))
    return out[:total]


class Clock:
    def __init__(self) -> None:
        self.now = -1.0

    def __call__(self) -> float:
        return self.now


class Room:
    """Speakers, a room and a mic, driven frame by frame against one guard.

    ``echo_db``: level of the echo in the mic relative to the audio played. ``delay``: from the speakers to the
    mic frame. ``late``: how much later than ``starts_at`` the speakers really start a reply. ``listen``: what the
    caller passes to ``EchoGuard.passes``.
    """

    def __init__(self, guard_mode: str = "auto", *, seconds: float, echo_db: float, delay: float = 0.2,
                 late: float = 0.0, seed: int = 7, listen: bool = False) -> None:
        self.rnd = random.Random(seed)
        self.clock = Clock()
        self.guard = EchoGuard(guard_mode, rate=RATE, clock=self.clock)
        self.total = round(seconds * RATE)
        self.echo = [0.0] * self.total  # the echo of everything played, at gain 1 before echo_gain
        self.voice = [0.0] * self.total
        self.echo_gains: list[tuple[float, float]] = [(-math.inf, 10 ** (echo_db / 20) / REFLECTIONS_RMS)]
        self.delay = delay
        self.late = late
        self.events: list[tuple[float, int, Callable[[], None]]] = []
        # (clock time at the end of each mic frame, passed, its reference level)
        self.results: list[tuple[float, bool, float]] = []
        self.reported = -math.inf  # the time of the last end report
        self.listen = listen
        self.frame = 0

    def at(self, time: float, action: Callable[[], None]) -> None:
        self.events.append((time, len(self.events), action))

    def reply(self, response: int, starts_at: float, seconds: float, dbfs: float = -20.0, *,
              stall: float = 0.0, cut_at: float | None = None, report: bool = True,
              gap: tuple[float, float] | None = None, latency: float = 0.0, audio: list[float] | None = None) -> None:
        """A reply: begun 0.3 s ahead, its audio sent in bursts about a second ahead of real time, played
        ``late + stall`` after ``starts_at``, and reported as played 30 ms after it really ended (or cut at
        ``cut_at``). ``gap`` (at, seconds): the audio from ``at`` s on reaches the guard ``seconds`` late, just when
        it plays, and the speakers are silent for that long. ``latency``: output latency sent with the report.
        ``audio``: the reply's samples instead of ``seconds`` of speech."""
        if audio is None:
            audio = speech(self.rnd, seconds, dbfs)
        begin = starts_at - 0.3
        self.at(begin, lambda: self.guard.playback_begin(response, starts_at))
        split, late = (len(audio), 0.0) if gap is None else (round(gap[0] * RATE), gap[1])
        self._send(response, pack(audio[:split]), starts_at, begin)
        if split < len(audio):
            self._send(response, pack(audio[split:]), starts_at + split / RATE + late, starts_at + split / RATE + late)
            audio = audio[:split] + [0.0] * round(late * RATE) + audio[split:]
        start = round((starts_at + self.late + stall) * RATE)
        played = len(audio) if cut_at is None else max(0, round(cut_at * RATE) - start)
        self._play(audio[:played], start)
        if cut_at is None and not report:
            return
        reported = cut_at if cut_at is not None else (start + played) / RATE + 0.03
        self.at(reported, lambda: self.guard.playback_end(response, latency))
        self.reported = max(self.reported, reported)

    def _send(self, response: int, pcm: bytes, plays_at: float, earliest: float) -> None:
        """Sends ``pcm``, which plays from ``plays_at``, in bursts up to a second ahead, never before ``earliest``."""
        offset = 0
        while offset < len(pcm):
            size = self.rnd.randrange(3001, 19001, 2)  # 0.1 to 0.6 s, not a whole number of frames
            chunk = pcm[offset : offset + size]
            due = max(earliest, plays_at + offset / 2 / RATE - 1.0)
            self.at(due, lambda chunk=chunk: self.guard.playback_audio(response, chunk))
            offset += size

    def _play(self, audio: list[float], start: int) -> None:
        for offset, gain in REFLECTIONS:
            shift = start + round((self.delay + offset) * RATE)
            for i, sample in enumerate(audio):
                if 0 <= shift + i < self.total:
                    self.echo[shift + i] += gain * sample

    def user(self, start: float, seconds: float, dbfs: float) -> None:
        """The user says one phrase into the mic from ``start`` for ``seconds`` at about ``dbfs``."""
        first = round(start * RATE)
        for i, sample in enumerate(speech(self.rnd, seconds, dbfs, sentences=False)):
            if first + i < self.total:
                self.voice[first + i] += sample

    def click(self, at: float, dbfs: float) -> None:
        """One loud 20 ms click in the mic at time ``at``, a key press or a knock."""
        first = round(at * RATE)
        for i in range(FRAME):
            self.voice[first + i] += self.rnd.gauss(0, amplitude(dbfs))

    def louder(self, at: float, db: float) -> None:
        """The playback volume goes up by ``db`` at time ``at``."""
        self.echo_gains.append((at, self.echo_gains[-1][1] * 10 ** (db / 20)))

    def run(self, until: float, on_frame: Callable[[float, bool], None] | None = None) -> None:
        noise = amplitude(NOISE_DBFS)
        while (self.frame + 1) * FRAME_S <= until + 1e-9:
            end = (self.frame + 1) * FRAME_S
            self.events.sort()
            while self.events and self.events[0][0] <= end:
                time, _, action = self.events.pop(0)
                self.clock.now = max(self.clock.now, time)
                action()
            gain = [g for since, g in self.echo_gains if since <= end][-1]
            first = self.frame * FRAME
            samples = [gain * self.echo[n] + self.voice[n] + self.rnd.gauss(0, noise) for n in range(first, first + FRAME)]
            self.clock.now = end
            passed = self.guard.passes(pack(samples), listen=self.listen)
            self.results.append((end, passed, self.guard.stats.reference_dbfs))
            if on_frame is not None:
                on_frame(end, passed)
            self.frame += 1

    def passed(self, start: float = -math.inf, end: float = math.inf) -> list[float]:
        """End times of the mic frames that passed between ``start`` and ``end``."""
        return [time for time, passed, _ in self.results if passed and start < time <= end]

    def passed_while_active(self, start: float = -math.inf, end: float = math.inf) -> list[float]:
        """End times of the mic frames that passed between ``start`` and ``end`` while the guard was active."""
        return [time for time, passed, reference in self.results if passed and reference > SILENT_DBFS and start < time <= end]

    def frames(self, start: float = -math.inf, end: float = math.inf) -> list[float]:
        """End times of all mic frames between ``start`` and ``end``."""
        return [time for time, _, _ in self.results if start < time <= end]

    def quiet_from(self) -> float:
        """The end of the first mic frame after the last end report that found the guard no longer active."""
        return next((time for time, _, reference in self.results if time > self.reported and reference == SILENT_DBFS), math.inf)

    def echo_until(self, dbfs: float) -> float:
        """The time after which the echo in the mic stays below ``dbfs`` (sample peaks)."""
        gain = self.echo_gains[-1][1]
        loud = amplitude(dbfs)
        last = max((n for n in range(self.total) if abs(gain * self.echo[n]) > loud), default=0)
        return last / RATE

    def stretches(self, start: float = -math.inf, end: float = math.inf) -> list[tuple[float, float]]:
        """Runs of frames that passed, as (first, last) end times."""
        runs: list[tuple[float, float]] = []
        for time, passed, _ in self.results:
            if not passed or not start < time <= end:
                continue
            if runs and abs(time - runs[-1][1] - FRAME_S) < 1e-6:
                runs[-1] = (runs[-1][0], time)
            else:
                runs.append((time, time))
        return runs


class LevelTest(unittest.TestCase):
    def test_level(self) -> None:
        self.assertAlmostEqual(pcm16_dbfs(tone(-20)), -20, delta=0.2)
        self.assertEqual(pcm16_dbfs(bytes(960)), SILENT_DBFS)
        self.assertEqual(pcm16_dbfs(b""), SILENT_DBFS)


class EchoOnlyTest(unittest.TestCase):
    def test_echo_six_db_below_from_a_cold_start_never_passes(self) -> None:
        room = Room(seconds=21, echo_db=-6)
        room.reply(1, starts_at=0.3, seconds=20)
        for at in (3.1, 8.7, 15.3):
            room.click(at, -10)  # one loud frame alone does not open the gate
        room.run(21)
        self.assertEqual(room.passed_while_active(), [])
        self.assertGreater(room.guard.stats.held, 990)

    def test_echo_louder_than_the_playing_audio_never_passes(self) -> None:
        room = Room(seconds=11, echo_db=9)
        room.reply(1, starts_at=0.3, seconds=10)
        room.run(11)
        self.assertEqual(room.passed_while_active(), [])
        self.assertGreater(room.guard.stats.echo_level_db, 3)

    def test_short_long_and_late_echo_never_passes(self) -> None:
        # The last case: the speakers start 120 ms before starts_at said, and the echo comes back fast.
        for delay, late in ((0.06, 0.0), (0.4, 0.0), (0.2, 0.15), (0.03, -0.12)):
            with self.subTest(delay=delay, late=late):
                room = Room(seconds=11, echo_db=-6, delay=delay, late=late, seed=11)
                room.reply(1, starts_at=0.3, seconds=10)
                room.run(11)
                self.assertEqual(room.passed_while_active(), [])

    def test_a_stalled_reply_without_an_end_report_still_holds_its_echo_back(self) -> None:
        # The timeline of the reply ends at 4.3 s, but the client plays it 1.5 s late and never reports the end.
        room = Room(seconds=8, echo_db=-12)
        room.reply(1, starts_at=0.3, seconds=4, stall=1.5, report=False)
        room.run(8)
        self.assertEqual(room.passed(), [])
        self.assertGreater(room.guard.stats.reference_dbfs, -30, "the last window of the reply is the reference")
        room.guard.playback_end(1)
        room.clock.now += 1.0
        self.assertTrue(room.guard.passes(tone(-50)))
        self.assertEqual(room.guard.stats.reference_dbfs, SILENT_DBFS)

    def test_audio_that_reaches_the_guard_late_counts_from_when_it_plays(self) -> None:
        # The provider stalls for 1 s after 3 s of speech: the speakers fall silent, then play the rest 1 s later.
        # Placed where it would have played without the stall, the pause after the next 2 s of speech would be
        # the reference while that speech plays.
        room = Room(seconds=12, echo_db=-6)
        pause = [0.0] * round(1.5 * RATE)
        audio = speech(room.rnd, 3.0, -20) + speech(room.rnd, 2.0, -20, sentences=False) + pause + speech(room.rnd, 2.0, -20, sentences=False)
        room.reply(1, starts_at=0.3, seconds=0, gap=(3.0, 1.0), audio=audio)
        room.run(12)
        self.assertEqual(room.passed_while_active(), [])

    def test_the_echo_of_the_last_words_is_held_back_with_a_slow_output(self) -> None:
        # The echo comes back 0.25 s and 0.3 s after the speakers play, so it goes on after the end report.
        for delay in (0.25, 0.3):
            with self.subTest(delay=delay):
                room = Room(seconds=9, echo_db=-10, delay=delay, seed=5)
                room.reply(1, starts_at=0.3, seconds=7)
                room.run(9)
                self.assertEqual(room.passed_while_active(), [])
                self.assertGreaterEqual(room.quiet_from(), room.echo_until(-50), "the guard is active until the echo died out")

    def test_the_output_latency_of_the_client_lengthens_the_tail(self) -> None:
        # The client reports the end when its player is done; its audio output still plays for 0.3 s after that.
        room = Room(seconds=9, echo_db=-10, delay=0.45, seed=5)
        room.reply(1, starts_at=0.3, seconds=7, latency=0.3)
        room.run(9)
        self.assertEqual(room.passed_while_active(), [])
        self.assertGreaterEqual(room.quiet_from(), room.echo_until(-50))


class UserVoiceTest(unittest.TestCase):
    def test_with_a_good_canceller_a_normal_voice_gets_through_quickly_and_stays_through(self) -> None:
        room = Room(seconds=14, echo_db=-30)
        room.reply(1, starts_at=0.3, seconds=13.5)
        room.user(10.5, 2.0, -28)
        room.run(14)
        self.assertEqual(room.passed(end=10.5), [], "the echo alone")
        through = room.passed(10.5, 12.5)
        self.assertTrue(through, "the voice")
        self.assertLessEqual(through[0] - 10.5, 0.2)
        self.assertEqual(room.stretches(10.5, 12.5), [(through[0], through[-1])], "one unbroken stretch")
        self.assertGreaterEqual(through[-1], 12.3)

    def test_a_fresh_guard_knows_the_echo_level_within_two_seconds(self) -> None:
        room = Room(seconds=5, echo_db=-30)
        room.reply(1, starts_at=0.3, seconds=4.5)
        room.user(2.3, 1.5, -28)
        room.run(5)
        self.assertEqual(room.passed(end=2.3), [], "the echo alone")
        through = room.passed(2.3, 3.8)
        self.assertTrue(through, "the voice")
        self.assertLessEqual(through[0] - 2.3, 0.2)

    def test_a_voice_in_the_first_words_of_a_fresh_guard_holds_the_next_phrase_back_only_briefly(self) -> None:
        # The user talks over the first 1.5 s of Jarvis's first reply, 14 dB louder than the echo. The guard does
        # not know the echo yet and holds the voice back, so it is in the frames of the first estimate.
        room = Room(seconds=7, echo_db=-20)
        room.reply(1, starts_at=0.3, seconds=6.5)
        room.user(0.6, 1.5, -26)
        room.user(5.0, 1.0, -26)
        room.run(7)
        self.assertLess(room.guard.stats.echo_level_db, -20 + 3, "learned from the blocks without the voice")
        through = room.passed(5.0, 6.0)
        self.assertTrue(through, "the next phrase")
        self.assertLessEqual(through[0] - 5.0, 0.2)

    def test_the_start_of_each_phrase_does_not_teach_the_guard_that_echo_is_louder(self) -> None:
        room = Room(seconds=26, echo_db=-30)
        room.reply(1, starts_at=0.3, seconds=25.5)
        room.run(10.0)
        learned = room.guard.stats.echo_level_db
        for i in range(10):
            room.user(10.5 + 1.2 * i, 0.4, -28)
        room.run(23.0)
        self.assertEqual(len(room.stretches(10.0)), 10, "every phrase gets through")
        self.assertLessEqual(room.guard.stats.echo_level_db, learned + 1.0)

    def test_talking_over_jarvis_raises_the_bar_by_little_and_the_voice_still_gets_through(self) -> None:
        # In the second reply the user talks for 12 s at a level that the guard holds back now and then.
        room = Room(seconds=26, echo_db=-20, seed=2)
        room.reply(1, starts_at=0.3, seconds=10)
        room.reply(2, starts_at=11.5, seconds=14)
        room.run(11.4)
        learned = room.guard.stats.echo_level_db
        for i in range(6):
            room.user(12.5 + 2.0 * i, 1.6, -33)
        room.run(25.0)
        self.assertLessEqual(room.guard.stats.echo_level_db, learned + RISE_DB + 0.01)
        self.assertTrue(room.passed(22.5, 24.1), "the last phrase still gets through")

    def test_with_a_bad_canceller_a_normal_voice_is_held_back_and_a_loud_one_gets_through(self) -> None:
        for voice_dbfs, gets_through in ((-28, False), (-12, True)):
            with self.subTest(voice_dbfs=voice_dbfs):
                room = Room(seconds=13, echo_db=-6, seed=3)
                room.reply(1, starts_at=0.3, seconds=12.5)
                room.user(10.5, 1.5, voice_dbfs)
                room.run(13)
                self.assertEqual(room.passed(end=10.5), [])
                through = room.passed(10.5)
                if gets_through:
                    self.assertTrue(through)
                    self.assertLessEqual(through[0] - 10.5, 0.2)
                else:
                    self.assertEqual(through, [], "a voice no louder than the echo is the documented limit")

    def test_after_the_reply_a_voice_louder_than_the_fading_echo_passes_and_then_any_voice(self) -> None:
        for voice_dbfs in (-40, -18):
            with self.subTest(voice_dbfs=voice_dbfs):
                room = Room(seconds=7, echo_db=-12)
                room.reply(1, starts_at=0.3, seconds=5)  # played until 5.3 s, reported at 5.33 s
                room.user(5.33 + 0.3, 1.0, voice_dbfs)
                room.run(7)
                self.assertEqual(room.passed(end=5.63), [], "the echo after the end report")
                quiet = room.quiet_from()
                self.assertLess(quiet, 5.33 + 0.7)
                self.assertEqual(room.passed(quiet, 6.63), room.frames(quiet, 6.63))
                if voice_dbfs == -18:
                    self.assertLessEqual(room.passed(5.63)[0] - 5.63, 0.15, "louder than the fading echo")

    def echo_turned_up(self, db: float, seed: int = 7) -> tuple[Room, list[float]]:
        """The playback volume goes up by ``db`` between replies; each time the echo gets through, the provider
        hears speech start 0.3 s later and its transcript is Jarvis's own words a second later. Returns the room
        and the times of the reports."""
        room = Room(seconds=22, echo_db=-30, seed=seed)
        room.reply(1, starts_at=0.3, seconds=6)
        room.louder(7.0, db)
        for response, start in ((2, 7.5), (3, 11.5), (4, 15.5)):
            room.reply(response, starts_at=start, seconds=3.5)
        told: list[float] = []
        waiting: list[float] = []  # a turn whose transcript is still to come

        def on_frame(time: float, passed: bool) -> None:
            if passed and room.results[-1][2] > SILENT_DBFS and not waiting:
                waiting.append(time)
                openings: list[int | None] = []
                room.at(time + 0.3, lambda: openings.append(room.guard.speech_started()))

                def transcript() -> None:
                    waiting.clear()
                    if openings[0] is not None:
                        room.guard.heard_own_voice(openings[0])
                        told.append(room.clock.now)

                room.at(time + 1.3, transcript)

        room.run(7.0)
        self.assertEqual(room.passed_while_active(), [])
        room.run(22, on_frame)
        return room, told

    def test_echo_turned_up_between_replies_gets_through_once_and_never_after_the_transcript_says_so(self) -> None:
        room, told = self.echo_turned_up(12)
        self.assertEqual(len(told), 1, "echo 12 dB louder gets through once")
        self.assertEqual(len(room.stretches(7.5, told[0])), 1)
        self.assertEqual(room.passed_while_active(told[0]), [])
        self.assertLess(told[0], 11.5, "only reply 2 is cut")

    def test_echo_turned_up_by_twenty_db_gets_through_a_few_times(self) -> None:
        # Each report raises the echo level by at most OWN_VOICE_RISE_DB, so a much louder echo takes several.
        room, told = self.echo_turned_up(20)
        self.assertTrue(1 < len(told) <= 4, told)
        self.assertEqual(room.passed_while_active(told[-1]), [])
        self.assertLess(told[-1], 15.5, "reply 4 is never cut")


class FeedbackTest(unittest.TestCase):
    """speech_started and heard_own_voice: only an opening that let sound through can be taken for echo."""

    def test_speech_starts_in_the_opening_that_let_the_voice_through(self) -> None:
        room = Room(seconds=10, echo_db=-30)
        room.reply(1, starts_at=0.3, seconds=9.5)
        room.user(6.0, 1.0, -10)
        room.run(5.0)
        self.assertIsNone(room.guard.speech_started(), "nothing passed yet")
        room.run(6.5)
        opening = room.guard.speech_started()
        self.assertIsNotNone(opening)
        room.run(7.4 + SPEECH_LOOKBACK_S + 0.1)
        self.assertIsNone(room.guard.speech_started(), "the opening closed too long ago")

    def test_heard_own_voice_raises_the_echo_level_by_at_most_six_db_and_closes_the_gate(self) -> None:
        # The opening is about 20 dB louder than the echo level: one report raises the level by 6 dB.
        room = Room(seconds=10, echo_db=-30)
        room.reply(1, starts_at=0.3, seconds=9.5)
        room.user(6.0, 2.0, -10)
        room.run(6.5)
        opening = room.guard.speech_started()
        assert opening is not None
        learned = room.guard.stats.echo_level_db
        room.guard.heard_own_voice(opening)
        self.assertAlmostEqual(room.guard.stats.echo_level_db, learned + OWN_VOICE_RISE_DB)
        room.clock.now += 0.02
        self.assertFalse(room.guard.passes(tone(-10)), "the gate is closed")

    def test_speech_that_starts_after_the_reply_played_can_never_be_taken_for_echo(self) -> None:
        # A quick answer 0.15 s after Jarvis stopped, louder than the fading echo: it gets through in the tail.
        room = Room(seconds=7, echo_db=-12)
        room.reply(1, starts_at=0.3, seconds=5)  # played until 5.3 s, reported at 5.33 s
        room.user(5.33 + 0.15, 1.0, -18)
        room.run(5.8)
        self.assertTrue(room.passed_while_active(5.33), "the answer passed in the tail")
        self.assertIsNone(room.guard.speech_started())

    def test_an_opening_the_guard_no_longer_keeps_changes_nothing(self) -> None:
        guard = EchoGuard(rate=RATE, clock=Clock())
        guard.heard_own_voice(7)
        self.assertEqual(guard.stats.echo_level_db, EchoGuard(rate=RATE).stats.echo_level_db)

    def test_half_duplex_lets_no_opening_through_unless_the_caller_listens(self) -> None:
        for listen in (False, True):
            with self.subTest(listen=listen):
                room = Room("half-duplex", seconds=10, echo_db=-30, listen=listen)
                room.reply(1, starts_at=0.3, seconds=9.5)
                room.user(6.0, 1.0, -10)
                room.run(6.5)
                self.assertEqual(room.guard.speech_started() is not None, listen)


class ModeTest(unittest.TestCase):
    def test_half_duplex_holds_back_even_a_loud_voice_while_playing_and_in_the_tail(self) -> None:
        room = Room("half-duplex", seconds=5, echo_db=-30)
        room.reply(1, starts_at=0.3, seconds=3)  # reported at 3.33 s
        room.user(1.0, 3.0, -6)
        room.run(5)
        quiet = room.quiet_from()
        self.assertLess(quiet, 3.33 + 1.0)
        self.assertEqual(room.passed(end=quiet - FRAME_S / 2), [])
        self.assertEqual(room.passed(quiet), room.frames(quiet))

    def test_half_duplex_listening_lets_a_loud_voice_through_and_never_the_echo(self) -> None:
        # While a control job runs, the caller listens so that the spoken stop stays possible.
        room = Room("half-duplex", seconds=13, echo_db=-6, seed=3, listen=True)
        room.reply(1, starts_at=0.3, seconds=12.5)
        room.user(10.5, 1.5, -12)
        room.run(13)
        self.assertEqual(room.passed(end=10.5), [])
        through = room.passed(10.5)
        self.assertTrue(through)
        self.assertLessEqual(through[0] - 10.5, 0.2)

    def test_off_lets_everything_through(self) -> None:
        room = Room("off", seconds=4, echo_db=0)
        room.reply(1, starts_at=0.3, seconds=3)
        room.run(4)
        self.assertEqual(len(room.passed()), len(room.results))
        self.assertEqual(room.guard.stats.frames, 0)

    def test_every_frame_passes_when_nothing_plays(self) -> None:
        for mode in ECHO_GUARD_MODES:
            with self.subTest(mode=mode):
                guard = EchoGuard(mode, rate=RATE, clock=Clock())
                self.assertTrue(guard.passes(tone(-60)))
                self.assertTrue(guard.passes(tone(-6)))
                self.assertTrue(guard.passes(bytes(640)))

    def test_modes(self) -> None:
        self.assertEqual(DEFAULT_ECHO_GUARD, "auto")
        with self.assertRaises(ValueError):
            EchoGuard("loud", rate=RATE)


class TimelineTest(unittest.TestCase):
    """Tone replies with known levels; the reference level of a mic frame shows which audio the guard expects."""

    def reference_at(self, guard: EchoGuard, clock: Clock, time: float) -> float:
        clock.now = time
        guard.passes(tone(-90))
        return guard.stats.reference_dbfs

    def test_a_queued_reply_plays_after_the_one_ahead(self) -> None:
        clock = Clock()
        guard = EchoGuard(rate=RATE, clock=clock)
        clock.now = 0.0
        guard.playback_begin(1, 0.0)
        guard.playback_audio(1, tone(-50, 1.0))
        guard.playback_begin(2, 0.5)  # said to start at 0.5 s, but reply 1 plays until 1.0 s
        guard.playback_audio(2, tone(-20, 0.3) + bytes(2 * round(0.7 * RATE)))
        self.assertAlmostEqual(self.reference_at(guard, clock, 0.6), -50, delta=0.5)
        self.assertAlmostEqual(self.reference_at(guard, clock, 1.1), -20, delta=0.5)

    def test_audio_after_a_cut_never_counts_and_the_next_reply_starts_at_the_cut(self) -> None:
        clock = Clock()
        guard = EchoGuard(rate=RATE, clock=clock)
        clock.now = 0.0
        guard.playback_begin(1, 0.0)
        guard.playback_audio(1, tone(-50, 1.0) + tone(-10, 1.0))
        guard.playback_begin(2, 0.5)
        guard.playback_audio(2, tone(-30, 1.0))
        clock.now = 0.9
        guard.playback_end(1)  # cut before its loud second half
        guard.playback_audio(1, tone(-10, 0.5))  # late audio of the cut reply is ignored
        self.assertAlmostEqual(self.reference_at(guard, clock, 1.0), -30, delta=0.5)
        self.assertAlmostEqual(self.reference_at(guard, clock, 1.5), -30, delta=0.5)
        guard.playback_end(2)
        self.assertAlmostEqual(self.reference_at(guard, clock, 1.5 + TAIL_S - 0.05), -30, delta=0.5, msg="the tail")
        self.assertAlmostEqual(self.reference_at(guard, clock, 1.5 + TAIL_S + 0.1), -42, delta=0.5, msg="fading")
        clock.now = 1.5 + TAIL_S + 0.5
        self.assertTrue(guard.passes(tone(-60)))
        self.assertEqual(guard.stats.reference_dbfs, SILENT_DBFS)

    def test_the_output_latency_delays_the_end(self) -> None:
        clock = Clock()
        guard = EchoGuard(rate=RATE, clock=clock)
        clock.now = 0.0
        guard.playback_begin(1, 0.0)
        guard.playback_audio(1, tone(-30, 1.0))
        clock.now = 1.0
        guard.playback_end(1, 0.2)
        self.assertAlmostEqual(self.reference_at(guard, clock, 1.0 + 0.2 + TAIL_S - 0.05), -30, delta=0.5)
        with self.assertRaises(ValueError):
            guard.playback_end(1, -0.1)

    def test_reply_ids(self) -> None:
        guard = EchoGuard(rate=RATE, clock=Clock())
        guard.playback_begin(1, 0.0)
        with self.assertRaises(ValueError):
            guard.playback_begin(1, 0.0)
        with self.assertRaises(ValueError):
            guard.playback_audio(2, tone(-20))
        guard.playback_end(1)
        guard.playback_end(1)  # the client may report a reply twice, as cut and as played


class LogTest(unittest.TestCase):
    def test_one_log_line_per_stretch_of_playback(self) -> None:
        room = Room(seconds=9, echo_db=-12)
        room.reply(1, starts_at=0.3, seconds=2)
        room.reply(2, starts_at=2.3, seconds=2)  # right after reply 1: the same stretch
        room.reply(3, starts_at=6.0, seconds=2)
        with self.assertLogs("jarvis.lifecycle.echo_guard", "INFO") as logs:
            room.run(9)
        self.assertEqual(len(logs.output), 2, logs.output)
        self.assertIn("mic frames held back", logs.output[0])
        self.assertIn("echo level", logs.output[0])
        self.assertIn("a voice needs about", logs.output[0])


class OwnWordsTest(unittest.TestCase):
    SPOKEN = "Sure. The weather in Paris is sunny today, with a high of twenty degrees and a light wind."

    def test_echo_of_a_sentence_with_errors_at_the_ends(self) -> None:
        self.assertTrue(own_words("uh weather in Paris is sunny today with a high of twenty degree", self.SPOKEN))
        self.assertTrue(own_words("THE WEATHER IN PARIS!", self.SPOKEN))

    def test_a_short_turn_matches_only_when_all_of_it_is_jarvis_s_words(self) -> None:
        self.assertFalse(own_words("yes", "yes, I can do that"))
        self.assertTrue(own_words("a light wind", self.SPOKEN))
        self.assertTrue(own_words("sunny today", self.SPOKEN))
        self.assertFalse(own_words("stop it", "please stop now"))
        self.assertFalse(own_words("yes send the email", "Do you want me to send the email to Anna?"))

    def test_a_real_question_that_shares_words(self) -> None:
        self.assertFalse(own_words("what is the weather like in London tomorrow", self.SPOKEN))
        self.assertFalse(own_words("and how windy will it be", self.SPOKEN))
        self.assertFalse(own_words("what is the weather tomorrow", "The weather tomorrow is sunny."))

    def test_languages_without_spaces(self) -> None:
        self.assertTrue(own_words("会议在明天下午三点开始", "好的，会议在明天下午三点开始。"))
        self.assertFalse(own_words("明天会下雨吗", "会议在明天下午三点开始。"))

    def test_empty(self) -> None:
        self.assertFalse(own_words("", self.SPOKEN))
        self.assertFalse(own_words("the weather in Paris", ""))
        self.assertFalse(own_words("", ""))
        self.assertFalse(has_words(" ... "))
        self.assertTrue(has_words("hm"))


if __name__ == "__main__":
    unittest.main()
