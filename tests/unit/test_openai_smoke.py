"""The live smoke test's pure parts: run slugs, options, percentiles, ranking and usage sums. No API calls."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from jarvis.live.base import Usage
from jarvis.live.openai_codec import TurnDetection

from tests.live import openai_smoke as smoke

MEASURED = Path(__file__).resolve().parents[1] / "fixtures" / "openai_smoke_latency_trials.json"


class SlugTest(unittest.TestCase):
    def slug(self, *argv: str) -> str:
        return smoke.parse_args(list(argv))[2]

    def test_default_is_the_baseline(self) -> None:
        self.assertEqual(self.slug(), "jarvis-openai-smoke-baseline-s0")
        self.assertEqual(self.slug("--seed", "3", "--turn-detection", "server_vad"), "jarvis-openai-smoke-baseline-s3")
        self.assertEqual(
            self.slug("--transcription-model", "gpt-live-transcribe", "--model", "gpt-realtime-2.1"),
            "jarvis-openai-smoke-baseline-s0",
        )

    def test_one_variable_names_the_run(self) -> None:
        cases = {
            ("--vad-silence-ms", "300"): "jarvis-openai-smoke-vad-silence-ms-300-s0",
            ("--turn-detection", "semantic_vad"): "jarvis-openai-smoke-turn-detection-semantic-vad-s0",
            ("--turn-detection", "semantic_vad", "--vad-eagerness", "high"): "jarvis-openai-smoke-vad-eagerness-high-s0",
            ("--model", "gpt-realtime-2.1-mini"): "jarvis-openai-smoke-model-gpt-realtime-2.1-mini-s0",
            ("--transcription-model", "gpt-transcribe"): "jarvis-openai-smoke-transcription-model-gpt-transcribe-s0",
        }
        for argv, slug in cases.items():
            with self.subTest(argv):
                self.assertEqual(self.slug(*argv), slug)

    def test_trial_scope_is_part_of_the_name(self) -> None:
        cases = {
            ("--skip-barge",): "jarvis-openai-smoke-baseline-skip-barge-s0",
            ("--trials", "3", "--skip-barge"): "jarvis-openai-smoke-baseline-trials-3-skip-barge-s0",
            ("--barge-trials", "5", "--vad-silence-ms", "300"): "jarvis-openai-smoke-vad-silence-ms-300-barge-trials-5-s0",
            ("--trials", "20", "--barge-trials", "20"): "jarvis-openai-smoke-baseline-s0",
        }
        for argv, slug in cases.items():
            with self.subTest(argv):
                self.assertEqual(self.slug(*argv), slug)

    def test_an_existing_result_is_never_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            results = Path(tmp)
            self.assertEqual(smoke.new_result_path("jarvis-openai-smoke-baseline-s0", results), results / "jarvis-openai-smoke-baseline-s0.json")
            (results / "jarvis-openai-smoke-baseline-s0.json").write_text("{}")
            with self.assertRaises(SystemExit) as caught:
                smoke.new_result_path("jarvis-openai-smoke-baseline-s0", results)
            self.assertIn("never overwritten", str(caught.exception.code))
            self.assertEqual((results / "jarvis-openai-smoke-baseline-s0.json").read_text(), "{}")

    def test_options_reach_the_setup(self) -> None:
        args, setup, _ = smoke.parse_args(["--turn-detection", "semantic_vad", "--vad-eagerness", "low", "--skip-barge"])
        self.assertEqual(setup.turn_detection, TurnDetection(type="semantic_vad", eagerness="low"))
        self.assertEqual(setup.transcription_model, "gpt-live-transcribe")
        self.assertEqual((args.skip_barge, args.barge_trials), (True, 0))
        _, setup, _ = smoke.parse_args(["--vad-silence-ms", "300"])
        self.assertEqual(setup.turn_detection, TurnDetection(silence_duration_ms=300))

    def test_bad_combinations_are_usage_errors(self) -> None:
        for argv in (
            ["--vad-silence-ms", "300", "--model", "gpt-realtime-2.1-mini"],  # two variables in one run
            ["--vad-eagerness", "high"],  # eagerness needs semantic_vad
            ["--turn-detection", "semantic_vad", "--vad-silence-ms", "300"],
        ):
            with self.subTest(argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                smoke.parse_args(argv)
            self.assertEqual(caught.exception.code, 2)


class SummaryTest(unittest.TestCase):
    def test_both_p95s_on_the_measured_run(self) -> None:
        # Measured: interpolated 2041.8 ms, nearest-rank 1905.2 ms on the 20 trials of 2026-12-18.
        trials = json.loads(MEASURED.read_text())["latency"]["trials"]
        stats = smoke.summary(smoke.values(trials, "first_audio_ms"))
        self.assertEqual(
            stats,
            {
                "n": 20, "p50": 1220.6, "p95_interpolated": 2041.8, "p95_nearest_rank": 1905.2,
                "min": 1070.7, "max": 4637.7,
            },
        )

    def test_small_samples(self) -> None:
        self.assertEqual(smoke.summary([]), {"n": 0})
        one = smoke.summary([5.0])
        self.assertEqual((one["p95_interpolated"], one["p95_nearest_rank"]), (5.0, 5.0))

    def test_trials_ranked_by_first_audio_with_failures_last(self) -> None:
        trials = [
            {"first_audio_ms": 1300.0, "vad_stop_ms": 700.0, "connect_ms": 1.0},
            {"first_audio_ms": None, "vad_stop_ms": None, "connect_ms": 2.0, "failure": "TimeoutError"},
            {"first_audio_ms": 4600.0, "vad_stop_ms": 4100.0, "connect_ms": 3.0},
            {"first_audio_ms": 1100.0, "vad_stop_ms": 660.0, "connect_ms": 4.0},
        ]
        self.assertEqual([row["trial"] for row in smoke.by_first_audio(trials)], [3, 0, 2, 1])
        self.assertEqual(
            smoke.by_first_audio(trials)[2], {"trial": 2, "first_audio_ms": 4600.0, "vad_stop_ms": 4100.0, "connect_ms": 3.0}
        )

    def test_usage_is_summed_per_trial_set(self) -> None:
        totals = smoke.new_usage()
        smoke.add_usage(totals, [Usage({"audio_in": 36, "text_out": 26}, 64, recv_t_us=1)])
        smoke.add_usage(totals, [Usage({"audio_in": 4, "audio_out": 41}, 90, recv_t_us=2)])
        self.assertEqual(totals, {"usage_events": 2, "tokens_by_modality": {"audio_in": 40, "text_out": 26, "audio_out": 41}})


if __name__ == "__main__":
    unittest.main()
