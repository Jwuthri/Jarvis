"""AuditLog: folder and file modes, one file per day from the injected clock, redacted lines, no file content."""

import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from jarvis.worker.audit import AuditLog

FAKE_SK = "sk-FAKEFAKEFAKEFAKEFAKEFAKE0000"


class FixedClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class AuditLogTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "jarvis" / "audit"
        self.clock = FixedClock(datetime(2026, 12, 19, 10, 30, tzinfo=timezone.utc))
        self.audit = AuditLog(self.directory, clock=self.clock)

    def lines(self, day: str = "2026-12-19") -> list[dict]:
        return [json.loads(line) for line in (self.directory / f"{day}.jsonl").read_text().splitlines()]

    def test_the_folder_is_0700_and_the_file_0600(self) -> None:
        self.audit.job_start("job-1", goal="find the frame pacing", model="claude-sonnet-5-5", roots=["/home/u"], access="read")
        self.assertEqual(stat.S_IMODE(os.stat(self.directory).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.directory / "2026-12-19.jsonl").st_mode), 0o600)

    def test_an_existing_folder_is_tightened(self) -> None:
        os.chmod(self.directory, 0o755)
        AuditLog(self.directory, clock=self.clock)
        self.assertEqual(stat.S_IMODE(os.stat(self.directory).st_mode), 0o700)

    def test_one_line_per_event_appended(self) -> None:
        self.audit.job_start("job-1", goal="find the frame pacing", model="claude-sonnet-5-5", roots=["/home/u"], access="read")
        self.audit.tool_call("job-1", tool="read_file", args={"path": "a.py", "start_line": 1}, verdict="allowed", bytes_returned=1234)
        self.audit.tool_call("job-1", tool="read_file", args={"path": ".env"}, verdict="denied", bytes_returned=60, error="Refused by the read policy: credential folders and files are off limits")
        self.audit.job_end("job-1", state="done", turns=3, tool_calls=2, usage={"input_tokens": 10}, cost_usd=0.01)
        start, read, denied, end = self.lines()
        run = start["run"]  # the brain's start time and process id, the same on every line
        self.assertRegex(run, r"^20261219T103000Z-\d+$")
        self.assertEqual({line["run"] for line in (read, denied, end)}, {run})
        self.assertEqual(start, {
            "time": "2026-12-19T10:30:00+00:00", "run": run, "event": "job_start", "job_id": "job-1", "access": "read",
            "args": {"goal": "find the frame pacing", "model": "claude-sonnet-5-5", "roots": ["/home/u"]},
        })
        self.assertEqual(read, {
            "time": "2026-12-19T10:30:00+00:00", "run": run, "event": "tool", "job_id": "job-1", "tool": "read_file",
            "args": {"path": "a.py", "start_line": 1}, "verdict": "allowed", "bytes": 1234, "error": None,
        })
        self.assertEqual(denied["verdict"], "denied")
        self.assertIn("off limits", denied["error"])
        self.assertEqual(end["event"], "job_end")
        self.assertEqual((end["state"], end["turns"], end["tool_calls"], end["cost_usd"]), ("done", 3, 2, 0.01))

    def test_applied_settings_are_recorded_by_field_and_confirmed_line(self) -> None:
        self.audit.settings_applied(3, ["roles.worker.provider", "access.write_roots"], ["Jarvis can change files and run commands in /home/u/site after you click Allow."])
        (line,) = self.lines()
        self.assertEqual(line, {
            "time": "2026-12-19T10:30:00+00:00", "run": self.audit.run, "event": "settings_applied", "revision": 3,
            "changed": ["roles.worker.provider", "access.write_roots"],
            "widening": ["Jarvis can change files and run commands in /home/u/site after you click Allow."],
        })

    def test_a_new_day_starts_a_new_file(self) -> None:
        self.audit.job_start("job-1", goal="g", model="m", roots=[], access="read")
        self.clock.now = datetime(2026, 12, 20, 0, 0, 1, tzinfo=timezone.utc)
        self.audit.job_end("job-1", state="done", turns=1, tool_calls=0, usage={}, cost_usd=0.0)
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()), ["2026-12-19.jsonl", "2026-12-20.jsonl"])

    def test_every_string_is_redacted(self) -> None:
        self.audit.job_start("job-1", goal=f"check whether {FAKE_SK} is used", model="m", roots=[], access="read")
        self.audit.tool_call("job-1", tool="search_text", args={"text": FAKE_SK, "path": "."}, verdict="allowed", bytes_returned=5)
        self.audit.job_end("job-1", state="failed", turns=1, tool_calls=1, usage={}, cost_usd=0.0, error=f"token={FAKE_SK}")
        raw = (self.directory / "2026-12-19.jsonl").read_text()
        self.assertNotIn(FAKE_SK, raw)
        self.assertEqual(raw.count("[redacted]"), 3)

    def test_a_symlink_in_place_of_the_file_is_refused(self) -> None:
        target = self.directory.parent / "elsewhere.jsonl"
        target.write_text("")
        (self.directory / "2026-12-19.jsonl").symlink_to(target)
        with self.assertRaises(OSError):
            self.audit.job_start("job-1", goal="g", model="m", roots=[], access="read")
        self.assertEqual(target.read_text(), "")


if __name__ == "__main__":
    unittest.main()
