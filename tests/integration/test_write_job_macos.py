"""A whole write job on this Mac: JobManager, the user's consent, AgentWorker with a scripted model, the
real WritePolicy, the real undo store and the real sandbox-exec sandbox, then the undo.

Only the model is scripted; every file change and command is real, inside temporary folders made here.
Assertion messages show exit codes and paths, never command output.
"""

import asyncio
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from jarvis.worker.agent import AgentWorker, WriteKit
from jarvis.worker.approval import Approved
from jarvis.worker.audit import AuditLog
from jarvis.worker.jobs import NOT_ALLOWED, JobManager, JobSnapshot, TaskEvent
from jarvis.worker.policy import ReadPolicy, WritePolicy
from jarvis.worker.sandbox import Sandbox, canonical
from jarvis.worker.undo import UndoStore

from tests.integration.test_sandbox_macos import ON_MACOS, SKIP_REASON
from tests.unit.test_tools import until
from tests.unit.test_worker_agent import ScriptedModel, text_turn, tool_turn


@unittest.skipUnless(ON_MACOS, SKIP_REASON)
class WriteJobOnMacOSTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        top = Path(canonical(tempfile.mkdtemp(prefix="jarvis-write-job-")))
        self.addCleanup(shutil.rmtree, top, True)
        self.home = top / "home"
        self.root = self.home / "project"
        self.outside = top / "outside"
        self.state = top / "state"
        for folder in (self.root, self.outside, top / "checkout"):
            folder.mkdir(parents=True)
        (self.root / "notes.txt").write_text("before\n")
        self.canary = "canary-" + os.urandom(6).hex()
        (self.outside / "canary.txt").write_text(self.canary + "\n")
        sandbox = Sandbox.detect([self.root])
        assert isinstance(sandbox, Sandbox)
        policy = WritePolicy([self.root], self.home, protected=[self.state, top / "checkout"])
        self.audit = AuditLog(top / "audit", clock=lambda: datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc))
        self.model = ScriptedModel([
            tool_turn(
                ("write_file", {"path": "tool.sh", "content": "echo made > made.txt\n"}),
                ("run_command", {"command": "sh tool.sh && cat made.txt && echo after > notes.txt", "timeout_s": 30}),
                ("run_command", {"command": f"cat {self.outside / 'canary.txt'}", "timeout_s": 30}),
            ),
            text_turn("SUMMARY: I added tool.sh, ran it and changed notes.txt."),
        ])
        self.worker = AgentWorker(self.model, ReadPolicy([self.root], self.home), self.audit, write=WriteKit(policy, sandbox, UndoStore(self.state)))
        self.events: list[TaskEvent] = []
        self.finished: list[JobSnapshot] = []

    async def run_job(self, allow: bool) -> JobSnapshot:
        async def consent(_: JobSnapshot) -> Approved | None:
            return "click" if allow else None

        async def on_task(event: TaskEvent) -> None:
            self.events.append(event)

        async def on_finished(snapshot: JobSnapshot) -> None:
            self.finished.append(snapshot)

        jobs = JobManager(self.worker, on_task=on_task, on_finished=on_finished, consent=consent)
        self.jobs = jobs
        jobs.start("add a tool and run it", "write")
        await until(lambda: self.finished, timeout=60)
        return self.finished[0]

    async def test_an_allowed_job_changes_files_in_the_sandbox_and_undo_puts_them_back(self) -> None:
        snapshot = await self.run_job(True)
        self.assertEqual((snapshot.state, snapshot.undo), ("done", True), snapshot.reason)
        self.assertEqual((self.root / "made.txt").read_text(), "made\n")
        self.assertEqual((self.root / "notes.txt").read_text(), "after\n")
        results = self.model.requests[1][1][2]["content"]
        self.assertEqual([r["is_error"] for r in results], [False, False, True])
        self.assertTrue(results[1]["content"].startswith("exit code 0"))
        self.assertNotIn(self.canary, results[2]["content"])  # the sandbox refused to read outside the roots
        await self.jobs.undo("job-1")
        self.assertEqual(self.events[-1].phase, "undone")
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["notes.txt"])
        self.assertEqual((self.root / "notes.txt").read_text(), "before\n")
        kept = [path for path in self.home.iterdir() if path.name.startswith("project.before-undo-")]
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0] / "made.txt").read_text(), "made\n")  # the changed copy is kept, never deleted
        self.assertFalse(self.jobs.snapshot().undo)

    async def test_a_job_that_is_not_allowed_changes_nothing(self) -> None:
        snapshot = await self.run_job(False)
        self.assertEqual((snapshot.state, snapshot.reason, snapshot.undo), ("stopped", NOT_ALLOWED, False))
        self.assertEqual(self.model.requests, [])
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["notes.txt"])
        self.assertEqual(list((self.state / "undo").glob("*.tar.gz")), [])  # no snapshot either


if __name__ == "__main__":
    unittest.main()
