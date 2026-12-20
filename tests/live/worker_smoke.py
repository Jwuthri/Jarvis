"""Read-only worker smoke test through the real ClaudeWorkerModel. It calls the paid Anthropic API.

Usage, from the repository root (the interpreter must have the anthropic package, which finds its
own credentials; this script never reads or prints a key):

    PYTHONPATH=brain:. python -m tests.live.worker_smoke --root ~/jarvis \
        --goal "find where the frame pacing is decided in the jarvis project and explain it" \
        [--model claude-sonnet-5-5] [--n 3] [--audit-dir DIR] [--no-fallback]

Each of the --n runs is one read job through JobManager and AgentWorker, with the brain's limits,
policy, redaction and audit, and no voice session. For each run it prints the final state, the
summary (or the failure reason), every note in order, the usage, the estimated cost (list prices, an
estimate and not a bill) and the wall time. A last line gives the totals as JSON. The audit log goes
to a fresh temporary folder unless --audit-dir is given; its path is printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import statistics
import sys
import tempfile
import time
from pathlib import Path

from jarvis.worker.agent import (
    DEFAULT_WORKER_MODEL,
    Access,
    AgentWorker,
    ClaudeWorkerModel,
    OnStep,
    Usage,
    WorkerFailed,
    WorkerResult,
    WriteScope,
    worker_installed,
)
from jarvis.worker.audit import AuditLog
from jarvis.worker.jobs import JobManager, JobSnapshot, TaskEvent
from jarvis.worker.policy import ReadPolicy
from jarvis.worker.undo import Restored, UndoError


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="worker_smoke", description="Run read-only worker jobs without a voice session.")
    parser.add_argument("--root", type=Path, action="append", required=True, help="a readable folder (repeatable)")
    parser.add_argument("--goal", required=True, help="the job's goal, as the voice model would pass it")
    parser.add_argument("--model", default=DEFAULT_WORKER_MODEL, help=f"Claude model (default {DEFAULT_WORKER_MODEL})")
    parser.add_argument("--n", type=int, default=1, help="number of jobs (default 1)")
    parser.add_argument("--audit-dir", type=Path, default=None, help="audit folder (default: a new temporary folder)")
    parser.add_argument("--no-fallback", action="store_true", help="call without the server-side refusal fallback")
    args = parser.parse_args(argv)
    if args.n < 1:
        parser.error("--n must be at least 1")
    if not 1 <= len(args.goal) <= 1000:
        parser.error("--goal must have 1 to 1000 characters")
    return args


class Recorder:
    """Collects one job's task messages, its final snapshot, and the worker's usage and turns."""

    def __init__(self) -> None:
        self.events: list[TaskEvent] = []
        self.finished: asyncio.Future[JobSnapshot] = asyncio.get_running_loop().create_future()
        self.usage: Usage | None = None
        self.turns: int | None = None

    async def on_task(self, event: TaskEvent) -> None:
        self.events.append(event)
        if event.phase == "note":
            print(f"    note: {event.text}")

    async def on_finished(self, snapshot: JobSnapshot) -> None:
        self.finished.set_result(snapshot)


class RecordingWorker:
    """Keeps the AgentWorker's usage and turns, which JobManager does not expose. Read jobs only."""

    write_scope: WriteScope | None = None

    def __init__(self, worker: AgentWorker, recorder: Recorder) -> None:
        self._worker = worker
        self._recorder = recorder

    def undo_id(self, job_id: str) -> str | None:
        return None

    async def undo(self, undo_id: str) -> Restored:
        raise UndoError("this smoke test runs read jobs only")

    async def run(self, job_id: str, goal: str, on_step: OnStep, *, access: Access) -> WorkerResult:
        try:
            result = await self._worker.run(job_id, goal, on_step, access=access)
        except WorkerFailed as exc:
            self._recorder.usage = exc.usage
            raise
        self._recorder.usage = result.usage
        self._recorder.turns = result.turns
        return result


async def run(args: argparse.Namespace) -> int:
    if not worker_installed():
        print("the anthropic package is not installed in this interpreter", file=sys.stderr)
        return 2
    policy = ReadPolicy(args.root, Path.home())
    audit_dir = args.audit_dir or Path(tempfile.mkdtemp(prefix="jarvis-worker-smoke-"))
    audit = AuditLog(audit_dir)
    model = ClaudeWorkerModel(args.model, refusal_fallback=not args.no_fallback)
    print(f"roots {[str(root) for root in policy.roots]}; model {args.model}; fallback {not args.no_fallback}; audit {audit_dir}; {args.n} job(s)")
    walls: list[float] = []
    totals = {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    cost = 0.0
    failures = 0
    for trial in range(1, args.n + 1):
        recorder = Recorder()
        worker = RecordingWorker(AgentWorker(model, policy, audit), recorder)
        jobs = JobManager(worker, on_task=recorder.on_task, on_finished=recorder.on_finished)
        print(f"[{trial}] started")
        start = time.perf_counter()
        jobs.start(args.goal)
        snapshot = await recorder.finished
        wall = time.perf_counter() - start
        walls.append(wall)
        cost += snapshot.cost_usd
        print(f"[{trial}] {snapshot.state} after {wall:.1f} s, {snapshot.steps} tool calls, estimated cost ${snapshot.cost_usd:.4f}")
        if recorder.usage is not None:
            usage = recorder.usage.as_dict()
            for key, value in usage.items():
                totals[key] += value
            print(f"    turns {recorder.turns if recorder.turns is not None else '?'}, usage {json.dumps(usage)}")
        if snapshot.state == "done":
            print(f"    summary: {snapshot.summary}")
        else:
            failures += 1
            print(f"    reason: {snapshot.reason}")
    print(json.dumps({
        "model": args.model,
        "jobs": args.n,
        "failures": failures,
        "wall_s_p50": round(statistics.median(walls), 1),
        "wall_s_max": round(max(walls), 1),
        "usage_total": totals,
        "estimated_cost_usd_total": round(cost, 4),
        "audit_dir": str(audit_dir),
    }))
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    return asyncio.run(run(parse_args(sys.argv[1:] if argv is None else argv)))


if __name__ == "__main__":
    sys.exit(main())
