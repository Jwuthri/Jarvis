"""JobManager: ids, one job at a time, the task messages in order, notes, elapsed time, stop, failures and callbacks."""

import asyncio
import itertools
import logging
import threading
import unittest
from collections.abc import Awaitable, Callable
from typing import Any

from jarvis import schema
from jarvis.control.dry_run import ControlMode
from jarvis.control.guards import TAKEOVER_REASON
from jarvis.control.loop import ControlStopped, OnCursor, UserTookOver
from jarvis.control.target import ControlTarget
from jarvis.worker.agent import (
    UNEXPECTED_FAILURE,
    Access,
    OnStep,
    Step,
    Usage,
    WorkerFailed,
    WorkerResult,
    WriteScope,
)
from jarvis.worker.jobs import (
    NOT_ALLOWED,
    NOT_ALLOWED_TEXT,
    STOPPED_TEXT,
    STOPPED_WAITING,
    STOPPED_WAITING_TEXT,
    TAKEN_OVER_TEXT,
    JobBusy,
    JobManager,
    JobSnapshot,
    TaskEvent,
    UndoRunning,
)
from jarvis.worker.approval import Approved
from jarvis.worker.undo import Restored, UndoError

from tests.unit.test_tools import until


class FakeWorker:
    """Worker for tests: reports the scripted steps, then finishes, fails, or waits until released.

    With ``write_scope`` set it offers write jobs; a write job that ran has a snapshot named
    "undo-<job id>" unless ``snapshot_taken`` is False, and ``undo`` restores it (or raises ``undo_error``).
    """

    def __init__(self, write_scope: WriteScope | None = None) -> None:
        self.write_scope = write_scope
        self.steps: list[Step] = []
        self.summary = "Frame pacing is decided in brain/jarvis/lifecycle/frames.py."
        self.error: Exception | None = None
        self.hold: asyncio.Event | None = None
        self.runs: list[tuple[str, str]] = []
        self.accesses: list[Access] = []
        self.cancelled = False
        self.cancels = 0
        # Awaited when the job is cancelled, like the wait for a file tool thread to return.
        self.on_cancel: Callable[[], Awaitable[None]] | None = None
        self.snapshot_taken = True
        self.undo_error: UndoError | None = None
        self.undone: list[str] = []
        self.undo_gate: asyncio.Event | None = None

    def undo_id(self, job_id: str) -> str | None:
        ran_write = any(run[0] == job_id for run, access in zip(self.runs, self.accesses) if access == "write")
        return f"undo-{job_id}" if ran_write and self.snapshot_taken else None

    async def undo(self, undo_id: str) -> Restored:
        if self.undo_gate is not None:
            await self.undo_gate.wait()
        if self.undo_error is not None:
            raise self.undo_error
        self.undone.append(undo_id)
        assert self.write_scope is not None
        roots = self.write_scope.roots
        return Restored(undo_id, roots, tuple(f"{root}.before-undo-20261219T103000Z" for root in roots))

    async def run(self, job_id: str, goal: str, on_step: OnStep, *, access: Access) -> WorkerResult:
        self.runs.append((job_id, goal))
        self.accesses.append(access)
        for step in self.steps:
            await on_step(step)
        if self.hold is not None:
            try:
                await self.hold.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                self.cancels += 1
                if self.on_cancel is not None:
                    await self.on_cancel()
                raise
        if self.error is not None:
            raise self.error
        return WorkerResult(self.summary, (), Usage(input_tokens=10), cost_usd=0.042, turns=2)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class JobsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.worker = FakeWorker()
        self.clock = Clock()
        self.events: list[TaskEvent] = []
        self.finished: list[JobSnapshot] = []
        self.jobs = JobManager(self.worker, on_task=self.on_task, on_finished=self.on_finished, clock=self.clock)

    async def on_task(self, event: TaskEvent) -> None:
        self.events.append(event)

    async def on_finished(self, snapshot: JobSnapshot) -> None:
        self.finished.append(snapshot)

    def phases(self) -> list[tuple[str, str]]:
        return [(event.phase, event.text) for event in self.events]

    async def test_a_job_runs_in_the_background_and_reports_in_order(self) -> None:
        self.worker.steps = [Step("search_text", 'search "pacing" in .', 0.01), Step("read_file", "read frames.py lines 1-400", 0.02)]
        job_id = self.jobs.start("  find where the frame pacing is decided  ")
        self.assertEqual(job_id, "job-1")
        self.assertEqual(self.jobs.running_job_id, "job-1")
        self.clock.now = 142.0
        await until(lambda: self.finished)
        self.assertEqual(self.worker.runs, [("job-1", "find where the frame pacing is decided")])
        self.assertEqual(self.phases(), [
            ("started", "find where the frame pacing is decided"),
            ("note", 'search "pacing" in .'),
            ("note", "read frames.py lines 1-400"),
            ("done", self.worker.summary),
        ])
        self.assertEqual([event.cost_usd for event in self.events], [0.0, 0.01, 0.02, 0.042])
        (snapshot,) = self.finished
        self.assertEqual(snapshot.state, "done")
        self.assertEqual(snapshot.elapsed_s, 42.0)
        self.assertEqual(snapshot.status(), {
            "job_id": "job-1", "state": "done", "access": "read", "elapsed_s": 42.0, "steps": 2,
            "notes": ['search "pacing" in .', "read frames.py lines 1-400"], "summary": self.worker.summary,
        })
        self.assertIsNone(self.jobs.running_job_id)
        self.assertEqual(self.jobs.snapshot(), snapshot)  # the last result is kept

    async def test_task_messages_match_the_protocol(self) -> None:
        self.worker.steps = [Step("list_dir", "list .", 0.0)]
        self.jobs.start("g")
        await until(lambda: self.finished)
        for event in self.events:
            schema.validate("brain", event.message())
        self.assertEqual(self.events[-1].message(), {"type": "task", "job_id": "job-1", "phase": "done", "text": self.worker.summary, "cost_usd": 0.042})

    async def test_the_started_text_is_the_goal_cut_to_120(self) -> None:
        self.jobs.start("word " * 100)
        await until(lambda: self.finished)
        self.assertLessEqual(len(self.events[0].text), 120)
        self.assertEqual(self.finished[0].goal, ("word " * 100).strip())

    async def test_one_job_at_a_time_then_the_next_id(self) -> None:
        self.worker.hold = asyncio.Event()
        self.jobs.start("first")
        with self.assertRaises(JobBusy) as caught:
            self.jobs.start("second")
        self.assertEqual(caught.exception.job_id, "job-1")
        self.worker.hold.set()
        await until(lambda: self.finished)
        self.worker.hold = None
        self.assertEqual(self.jobs.start("second"), "job-2")

    async def test_the_last_five_notes_of_at_most_120_characters(self) -> None:
        self.worker.steps = [Step("read_file", f"read file{n}.py " + "x" * 200, 0.0) for n in range(7)]
        self.jobs.start("g")
        await until(lambda: self.finished)
        snapshot = self.finished[0]
        self.assertEqual(snapshot.steps, 7)
        self.assertEqual(len(snapshot.notes), 5)
        self.assertTrue(snapshot.notes[0].startswith("read file2.py"))
        self.assertTrue(all(len(note) <= 120 for note in snapshot.notes))
        self.assertTrue(all(len(event.text) <= 120 for event in self.events if event.phase == "note"))

    async def test_elapsed_time_while_running(self) -> None:
        self.worker.hold = asyncio.Event()
        self.jobs.start("g")
        self.clock.now = 112.34
        snapshot = self.jobs.snapshot()
        self.assertEqual((snapshot.state, snapshot.elapsed_s), ("running", 12.3))
        self.assertNotIn("summary", snapshot.status())
        await self.jobs.stop()

    async def test_a_worker_failure_ends_the_job_as_failed(self) -> None:
        self.worker.error = WorkerFailed("the worker ran out of time after 600 seconds", cost_usd=0.5)
        self.jobs.start("g")
        await until(lambda: self.finished)
        self.assertEqual(self.phases()[-1], ("failed", "the worker ran out of time after 600 seconds"))
        snapshot = self.finished[0]
        self.assertEqual((snapshot.state, snapshot.reason, snapshot.cost_usd), ("failed", "the worker ran out of time after 600 seconds", 0.5))
        self.assertEqual(snapshot.status()["reason"], "the worker ran out of time after 600 seconds")

    async def test_an_unexpected_error_is_logged_and_fails_the_job(self) -> None:
        self.worker.error = RuntimeError("bug")
        with self.assertLogs("jarvis.worker.jobs", "ERROR"):
            self.jobs.start("g")
            await until(lambda: self.finished)
        self.assertEqual(self.finished[0].reason, UNEXPECTED_FAILURE)
        self.assertEqual(self.phases()[-1], ("failed", UNEXPECTED_FAILURE))

    async def test_stop_cancels_the_job_and_waits(self) -> None:
        self.worker.hold = asyncio.Event()
        self.worker.steps = [Step("list_dir", "list .", 0.01)]
        self.jobs.start("g")
        await until(lambda: len(self.events) == 2)
        snapshot = await self.jobs.stop()
        self.assertTrue(self.worker.cancelled)
        self.assertEqual(snapshot.state, "stopped")
        self.assertEqual(self.phases()[-1], ("stopped", "Stopped"))
        self.assertEqual(self.events[-1].cost_usd, 0.01)
        self.assertEqual([s.state for s in self.finished], ["stopped"])
        self.assertIsNone(self.jobs.running_job_id)
        self.assertIsNone(await self.jobs.stop())  # nothing is running any more

    async def test_stop_right_after_start_still_reports_started_first(self) -> None:
        # Stopped before the job's task has run once: the events still begin with "started".
        self.worker.hold = asyncio.Event()
        self.jobs.start("g")
        snapshot = await self.jobs.stop()
        self.assertEqual(snapshot.state, "stopped")
        self.assertEqual(self.phases(), [("started", "g"), ("stopped", "Stopped")])
        self.assertEqual(len(self.finished), 1)

    async def test_a_job_that_ends_on_its_own_before_the_stop_is_not_stopped(self) -> None:
        self.jobs.start("g")  # the fake worker finishes at its first step
        self.assertIsNone(await self.jobs.stop())
        self.assertEqual([phase for phase, _ in self.phases()], ["started", "done"])

    async def test_overlapping_stops_cancel_the_job_once(self) -> None:
        # A second cancel broke the job out of its wait for the tool thread.
        release = asyncio.Event()
        self.worker.hold = asyncio.Event()

        async def tool_thread_finishing() -> None:
            await release.wait()

        self.worker.on_cancel = tool_thread_finishing
        self.jobs.start("g")
        first = asyncio.ensure_future(self.jobs.stop())
        await asyncio.sleep(0.01)
        second = asyncio.ensure_future(self.jobs.stop())
        await asyncio.sleep(0.01)
        self.assertFalse(first.done() or second.done())  # both wait for the job to end
        release.set()
        self.assertEqual((await first).state, "stopped")
        self.assertEqual((await second).state, "stopped")
        self.assertEqual(self.worker.cancels, 1)
        self.assertEqual([s.state for s in self.finished], ["stopped"])

    async def test_stop_names_the_job(self) -> None:
        self.worker.hold = asyncio.Event()
        self.jobs.start("g")
        self.assertIsNone(await self.jobs.stop("job-7"))
        self.assertEqual(self.jobs.running_job_id, "job-1")
        self.assertEqual((await self.jobs.stop("job-1")).state, "stopped")

    async def test_a_cancelled_stop_does_not_cancel_the_job_twice(self) -> None:
        release = asyncio.Event()

        class SlowStopWorker(FakeWorker):
            async def run(self, job_id: str, goal: str, on_step: OnStep, *, access: Access) -> WorkerResult:
                try:
                    await asyncio.get_running_loop().create_future()
                finally:
                    await release.wait()  # cleanup that takes a while, like a tool thread finishing
                raise AssertionError("unreachable")

        jobs = JobManager(SlowStopWorker(), on_task=self.on_task, on_finished=self.on_finished, clock=self.clock)
        jobs.start("g")
        await asyncio.sleep(0)
        stopping = asyncio.ensure_future(jobs.stop())
        await asyncio.sleep(0.01)
        stopping.cancel()
        release.set()
        await until(lambda: self.finished)
        self.assertEqual(self.finished[0].state, "stopped")

    async def test_close_stops_the_running_job(self) -> None:
        self.worker.hold = asyncio.Event()
        self.jobs.start("g")
        await self.jobs.close()
        self.assertEqual(self.finished[0].state, "stopped")

    async def test_failing_callbacks_are_logged_and_the_job_goes_on(self) -> None:
        async def broken(_: Any) -> None:
            raise ConnectionError("client gone")

        self.worker.steps = [Step("list_dir", "list .", 0.0)]
        jobs = JobManager(self.worker, on_task=broken, on_finished=broken, clock=self.clock)
        with self.assertLogs("jarvis.worker.jobs", logging.ERROR) as logs:
            jobs.start("g")
            await until(lambda: jobs.running_job_id is None)
            await asyncio.sleep(0)
        self.assertEqual(jobs.snapshot().state, "done")
        self.assertEqual(len([line for line in logs.output if "callback failed" in line]), 4)  # started, note, done, finished

    async def test_no_job_yet(self) -> None:
        self.assertIsNone(self.jobs.snapshot())
        self.assertIsNone(self.jobs.running_job_id)
        self.assertIsNone(await self.jobs.stop())

    async def test_bad_goals_are_rejected(self) -> None:
        for goal in ("", "   ", "x" * 1001, None):
            with self.subTest(goal=goal), self.assertRaises(ValueError):
                self.jobs.start(goal)  # type: ignore[arg-type]
        self.assertIsNone(self.jobs.snapshot())
        self.assertEqual(self.jobs.start("x" * 1000), "job-1")
        await until(lambda: self.finished)


SCOPE = WriteScope(("/Users/me/code/parser",), False)


class WriteJobsTest(unittest.IsolatedAsyncioTestCase):
    """Write jobs: waiting for consent, every way the wait ends, the undo offer and the undo itself."""

    def setUp(self) -> None:
        self.worker = FakeWorker(SCOPE)
        self.clock = Clock()
        self.events: list[TaskEvent] = []
        self.finished: list[JobSnapshot] = []
        self.asked: list[JobSnapshot] = []
        self.answer: asyncio.Future[bool] | None = None
        self.jobs = JobManager(
            self.worker, on_task=self.on_task, on_finished=self.on_finished, consent=self.consent, clock=self.clock
        )

    async def asyncTearDown(self) -> None:
        await self.jobs.close()

    async def on_task(self, event: TaskEvent) -> None:
        schema.validate("brain", event.message())
        self.events.append(event)

    async def on_finished(self, snapshot: JobSnapshot) -> None:
        self.finished.append(snapshot)

    async def consent(self, snapshot: JobSnapshot) -> Approved | None:
        self.asked.append(snapshot)
        self.answer = asyncio.get_running_loop().create_future()
        return "click" if await self.answer else None

    def messages(self) -> list[dict[str, Any]]:
        return [event.message() for event in self.events]

    async def waiting(self, goal: str = "fix the failing test") -> str:
        job_id = self.jobs.start(goal, "write")
        await until(lambda: self.answer is not None)
        return job_id

    async def test_a_manager_of_the_next_session_numbers_on_and_each_write_job_has_its_own_snapshot(self) -> None:
        numbers = itertools.count(1)
        self.jobs = JobManager(self.worker, on_task=self.on_task, on_finished=self.on_finished, consent=self.consent, clock=self.clock, job_numbers=numbers)
        self.assertEqual(await self.waiting(), "job-1")
        self.answer.set_result(True)
        await until(lambda: len(self.finished) == 1)
        self.assertTrue(self.finished[0].undo)
        # The settings are applied: a new session, a new manager, the same counter.
        self.jobs = JobManager(self.worker, on_task=self.on_task, on_finished=self.on_finished, consent=self.consent, clock=self.clock, job_numbers=numbers)
        self.answer = None
        self.worker.snapshot_taken = False  # this job fails before its snapshot
        self.worker.error = WorkerFailed("the sandbox failed", cost_usd=0.0)
        self.assertEqual(await self.waiting(), "job-2")
        self.answer.set_result(True)
        await until(lambda: len(self.finished) == 2)
        self.assertEqual((self.finished[1].job_id, self.finished[1].state, self.finished[1].undo), ("job-2", "failed", False))
        self.worker.snapshot_taken = True
        self.assertEqual(self.worker.undo_id("job-1"), "undo-job-1")

    async def test_an_allowed_job_waits_then_runs_and_offers_undo(self) -> None:
        self.worker.steps = [Step("run_command", "run: make test", 0.02)]
        job_id = await self.waiting()
        self.assertEqual((job_id, self.jobs.waiting_job_id, self.jobs.running_job_id), ("job-1", "job-1", None))
        snapshot = self.jobs.snapshot()
        self.assertEqual((snapshot.state, snapshot.access, snapshot.undo), ("waiting", "write", False))
        self.assertEqual(self.asked[0].goal, "fix the failing test")
        self.assertEqual(self.worker.runs, [])  # nothing runs before the click
        self.clock.now = 130.0  # the user took 30 s to click
        self.answer.set_result(True)
        await until(lambda: self.finished)
        self.assertEqual(self.worker.accesses, ["write"])
        self.assertEqual(self.messages(), [
            {"type": "task", "job_id": "job-1", "phase": "waiting", "text": "fix the failing test", "cost_usd": 0.0, "access": "write"},
            {"type": "task", "job_id": "job-1", "phase": "started", "text": "fix the failing test", "cost_usd": 0.0, "access": "write", "approval": "click"},
            {"type": "task", "job_id": "job-1", "phase": "note", "text": "run: make test", "cost_usd": 0.02},
            {"type": "task", "job_id": "job-1", "phase": "done", "text": self.worker.summary, "cost_usd": 0.042, "undo": True},
        ])
        (done,) = self.finished
        self.assertEqual((done.state, done.undo, done.elapsed_s), ("done", True, 0.0))  # timed from the click
        self.assertEqual(done.status()["access"], "write")

    async def test_a_denied_job_ends_stopped_as_not_allowed_and_never_runs(self) -> None:
        await self.waiting()
        self.answer.set_result(False)
        await until(lambda: self.finished)
        self.assertEqual(self.worker.runs, [])
        self.assertEqual([(e.phase, e.text) for e in self.events], [
            ("waiting", "fix the failing test"), ("stopped", NOT_ALLOWED_TEXT),
        ])
        (snapshot,) = self.finished
        self.assertEqual((snapshot.state, snapshot.reason, snapshot.undo), ("stopped", NOT_ALLOWED, False))
        self.assertIsNone(self.jobs.waiting_job_id)

    async def test_a_stop_while_waiting_cancels_the_question_and_does_not_claim_a_refusal(self) -> None:
        await self.waiting()
        snapshot = await self.jobs.stop()
        self.assertTrue(self.answer.cancelled())  # the session's card is closed by the cancel
        # The user never answered: stop_task or a shutdown is not "the user did not allow it".
        self.assertEqual((snapshot.state, snapshot.reason), ("stopped", STOPPED_WAITING))
        self.assertEqual(self.events[-1].text, STOPPED_WAITING_TEXT)
        self.assertNotEqual(STOPPED_WAITING, NOT_ALLOWED)
        self.assertEqual(self.worker.runs, [])

    async def test_a_stop_right_after_start_still_reports_waiting_first(self) -> None:
        self.jobs.start("g", "write")
        snapshot = await self.jobs.stop()
        self.assertEqual(snapshot.state, "stopped")
        self.assertEqual([e.phase for e in self.events], ["waiting", "stopped"])

    async def test_a_failing_consent_callback_means_not_allowed(self) -> None:
        async def broken(_: JobSnapshot) -> bool:
            raise RuntimeError("bug")

        jobs = JobManager(self.worker, on_task=self.on_task, on_finished=self.on_finished, consent=broken, clock=self.clock)
        with self.assertLogs("jarvis.worker.jobs", "ERROR"):
            jobs.start("g", "write")
            await until(lambda: self.finished)
        self.assertEqual((self.finished[0].state, self.finished[0].reason), ("stopped", NOT_ALLOWED))
        self.assertEqual(self.worker.runs, [])

    async def test_one_job_at_a_time_also_while_one_waits(self) -> None:
        await self.waiting()
        for access in ("write", "read"):
            with self.subTest(access), self.assertRaises(JobBusy) as caught:
                self.jobs.start("second", access)
            self.assertEqual(caught.exception.job_id, "job-1")
        self.answer.set_result(False)
        await until(lambda: self.finished)
        self.assertEqual(self.jobs.start("next", "read"), "job-2")

    async def test_a_write_job_needs_write_access_and_a_consent_callback(self) -> None:
        read_only = JobManager(FakeWorker(), on_task=self.on_task, on_finished=self.on_finished)
        self.assertIsNone(read_only.write_scope)
        with self.assertRaisesRegex(ValueError, "write access is off"):
            read_only.start("g", "write")
        with self.assertRaisesRegex(ValueError, "access must be one of"):
            self.jobs.start("g", "admin")  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "need a consent callback"):
            JobManager(FakeWorker(SCOPE), on_task=self.on_task, on_finished=self.on_finished)
        self.assertEqual(self.jobs.write_scope, SCOPE)

    async def test_a_write_job_that_fails_or_is_stopped_still_offers_undo(self) -> None:
        self.worker.error = WorkerFailed("the worker ran out of time after 1200 seconds")
        await self.waiting()
        self.answer.set_result(True)
        await until(lambda: self.finished)
        self.assertEqual(self.messages()[-1]["undo"], True)
        self.worker.error = None
        self.worker.hold = asyncio.Event()
        self.answer = None
        await self.waiting("second")
        self.answer.set_result(True)
        await until(lambda: self.jobs.running_job_id == "job-2")
        stopped = await self.jobs.stop()
        self.assertEqual((stopped.state, stopped.reason, stopped.undo), ("stopped", STOPPED_TEXT, True))

    async def test_no_undo_without_a_snapshot(self) -> None:
        self.worker.snapshot_taken = False  # the snapshot failed, so the job failed before any change
        await self.waiting()
        self.answer.set_result(True)
        await until(lambda: self.finished)
        self.assertNotIn("undo", self.messages()[-1])
        with self.assertRaisesRegex(UndoError, "job-1 has no changes that can be undone"):
            await self.jobs.undo("job-1")

    async def test_undo_restores_once_and_sends_undone(self) -> None:
        await self.waiting()
        self.answer.set_result(True)
        await until(lambda: self.finished)
        await self.jobs.undo("job-1")
        self.assertEqual(self.worker.undone, ["undo-job-1"])
        self.assertEqual(self.messages()[-1], {
            "type": "task", "job_id": "job-1", "phase": "undone", "cost_usd": 0.042,
            "text": "Undone: /Users/me/code/parser restored, its changed content kept in /Users/me/code/parser.before-undo-20261219T103000Z.",
        })
        self.assertFalse(self.jobs.snapshot().undo)
        with self.assertRaisesRegex(UndoError, "no changes that can be undone"):
            await self.jobs.undo("job-1")

    async def test_undo_refusals(self) -> None:
        with self.assertRaisesRegex(UndoError, "job-1 is not the last job"):
            await self.jobs.undo("job-1")
        await self.waiting()
        with self.assertRaisesRegex(UndoError, "job-1 is still active"):
            await self.jobs.undo("job-1")
        self.answer.set_result(True)
        await until(lambda: self.finished)
        with self.assertRaisesRegex(UndoError, "job-7 is not the last job"):
            await self.jobs.undo("job-7")
        self.worker.undo_gate = asyncio.Event()
        first = asyncio.ensure_future(self.jobs.undo("job-1"))
        await asyncio.sleep(0.01)
        with self.assertRaisesRegex(UndoError, "an undo is already running"):
            await self.jobs.undo("job-1")
        self.worker.undo_gate.set()
        await first

    async def test_no_job_starts_while_an_undo_runs(self) -> None:
        await self.waiting()
        self.answer.set_result(True)
        await until(lambda: self.finished)
        self.worker.undo_gate = asyncio.Event()
        undo = asyncio.ensure_future(self.jobs.undo("job-1"))
        await asyncio.sleep(0.01)
        for access in ("read", "write"):
            with self.subTest(access=access), self.assertRaises(UndoRunning) as raised:
                self.jobs.start("look again", access)
            self.assertEqual(raised.exception.job_id, "job-1")
        self.assertTrue(self.jobs.undoing)
        self.worker.undo_gate.set()
        await undo
        self.assertFalse(self.jobs.undoing)
        self.assertEqual(self.events[-1].phase, "undone")  # the last job's answer, not a new job's
        self.jobs.start("look again", "read")

    async def test_job_numbers_come_from_the_given_counter(self) -> None:
        numbers = itertools.count(1)
        first = JobManager(FakeWorker(), on_task=self.on_task, on_finished=self.on_finished, clock=self.clock, job_numbers=numbers)
        self.assertEqual(first.start("one"), "job-1")
        await until(lambda: len(self.finished) == 1)
        # A manager of the next session goes on from the same counter, so no id repeats in the process.
        second = JobManager(FakeWorker(), on_task=self.on_task, on_finished=self.on_finished, clock=self.clock, job_numbers=numbers)
        self.assertEqual(second.start("two"), "job-2")
        await until(lambda: len(self.finished) == 2)
        self.assertEqual(second.start("three"), "job-3")
        await second.close()

    async def test_a_failed_restore_keeps_the_undo_offer(self) -> None:
        await self.waiting()
        self.answer.set_result(True)
        await until(lambda: self.finished)
        self.worker.undo_error = UndoError("a write job or a restore is running")
        with self.assertRaisesRegex(UndoError, "a write job or a restore is running"):
            await self.jobs.undo("job-1")
        self.assertTrue(self.jobs.snapshot().undo)
        self.worker.undo_error = None
        await self.jobs.undo("job-1")
        self.assertEqual(self.events[-1].phase, "undone")

    async def test_a_read_job_never_asks_and_offers_no_undo(self) -> None:
        self.jobs.start("g")
        await until(lambda: self.finished)
        self.assertEqual(self.asked, [])
        self.assertEqual([m.get("access") for m in self.messages()], ["read", None])
        self.assertNotIn("undo", self.messages()[-1])
        self.assertEqual(self.worker.accesses, ["read"])


if __name__ == "__main__":
    unittest.main()


class FakeControl:
    """ControlRunner for tests: reports its steps, then waits until released, ends as scripted, or watches the stop flag."""

    def __init__(self, *, dry_run: bool = False, mode: ControlMode | None = None) -> None:
        self.dry_run = dry_run
        self.mode: ControlMode = mode or ("dry-run" if dry_run else "drive")
        self.targets: list[str | None] = []  # the app names resolve_target was asked for
        self.cursor: OnCursor | None = None
        self.steps: list[Step] = []
        self.hold: asyncio.Event | None = None
        self.error: Exception | None = None
        self.stop_flags: list[threading.Event] = []
        self.flag_at_cancel: bool | None = None

    async def resolve_target(self, app: str | None) -> ControlTarget | None:
        self.targets.append(app)
        if self.mode != "background":
            return None
        return ControlTarget("com.example.Notes" if app is None else f"com.example.{app}", app or "Notes", 501)

    async def run(
        self, job_id: str, goal: str, on_step: OnStep, *, stop: threading.Event, target: ControlTarget | None, on_cursor: OnCursor | None,
    ) -> WorkerResult:
        assert (self.mode == "background") == (target is not None)
        self.cursor = on_cursor
        self.stop_flags.append(stop)
        for step in self.steps:
            await on_step(step)
        if self.hold is not None:
            try:
                await self.hold.wait()
            except asyncio.CancelledError:
                self.flag_at_cancel = stop.is_set()
                raise
        if self.error is not None:
            raise self.error
        return WorkerResult("I filled in the form.", (), Usage(input_tokens=10), cost_usd=0.2, turns=3)


class ControlJobsTest(unittest.IsolatedAsyncioTestCase):
    """Control jobs: consent first, the stop flag set before the cancel, the takeover, no undo."""

    def setUp(self) -> None:
        self.worker = FakeWorker()
        self.control = FakeControl()
        self.events: list[TaskEvent] = []
        self.finished: list[JobSnapshot] = []
        self.answer: asyncio.Future[bool] | None = None
        self.jobs = JobManager(
            self.worker, on_task=self.on_task, on_finished=self.on_finished, consent=self.consent, control=self.control, clock=Clock()
        )

    async def asyncTearDown(self) -> None:
        await self.jobs.close()

    async def on_task(self, event: TaskEvent) -> None:
        schema.validate("brain", event.message())
        self.events.append(event)

    async def on_finished(self, snapshot: JobSnapshot) -> None:
        self.finished.append(snapshot)

    async def consent(self, snapshot: JobSnapshot) -> Approved | None:
        self.answer = asyncio.get_running_loop().create_future()
        return "click" if await self.answer else None

    async def allowed(self) -> None:
        job_id = self.jobs.start("fill in the form", "control")
        await until(lambda: self.answer is not None)
        self.assertEqual(self.jobs.waiting_job_id, job_id)
        self.assertFalse(self.jobs.control_running)  # waiting: the page may still answer the card
        assert self.answer is not None
        self.answer.set_result(True)

    async def test_a_control_job_waits_for_consent_then_runs_on_the_control_runner(self) -> None:
        self.control.steps = [Step("left_click", "click at 640, 415", 0.1)]
        await self.allowed()
        await until(lambda: self.finished)
        self.assertEqual([(e.phase, e.access) for e in self.events][:2], [("waiting", "control"), ("started", "control")])
        self.assertEqual(self.worker.runs, [])
        (done,) = self.finished
        self.assertEqual((done.state, done.summary, done.access, done.undo, done.cost_usd), ("done", "I filled in the form.", "control", False, 0.2))

    async def test_stop_sets_the_flag_before_the_cancel(self) -> None:
        self.control.hold = asyncio.Event()
        await self.allowed()
        await until(lambda: self.control.stop_flags)
        self.assertTrue(self.jobs.control_running)
        snapshot = await self.jobs.stop()
        assert snapshot is not None
        self.assertTrue(self.control.flag_at_cancel)
        self.assertEqual((snapshot.state, snapshot.reason), ("stopped", STOPPED_TEXT))
        self.assertFalse(self.jobs.control_running)

    async def test_the_users_takeover_and_a_flag_stop_end_it_as_stopped(self) -> None:
        self.control.error = UserTookOver(TAKEOVER_REASON, cost_usd=0.05)
        await self.allowed()
        await until(lambda: self.finished)
        self.assertEqual((self.finished[0].state, self.finished[0].reason, self.finished[0].cost_usd), ("stopped", TAKEOVER_REASON, 0.05))
        self.assertEqual(self.events[-1].text, TAKEN_OVER_TEXT)
        self.control.error = ControlStopped("stopped")
        self.answer = None
        await self.allowed()
        await until(lambda: len(self.finished) == 2)
        self.assertEqual((self.finished[1].state, self.finished[1].reason), ("stopped", STOPPED_TEXT))

    async def test_a_dry_run_marks_the_opening_messages_the_snapshot_and_the_status(self) -> None:
        self.assertFalse(self.jobs.control_dry_run)
        self.control.dry_run = True
        self.assertTrue(self.jobs.control_dry_run)
        await self.allowed()
        await until(lambda: self.finished)
        messages = [event.message() for event in self.events]
        self.assertEqual(
            [(m["phase"], m.get("access"), m.get("dry_run")) for m in messages],
            [("waiting", "control", True), ("started", "control", True), ("done", None, None)],
        )
        (done,) = self.finished
        self.assertTrue(done.dry_run)
        self.assertTrue(done.status()["dry_run"])
        # A read job of the same brain is no dry run.
        self.jobs.start("read the notes")
        await until(lambda: len(self.finished) == 2)
        self.assertFalse(self.finished[1].dry_run)
        self.assertNotIn("dry_run", self.finished[1].status())
        self.assertTrue(all("dry_run" not in event.message() for event in self.events if event.job_id == "job-2"))

    async def test_a_drive_job_carries_no_dry_run_field(self) -> None:
        await self.allowed()
        await until(lambda: self.finished)
        self.assertTrue(all("dry_run" not in event.message() for event in self.events))
        self.assertFalse(self.finished[0].dry_run)
        self.assertNotIn("dry_run", self.finished[0].status())

    async def test_without_a_runner_control_is_refused(self) -> None:
        jobs = JobManager(FakeWorker(), on_task=self.on_task, on_finished=self.on_finished)
        self.assertFalse(jobs.control_offered)
        with self.assertRaisesRegex(ValueError, "control jobs are off"):
            jobs.start("g", "control")
        with self.assertRaisesRegex(ValueError, "need a consent callback"):
            JobManager(FakeWorker(), on_task=self.on_task, on_finished=self.on_finished, control=FakeControl())
        self.assertTrue(self.jobs.control_offered)
