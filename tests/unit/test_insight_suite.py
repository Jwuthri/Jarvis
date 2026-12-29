"""Negative controls for scoring the voice scenarios, without model calls."""

import unittest

from tests.live.insight_suite import CASES, NOTES, PANEL, score, tool


def result(case, **changes):
    task = CASES[case - 201]
    row = {
        "id": case,
        "spoken": task[0],
        "heard": task[0],
        "notes": NOTES,
        "replies": ["Done."],
        "calls": [{"name": tool(case), "args": {}, "result": {}}],
        "errors": [],
        "first_audio_ms": 1200,
        "answer_ms": 1200,
        "approvals": [],
        "panels": [],
        "reads": 0,
        "requests": [],
    }
    return {**row, **changes}


class ScoringTest(unittest.TestCase):
    def test_silent_commands_need_recognition_and_idle(self):
        row = result(241, calls=[], replies=[], first_audio_ms=None, quiet_ms=600)
        self.assertTrue(score(row))
        for bad in [{"quiet_ms": None}, {"heard": ""}, {"replies": ["Yes"]}, {"first_audio_ms": 90}]:
            self.assertFalse(score({**row, **bad}))

    def test_denial_must_not_capture(self):
        row = result(218, approvals=[False])
        row["calls"][0]["result"]["error"] = "Declined."
        self.assertTrue(score(row))
        self.assertFalse(score({**row, "reads": 1}))

    def test_research_checks_mapping_and_spoken_values(self):
        rows = [["venue · note_read", "Oslo"], ["budget · note_read", "amber"]]
        row = result(261, approvals=[True], panels=[{"rows": rows}], replies=["Oslo and amber."])
        self.assertTrue(score(row))
        self.assertFalse(score({**row, "replies": ["Oslo"]}))
        rows[0][1], rows[1][1] = rows[1][1], rows[0][1]
        self.assertFalse(score(row))

    def test_normalize_both_sides_of_an_edit(self):
        reminder = {"message": "Call Sarah.", "delay_seconds": 3600}
        row = result(257, approvals=[True], reminders={"fixture": reminder})
        row["calls"][0]["result"]["verified"] = True
        self.assertTrue(score(row))
        reminder["message"] = "Call Sandra."
        self.assertFalse(score(row))

    def test_table_compares_case_insensitively_but_keeps_pairs(self):
        rows = [["Alice", "Monday"], ["Tom", "Friday"]]
        row = result(288, panels=[{"kind": "table", "rows": rows}])
        self.assertTrue(score(row))
        rows.reverse()
        self.assertFalse(score(row))

    def test_inspection_requires_the_requested_row(self):
        row = result(292, replies=["Pears, eight."])
        output = row["calls"][0]["result"]
        output["untrusted_row"] = PANEL["rows"][1]
        self.assertTrue(score(row))
        output["untrusted_row"] = PANEL["rows"][0]
        self.assertFalse(score(row))
