"""The real-app scorer must reject partial effects, changed fixtures and resubmissions."""

import json
import tempfile
import unittest
from pathlib import Path

from scripts.click_trial import check_reset, check_result, extra_activations, reached, reserve
from scripts.report_strict_clicks import time_ms, validate


class ClickBenchmarkTests(unittest.TestCase):
    def test_exact_reset_for_zero_and_clear(self) -> None:
        for key in ("0", "Delete", "Clear"):
            with self.assertRaises(ValueError):
                check_reset("Calculator", [key], "0")
            check_reset("Calculator", [key], "5")
        self.assertTrue(reached(["0"], "5", "50"))
        self.assertFalse(reached(["0"], "5", "0"))

    def test_partial_sequence_and_disappearing_menu_fail(self) -> None:
        before = {"bold": 0, "italic": 0}
        self.assertFalse(reached(["bold", "italic"], before, {"bold": 0, "italic": 1}))
        self.assertFalse(reached(["Group"], {"Group": 0}, {"Group": 0}))
        self.assertFalse(reached(["zoom out"], {"width": 500}, {}))

    def test_unstable_or_extra_click_is_not_success(self) -> None:
        row = dict(command="1", build="after", app="Calculator", expected="7", activated="7",
                   state_before='"0"', state_after='"7"', settled="1", interrupted="0",
                   clean="1", correct_change="1", correct_ack="1")
        check_result(row)
        for invalid in (dict(activated="7|7"), dict(settled="0"), dict(interrupted="1"), dict(correct_change="0")):
            with self.assertRaises(ValueError):
                check_result(row | invalid)

    def test_extra_toggles_are_flagged_even_with_the_right_press_log(self) -> None:
        row = dict(expected="Edit:2", state_before='{"Edit:1":0,"Edit:2":0,"List":1}',
                   state_after='{"Edit:1":1,"Edit:2":1,"List":1}', correct_change="1",
                   correct_ack="1", change_ms="1010", reply_ms="1700")
        self.assertEqual(extra_activations(row), ["Edit:1"])
        self.assertIsNone(time_ms(row, "change_ms"))
        self.assertIsNone(time_ms(row, "correct_reply_ms"))

    def test_holdout_must_be_distinct_and_reference_must_match(self) -> None:
        trials = [
            dict(command=str(i), build="updated", app="Calculator", expected="7", activated="7",
                 state_before='"0"', state_after='"7"', settled="1", interrupted="0",
                 clean="1", correct_change="1", correct_ack="1", strict_change="1", strict_ack="1",
                 prompt=f"Command {i}", kind="single", input="speech" if i % 2 else "text",
                 cohort="original" if i <= 100 else "unseen")
            for i in range(1, 151)
        ]
        reference = trials[:100]
        validate(reference, trials)
        with self.assertRaisesRegex(ValueError, "Reference differs"):
            validate(reference, [trials[0] | dict(prompt="Different command"), *trials[1:]])
        for invalid in (dict(prompt="  COMMAND   1 "), dict(strict_ack="0"), dict(input="speech"),
                        dict(cohort="original"), dict(command="149")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate(reference, [*trials[:-1], trials[-1] | invalid])

    def test_speech_duration_only_counts_once_for_correct_spoken_replies(self) -> None:
        row = dict(input="speech", speech_ms="2000", reply_ms="3000", correct_ack="1",
                   expected="7", state_before='"0"', state_after='"7"', correct_change="1")
        self.assertEqual(time_ms(row, "correct_reply_ms"), 3000)
        self.assertEqual(time_ms(row, "speech_to_reply_ms"), 5000)
        for changes in (dict(input="text"), dict(correct_ack="0"), dict(reply_ms="")):
            self.assertIsNone(time_ms(row | changes, "speech_to_reply_ms"))

    def test_reservation_prevents_replacing_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "out").mkdir()
            reserve(directory, 1, "before", "Calculator", ["7"], "0")
            with self.assertRaises(FileExistsError):
                reserve(directory, 1, "before", "Calculator", ["7"], "0")
            (directory / "out" / "1-before.json").write_text(json.dumps(
                dict(app="Calculator", goals=["7"], before="0", hit=False)
            ))
            with self.assertRaises(ValueError):
                reserve(directory, 1, "after", "Calculator", ["8"], "0")
            reserve(directory, 1, "after", "Calculator", ["7"], "0")


class RepeatedClickTests(unittest.TestCase):
    def test_verified_repair_does_not_erase_an_extra_press(self) -> None:
        from scripts.report_repeated_clicks import correct_end, strict

        row = dict(expected="italic|underline", activated="italic|underline|italic",
                   state_before='{"italic":0,"underline":0}', state_after='{"italic":1,"underline":1}',
                   correct_change="0", settled="1", interrupted="0")
        self.assertTrue(correct_end(row))
        self.assertFalse(strict(row))
        self.assertFalse(correct_end(row | dict(settled="0")))

    def test_requires_all_six_records_with_matching_state_for_every_prompt(self) -> None:
        from scripts.report_repeated_clicks import BUILDS, RUNS, pairs

        reference = [
            dict(command=str(i), app="Calculator", expected="7", activated="7", cohort="original" if i <= 100 else "unseen",
                 state_before='"0"', state_after='"7"', settled="1", interrupted="0", prompt=f"Click seven, {i}",
                 kind="single", input="text", correct_change="1", correct_ack="1", clean="1", strict_change="1",
                 strict_ack="1", correct_end="1")
            for i in range(1, 151)
        ]
        trials = [r | dict(run=str(run), build=build) for run in RUNS for build in BUILDS for r in reference]
        self.assertEqual(len(pairs(reference, trials)), 450)
        with self.assertRaises(ValueError):
            pairs(reference, trials[:300])
        self.assertEqual(len(pairs(reference, trials[:300], partial=True)), 150)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            pairs(reference, trials[:-1], partial=True)
        for change in (dict(run="2"), dict(command="149"), dict(prompt="Changed"), dict(state_before='"1"'),
                       dict(strict_ack="0"), dict(correct_end="0")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                pairs(reference, [*trials[:-1], trials[-1] | change])
