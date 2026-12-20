"""JobManager: one worker job at a time, its notes, its client messages, its last result and its undo.

Ids are "job-1", "job-2", ... from a counter of the brain process (``job_numbers``), shared by every
manager the process builds, so an id never repeats within the process. A job runs in its own asyncio task: it outlives the voice session and a client reconnect, and its last
result is kept for task_status. ``stop()`` lets the job announce itself, cancels its task once and
waits for it; a file tool running at that moment stops at its next file, a command at once.

A job has an access mode. A "read" job starts at once. A "write" job and a "control" job (the screen,
mouse and keyboard of this Mac, run by ``control`` instead of the file worker) first wait: the manager
awaits ``consent`` (the session asks the user with a click-only confirmation card), and only a True
answer lets it run. A False answer or a failure of ``consent`` ends the job "stopped" with the reason
NOT_ALLOWED; a stop while it waits (stop_task, the brain's shutdown) ends it "stopped" with the
reason STOPPED_WAITING. Either way its worker never runs.

Every job has a stop flag. ``stop()`` sets it before it cancels the job's task: a control job checks it
before every action and between the events of one action, so it ends within one action and releases
anything it holds. A control job the user took over (they moved the mouse) ends "stopped" with the
reason TAKEOVER_REASON. A control job of a dry-run ``control`` runner (``dry_run``) is marked so in its
task messages and snapshots: it shows what it would do and posts no input event.

Two callbacks report to the session. ``on_task`` gets every TaskEvent, in order: "started" for a
read job, or "waiting" and then "started" once allowed for a write job; one "note" per tool call;
then exactly one of "done", "failed" or "stopped"; and later "undone" if the user undid the job's
changes. ``on_finished`` gets the final JobSnapshot once the job has ended. A callback that raises is
logged with its traceback; the job goes on.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import itertools
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from jarvis.control.guards import TAKEOVER_REASON
from jarvis.control.loop import ControlStopped, UserTookOver
from jarvis.tools.look import cap_answer
from jarvis.worker.agent import (
    ACCESS_MODES,
    UNEXPECTED_FAILURE,
    Access,
    OnStep,
    Step,
    Worker,
    WorkerFailed,
    WorkerResult,
    WriteScope,
)
from jarvis.worker.undo import UndoError

log = logging.getLogger(__name__)

JobState = Literal["waiting", "running", "done", "failed", "stopped"]
TaskPhase = Literal["waiting", "started", "note", "done", "failed", "stopped", "undone"]
ACTIVE_STATES = ("waiting", "running")
END_PHASES = ("done", "failed", "stopped")

GOAL_MAX_CHARS = 1000
NOTES_KEPT = 5
NOTE_MAX_CHARS = 120
STARTED_TEXT_MAX_CHARS = 120
STOPPED_TEXT = "Stopped"
NOT_ALLOWED = "not allowed"
NOT_ALLOWED_TEXT = "Not allowed: the user did not click Allow."
STOPPED_WAITING = "stopped before it started"
STOPPED_WAITING_TEXT = "Stopped before it started."
TAKEN_OVER_TEXT = "Stopped: you moved the mouse."
# Access modes that wait for the user's click on Allow before the job runs.
CONSENT_ACCESS: tuple[Access, ...] = ("write", "control")


class JobBusy(Exception):
    """A job is already waiting or running; ``job_id`` names it."""

    def __init__(self, job_id: str) -> None:
        super().__init__(f"job {job_id} is still active")
        self.job_id = job_id


class UndoRunning(Exception):
    """The changes of job ``job_id`` are being undone; no job starts until that has finished."""

    def __init__(self, job_id: str) -> None:
        super().__init__(f"the changes of {job_id} are being undone")
        self.job_id = job_id


@dataclass(frozen=True, slots=True)
class TaskEvent:
    job_id: str
    phase: TaskPhase
    text: str
    cost_usd: float  # the estimate so far
    access: Access
    undo: bool = False  # on an end phase: the job's write roots can be restored with task.undo
    dry_run: bool = False  # a control job that only shows what it would do

    def message(self) -> dict[str, Any]:
        """The protocol's "task" message. ``access`` (and ``dry_run`` for a dry run) goes on the phases that
        open a job, ``undo`` on an end phase that offers it."""
        message: dict[str, Any] = {
            "type": "task", "job_id": self.job_id, "phase": self.phase, "text": self.text, "cost_usd": round(self.cost_usd, 6),
        }
        if self.phase in ("waiting", "started"):
            message["access"] = self.access
            if self.dry_run:
                message["dry_run"] = True
        if self.undo:
            message["undo"] = True
        return message


@dataclass(frozen=True, slots=True)
class JobSnapshot:
    job_id: str
    goal: str
    state: JobState
    elapsed_s: float
    steps: int  # tool calls made
    notes: tuple[str, ...]  # the last NOTES_KEPT notes, oldest first
    cost_usd: float
    summary: str | None = None  # when done
    reason: str | None = None  # when failed or stopped
    access: Access = "read"
    undo: bool = False  # the job's write roots can still be restored with task.undo
    dry_run: bool = False  # a control job that only shows what it would do

    def status(self) -> dict[str, Any]:
        """The task_status result for the voice model."""
        status: dict[str, Any] = {
            "job_id": self.job_id, "state": self.state, "access": self.access, "elapsed_s": self.elapsed_s,
            "steps": self.steps, "notes": list(self.notes),
        }
        if self.dry_run:
            status["dry_run"] = True
        if self.summary is not None:
            status["summary"] = self.summary
        if self.reason is not None:
            status["reason"] = self.reason
        return status


class ControlRunner(Protocol):
    @property
    def dry_run(self) -> bool:
        """Whether its jobs only show what they would do and post no input event."""
        ...

    async def run(self, job_id: str, goal: str, on_step: OnStep, *, stop: threading.Event) -> WorkerResult:
        """Do one control job. Raises ControlStopped, UserTookOver or WorkerFailed; a cancel ends it within one action."""
        ...


OnTask = Callable[[TaskEvent], Awaitable[None]]
OnFinished = Callable[[JobSnapshot], Awaitable[None]]
Consent = Callable[[JobSnapshot], Awaitable[bool]]


@dataclass(slots=True)
class _Job:
    id: str
    goal: str
    access: Access
    started: float  # when it was created, then when it was allowed (write jobs)
    dry_run: bool = False
    state: JobState = "running"
    ended: float | None = None
    steps: int = 0
    notes: deque[str] = field(default_factory=lambda: deque(maxlen=NOTES_KEPT))
    cost_usd: float = 0.0
    summary: str | None = None
    reason: str | None = None
    undo_id: str | None = None  # the snapshot task.undo would restore; None once used, or when there is none
    task: asyncio.Task[None] | None = None
    announced: asyncio.Event = field(default_factory=asyncio.Event)  # set once "started" or "waiting" was sent
    cancel_sent: bool = False
    stop: threading.Event = field(default_factory=threading.Event)  # set by stop() before the cancel


class JobManager:
    def __init__(
        self,
        worker: Worker,
        *,
        on_task: OnTask,
        on_finished: OnFinished,
        consent: Consent | None = None,
        control: ControlRunner | None = None,
        clock: Callable[[], float] = time.monotonic,
        job_numbers: Iterator[int] | None = None,
    ) -> None:
        """``control`` runs control jobs; without it only read (and write) jobs can start. ``consent`` asks
        the user to allow a write or control job; it is required when either can run. ``job_numbers``
        gives the job numbers (None: a counter of this manager's own, from 1)."""
        if (worker.write_scope is not None or control is not None) and consent is None:
            raise ValueError("write and control jobs need a consent callback")
        self._worker = worker
        self._control = control
        self._on_task = on_task
        self._on_finished = on_finished
        self._consent = consent
        self._clock = clock
        self._job_numbers = itertools.count(1) if job_numbers is None else job_numbers
        self._job: _Job | None = None  # the active job, or the last one
        self._undoing = False

    @property
    def write_scope(self) -> WriteScope | None:
        """What write jobs may change, or None when only read jobs can run."""
        return self._worker.write_scope

    @property
    def control_offered(self) -> bool:
        """Whether control jobs can run in this brain."""
        return self._control is not None

    @property
    def control_dry_run(self) -> bool:
        """Whether control jobs run in this brain as a dry run (False when they are off)."""
        return self._control is not None and self._control.dry_run

    @property
    def control_running(self) -> bool:
        """Whether a control job is running now (not waiting for Allow): it may be using the mouse and keyboard."""
        job = self._job
        return job is not None and job.access == "control" and job.state == "running"

    @property
    def undoing(self) -> bool:
        """Whether the changes of the last job are being undone now."""
        return self._undoing

    @property
    def running_job_id(self) -> str | None:
        job = self._job
        return job.id if job is not None and job.state == "running" else None

    @property
    def waiting_job_id(self) -> str | None:
        job = self._job
        return job.id if job is not None and job.state == "waiting" else None

    def snapshot(self) -> JobSnapshot | None:
        """The active job, or the last one; None when there has never been a job."""
        return None if self._job is None else self._snapshot(self._job)

    def start(self, goal: str, access: Access = "read") -> str:
        """Start a job in the background and return its id: a read job runs at once, a write job waits
        for consent. Raises JobBusy, UndoRunning, or ValueError for a bad goal or an access mode this brain lacks."""
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("the goal must be a non-empty string")
        if len(goal) > GOAL_MAX_CHARS:
            raise ValueError(f"the goal is longer than {GOAL_MAX_CHARS} characters")
        if access not in ACCESS_MODES:
            raise ValueError(f"the access must be one of {', '.join(ACCESS_MODES)}")
        if access == "write" and self.write_scope is None:
            raise ValueError("write access is off in this brain: jobs can only read")
        if access == "control" and self._control is None:
            raise ValueError("control jobs are off in this brain")
        job = self._job
        if job is not None and job.state in ACTIVE_STATES:
            raise JobBusy(job.id)
        if self._undoing:
            # A new job would read or change the roots while they are swapped, and the client would
            # no longer show the job whose undo is about to finish.
            assert job is not None
            raise UndoRunning(job.id)
        job = _Job(
            f"job-{next(self._job_numbers)}", goal.strip(), access, self._clock(), dry_run=access == "control" and self.control_dry_run,
            state="waiting" if access in CONSENT_ACCESS else "running",
        )
        self._job = job
        job.task = asyncio.get_running_loop().create_task(self._run(job), name=job.id)
        log.info("job %s %s: %s access, goal of %d characters", job.id, job.state, access, len(job.goal))
        return job.id

    async def stop(self, job_id: str | None = None) -> JobSnapshot | None:
        """Stop the active job (only if it is ``job_id``, when given) and wait until it has ended. A
        waiting job ends as stopped before it started.

        Returns its final snapshot, or None when no such job is active.
        """
        job = self._job
        if job is None or job.state not in ACTIVE_STATES or (job_id is not None and job_id != job.id):
            return None
        assert job.task is not None
        # The job announces itself before it can be stopped, so its events always begin with "started"
        # or "waiting".
        await job.announced.wait()
        if job.state not in ACTIVE_STATES:
            return None  # it ended on its own meanwhile, and its own end was reported
        # Only the first of several overlapping stops cancels the task: a second cancel would break
        # the job out of its wait for a file tool that is still running.
        if not job.cancel_sent:
            job.cancel_sent = True
            # First the flag, which a control job checks between the events of an action posted from a
            # thread that the cancel cannot interrupt.
            job.stop.set()
            log.info("job %s: stopping", job.id)
            job.task.cancel()
        # wait() rather than awaiting the task: a cancel of stop() itself must not cancel the job.
        await asyncio.wait([job.task])
        return self._snapshot(job)

    async def undo(self, job_id: str) -> None:
        """Restore the write roots of the last job, ``job_id``, from its snapshot, then send "undone".

        Raises UndoError with a reason safe to show: not the last job, still active, nothing to undo,
        already undone, another undo running, or the restore failed.
        """
        job = self._job
        if job is None or job.id != job_id:
            raise UndoError(f"{job_id} is not the last job, so its changes cannot be undone here")
        if job.state in ACTIVE_STATES:
            raise UndoError(f"{job_id} is still active; stop it first")
        if job.undo_id is None:
            raise UndoError(f"{job_id} has no changes that can be undone")
        if self._undoing:
            raise UndoError("an undo is already running")
        self._undoing = True
        try:
            restored = await self._worker.undo(job.undo_id)
        finally:
            self._undoing = False
        job.undo_id = None
        places = "; ".join(
            f"{root} restored" + (f", its changed content kept in {kept}" if kept else "")
            for root, kept in zip(restored.roots, restored.kept)
        )
        log.info("job %s: its changes were undone", job.id)
        await self._emit(job, "undone", f"Undone: {places}.")

    async def close(self) -> None:
        """Stop the active job, if any (brain shutdown)."""
        await self.stop()

    # Internals.

    def _snapshot(self, job: _Job) -> JobSnapshot:
        end = job.ended if job.ended is not None else self._clock()
        return JobSnapshot(
            job_id=job.id, goal=job.goal, state=job.state, elapsed_s=round(max(0.0, end - job.started), 1),
            steps=job.steps, notes=tuple(job.notes), cost_usd=job.cost_usd, summary=job.summary, reason=job.reason,
            access=job.access, undo=job.undo_id is not None, dry_run=job.dry_run,
        )

    async def _run(self, job: _Job) -> None:
        opening: TaskPhase = "waiting" if job.state == "waiting" else "started"
        try:
            await self._emit(job, opening, cap_answer(job.goal, STARTED_TEXT_MAX_CHARS))
        finally:
            job.announced.set()
        try:
            if job.state == "waiting":
                if not await self._allowed(job):
                    job.reason = NOT_ALLOWED
                    await self._finish(job, "stopped", NOT_ALLOWED_TEXT)
                    return
                job.state = "running"
                job.started = self._clock()
                log.info("job %s allowed by the user", job.id)
                await self._emit(job, "started", cap_answer(job.goal, STARTED_TEXT_MAX_CHARS))
            result = await self._work(job)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None:
                current.uncancel()  # the stop is handled here; the task ends normally
            if job.state == "waiting":
                job.reason = STOPPED_WAITING
                await self._finish(job, "stopped", STOPPED_WAITING_TEXT)
            else:
                job.reason = STOPPED_TEXT
                await self._finish(job, "stopped", STOPPED_TEXT)
        except UserTookOver as exc:
            job.cost_usd = exc.cost_usd
            job.reason = TAKEOVER_REASON
            await self._finish(job, "stopped", TAKEN_OVER_TEXT)
        except ControlStopped as exc:
            job.cost_usd = exc.cost_usd
            job.reason = STOPPED_TEXT
            await self._finish(job, "stopped", STOPPED_TEXT)
        except WorkerFailed as exc:
            job.cost_usd = exc.cost_usd
            job.reason = exc.reason
            await self._finish(job, "failed", exc.reason)
        except Exception:
            log.exception("job %s: the worker failed unexpectedly", job.id)
            job.reason = UNEXPECTED_FAILURE
            await self._finish(job, "failed", UNEXPECTED_FAILURE)
        else:
            job.cost_usd = result.cost_usd
            job.summary = result.summary
            await self._finish(job, "done", result.summary)

    async def _work(self, job: _Job) -> WorkerResult:
        def on_step(step: Step) -> Awaitable[None]:
            return self._step(job, step)

        if job.access == "control":
            assert self._control is not None  # start() refuses control jobs without it
            return await self._control.run(job.id, job.goal, on_step, stop=job.stop)
        return await self._worker.run(job.id, job.goal, on_step, access=job.access)

    async def _allowed(self, job: _Job) -> bool:
        """Whether the user allowed the waiting job; a failure of the consent callback counts as no."""
        assert self._consent is not None
        try:
            allowed = await self._consent(self._snapshot(job))
        except Exception:
            log.exception("job %s: asking the user failed; the job is not allowed", job.id)
            return False
        return allowed is True

    async def _finish(self, job: _Job, state: JobState, text: str) -> None:
        if job.access == "write" and job.state == "running":
            # Also after a failure or a stop: the job may have changed files before it ended.
            job.undo_id = self._worker.undo_id(job.id)
        job.state = state
        job.ended = self._clock()
        log.info("job %s %s after %.1f s and %d tool calls", job.id, state, job.ended - job.started, job.steps)
        await self._emit(job, state, text)
        try:
            await self._on_finished(self._snapshot(job))
        except Exception:
            log.exception("job %s: the finished callback failed", job.id)

    async def _step(self, job: _Job, step: Step) -> None:
        note = cap_answer(step.note, NOTE_MAX_CHARS)
        job.steps += 1
        job.notes.append(note)
        job.cost_usd = step.cost_usd
        await self._emit(job, "note", note)

    async def _emit(self, job: _Job, phase: TaskPhase, text: str) -> None:
        undo = phase in END_PHASES and job.undo_id is not None
        try:
            await self._on_task(TaskEvent(job.id, phase, text, job.cost_usd, job.access, undo, job.dry_run))
        except Exception:
            log.exception("job %s: the task message callback failed", job.id)
