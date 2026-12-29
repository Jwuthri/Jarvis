import unittest

from jarvis.live.local_voice.vad import FRAME_BYTES, Vad, VadEvent, VadSettings, frame_level

from tests.unit.local_voice_fakes import noise, silence, speech

MS_BYTES = 32  # bytes of PCM16 per millisecond at 16 kHz


def run(pcm: bytes, *, chunk: int = FRAME_BYTES, settings: VadSettings = VadSettings()) -> list[tuple[int, VadEvent]]:
    """Feed ``pcm`` in chunks; each event with the time in ms of the end of the chunk that completed it."""
    vad = Vad(settings)
    events: list[tuple[int, VadEvent]] = []
    for offset in range(0, len(pcm), chunk):
        piece = pcm[offset : offset + chunk]
        for event in vad.feed(piece):
            events.append(((offset + len(piece)) // MS_BYTES, event))
    return events


def quiet(ms: int, seed: int = 0) -> bytes:
    """A quiet room: noise at -70 dBFS."""
    return noise(ms, -70.0, seed=seed)


class LevelTest(unittest.TestCase):
    def test_level_of_a_tone_and_of_zeros(self) -> None:
        self.assertAlmostEqual(frame_level(speech(20, dbfs=-20.0)) or 0.0, -20.0, delta=0.2)
        self.assertIsNone(frame_level(silence(20)))


class VadTest(unittest.TestCase):
    def test_tail_preserves_quiet_audio_without_moving_endpoint(self):
        pcm = quiet(1000) + speech(600) + quiet(700, seed=3)
        end_ms, end = run(pcm, settings=VadSettings(tail_ms=120))[-1]
        self.assertEqual(end_ms, 2300)
        self.assertEqual(end.silence_ms, 120)
        self.assertEqual(end.pcm[-120 * MS_BYTES:], quiet(700, seed=3)[:120 * MS_BYTES])
        self.assertEqual(end.pcm[:-120 * MS_BYTES], run(pcm)[-1][1].pcm)

    def test_duration_limit_preserves_voiced_ending(self):
        setting = VadSettings(tail_ms=120, max_utterance_ms=600)
        end = run(quiet(1000) + speech(660), settings=setting)[-1][1]
        self.assertEqual((end.kind, end.silence_ms), ("end", 0))
        self.assertEqual(end.pcm[-100 * MS_BYTES:], speech(660)[-100 * MS_BYTES:])
        with self.assertRaises(ValueError):
            VadSettings(tail_ms=800)

    def test_a_pause_can_end_the_turn_unless_the_user_goes_on(self) -> None:
        vad = Vad(VadSettings(end_silence_ms=1400, pauses_ms=(300,)))
        start, pause = vad.feed(quiet(1000) + speech(600) + quiet(300, seed=1))
        self.assertEqual((start.kind, pause.kind, pause.silence_ms), ("start", "pause", 300))
        vad.feed(speech(200))
        self.assertIsNone(vad.finish(pause.at))  # said more since
        (again,) = vad.feed(quiet(300, seed=2))
        end = vad.finish(again.at)
        assert end is not None
        self.assertEqual((end.kind, end.voiced_ms), ("end", 800))
        self.assertIsNone(vad.finish(again.at))

    def test_a_loud_sound_that_is_not_speech_opens_nothing(self) -> None:
        self.assertEqual(Vad(VadSettings(), lambda frame: False).feed(quiet(1000) + speech(600) + quiet(1000)), [])

    def test_one_utterance_with_pre_roll_and_trailing_silence_cut(self) -> None:
        events = run(quiet(1000) + speech(600) + quiet(1000, seed=1))
        self.assertEqual([e.kind for _, e in events], ["start", "end"])
        (start_ms, _), (end_ms, end) = events
        # The candidate opens at the 4th voiced frame (1080 ms) and counts as speech after 200 ms voiced.
        self.assertEqual(start_ms, 1200)
        # 700 ms of unvoiced frames after the speech end the turn.
        self.assertEqual(end_ms, 1600 + 700)
        # 500 ms of pre-roll before the opening frame, then the speech, then nothing of the silence.
        self.assertEqual(len(end.pcm), (500 + 600 - 60) * MS_BYTES)
        self.assertEqual(end.pcm[-20 * MS_BYTES :], speech(600)[-20 * MS_BYTES :])
        self.assertEqual(end.voiced_ms, 600)
        self.assertAlmostEqual(end.level_db, 50.0, delta=1.5)

    def test_a_click_emits_nothing(self) -> None:
        self.assertEqual(run(quiet(1000) + speech(120) + quiet(1500, seed=1)), [])

    def test_a_short_candidate_needs_200_ms_voiced(self) -> None:
        events = run(quiet(1000) + speech(180) + quiet(1500, seed=1))
        self.assertEqual(events, [])
        events = run(quiet(1000) + speech(200) + quiet(1500, seed=1))
        self.assertEqual([e.kind for _, e in events], ["start", "end"])

    def test_zero_frames_are_never_voiced_and_never_set_the_floor(self) -> None:
        vad = Vad(VadSettings())
        vad.feed(quiet(1000))
        floor = vad.floor_db
        self.assertEqual(vad.feed(silence(5000)), [])
        self.assertEqual(vad.floor_db, floor)
        events = vad.feed(speech(600) + silence(800))
        self.assertEqual([e.kind for e in events], ["start", "end"])
        self.assertEqual(len(events[1].pcm), (500 + 600 - 60) * MS_BYTES)

    def test_nothing_starts_during_the_first_500_ms_and_the_pre_roll_keeps_that_speech(self) -> None:
        events = run(quiet(300) + speech(600) + quiet(1000, seed=1))
        (start_ms, _), (_, end) = events
        # The candidate may open only once 500 ms of audio have set the floor.
        self.assertGreater(start_ms, 500)
        # Speech that began at 300 ms is in the utterance: the pre-roll goes back to the start.
        self.assertEqual(len(end.pcm), 900 * MS_BYTES)
        self.assertEqual(end.pcm[300 * MS_BYTES :], speech(600))

    def test_constant_noise_is_calibrated_away(self) -> None:
        self.assertEqual(run(noise(10_000, -35.0)), [])

    def test_noise_that_starts_after_quiet_gives_at_most_one_short_utterance(self) -> None:
        events = run(quiet(2000) + noise(10_000, -35.0, seed=1))
        self.assertLessEqual(len(events), 2)
        if events:
            self.assertEqual([e.kind for _, e in events], ["start", "end"])
            self.assertLess(events[1][0], 2000 + 4000)

    def test_forced_end_at_20_seconds(self) -> None:
        events = run(quiet(1000) + speech(25_000, dbfs=-5.0) + quiet(1000, seed=1))
        (_, first), (_, second), *_ = events
        self.assertEqual((first.kind, second.kind), ("start", "end"))
        self.assertEqual(len(second.pcm), (500 + 20_000) * MS_BYTES)
        self.assertEqual(second.voiced_ms, 20_000 + 60)  # with the three voiced frames that opened it

    def test_level_db_is_the_voiced_level_above_the_floor(self) -> None:
        loud = run(quiet(1000) + speech(600, dbfs=-20.0) + quiet(1000, seed=1))[-1][1]
        soft = run(quiet(1000) + speech(600, dbfs=-40.0) + quiet(1000, seed=1))[-1][1]
        self.assertAlmostEqual(loud.level_db - soft.level_db, 20.0, delta=1.0)

    def test_chunk_size_does_not_change_the_events(self) -> None:
        pcm = quiet(1000) + speech(600) + quiet(1000, seed=1)
        reference = [e for _, e in run(pcm)]
        for chunk in (2, 14, 666, 2000, 10_000):
            with self.subTest(chunk=chunk):
                self.assertEqual([e for _, e in run(pcm, chunk=chunk)], reference)

    def test_reset_drops_an_open_utterance(self) -> None:
        vad = Vad(VadSettings())
        events = vad.feed(quiet(1000) + speech(400))
        self.assertEqual([e.kind for e in events], ["start"])
        vad.reset()
        self.assertEqual(vad.feed(quiet(1000, seed=1)), [])

    def test_end_silence_follows_the_setting(self) -> None:
        events = run(quiet(1000) + speech(600) + quiet(1500, seed=1), settings=VadSettings(end_silence_ms=1000))
        self.assertEqual(events[-1][0], 1600 + 1000)

    def test_settings_are_checked(self) -> None:
        with self.assertRaises(ValueError):
            VadSettings(start_frames=7)
        with self.assertRaises(ValueError):
            VadSettings(end_silence_ms=0)


if __name__ == "__main__":
    unittest.main()
