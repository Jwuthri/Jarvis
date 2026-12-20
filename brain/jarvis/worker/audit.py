"""The worker's append-only audit log: one JSON line per job start, job end, tool call, write tool
call (write, edit, command), control job action, undo snapshot or restore, and applied settings.

Files are ``<directory>/YYYY-MM-DD.jsonl`` (the date of the injected clock), mode 0600, in a directory
of mode 0700. Every string is redacted before it is written, and file content is never written: a
tool call is recorded by its arguments, its verdict, the size of its result and its error. Every line
carries ``run``, the start time and process id of the brain that wrote it: job ids restart at job-1
in every process, so the id alone does not tell two jobs of one day apart.

A write that fails raises OSError, and the job then fails: a worker that cannot be audited stops.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from jarvis.worker.redact import redact

if TYPE_CHECKING:
    from jarvis.worker.write_tools import WriteAudit

Verdict = Literal["allowed", "denied", "error"]
# A control job's action: also "dry_run", an action a dry run passed every guard for and did not perform.
ControlVerdict = Literal["allowed", "denied", "error", "dry_run"]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _redacted(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {str(key): _redacted(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redacted(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact(repr(value))


class AuditLog:
    def __init__(self, directory: Path, *, clock: Callable[[], datetime] = utc_now) -> None:
        self.directory = directory.expanduser()
        self._clock = clock
        self.run = f"{clock():%Y%m%dT%H%M%SZ}-{os.getpid()}"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700)  # mkdir's mode is reduced by the umask and ignored for an existing folder

    def job_start(self, job_id: str, *, goal: str, model: str, roots: list[str], access: str) -> None:
        """``roots`` are the readable roots; ``access`` is "read" or "write" (a write job's roots are in its undo line)."""
        self._write({"event": "job_start", "job_id": job_id, "access": access, "args": {"goal": goal, "model": model, "roots": roots}})

    def job_end(
        self,
        job_id: str,
        *,
        state: str,
        turns: int,
        tool_calls: int,
        usage: dict[str, int],
        cost_usd: float,
        error: str | None = None,
    ) -> None:
        self._write(
            {
                "event": "job_end", "job_id": job_id, "state": state, "turns": turns, "tool_calls": tool_calls,
                "usage": usage, "cost_usd": cost_usd, "error": error,
            }
        )

    def tool_call(
        self, job_id: str, *, tool: str, args: Any, verdict: Verdict, bytes_returned: int, error: str | None = None
    ) -> None:
        self._write(
            {
                "event": "tool", "job_id": job_id, "tool": tool, "args": args, "verdict": verdict,
                "bytes": bytes_returned, "error": error,
            }
        )

    def write_call(self, job_id: str, record: WriteAudit) -> None:
        """One write, edit or command of a write job: the path or the command, never content or output."""
        self._write(
            {
                "event": "write", "job_id": job_id, "tool": record.tool, "target": record.target,
                "verdict": record.verdict, "bytes": record.bytes, "exit_code": record.exit_code,
                "timed_out": record.timed_out, "error": record.error,
            }
        )

    def control_action(
        self,
        job_id: str,
        *,
        kind: str,
        verdict: ControlVerdict,
        frontmost: str | None,
        coordinates: list[list[int]] | None = None,
        points: list[list[float]] | None = None,
        keys: list[str] | None = None,
        text_length: int | None = None,
        error: str | None = None,
        via: str | None = None,
    ) -> None:
        """One action of a control job: model ``coordinates`` (screenshot pixels), screen ``points``, key
        names and the length of typed text, and in background mode ``via``, how it reached the app
        (accessibility, events, or Jarvis's cursor only). Never a screenshot and never the typed text."""
        record: dict[str, Any] = {
            "event": "control", "job_id": job_id, "kind": kind, "verdict": verdict, "frontmost": frontmost,
            "coordinates": coordinates, "points": points, "keys": keys, "text_length": text_length, "error": error,
        }
        if via is not None:
            record["via"] = via
        self._write(record)

    def undo(self, event: Literal["snapshot", "restore"], *, undo_id: str, roots: list[str], entries: int = 0, size: int = 0) -> None:
        """An undo snapshot taken before a write job, or a restore of one."""
        self._write({"event": f"undo_{event}", "undo_id": undo_id, "roots": roots, "entries": entries, "bytes": size})

    def settings_applied(self, revision: int, changed: list[str], widening: list[str]) -> None:
        """Settings applied from the settings screen: the new revision, the field paths that changed and the
        lines the user confirmed (paths and model ids, never a secret)."""
        self._write({"event": "settings_applied", "revision": revision, "changed": changed, "widening": widening})

    def _write(self, record: dict[str, Any]) -> None:
        now = self._clock()
        line = json.dumps({"time": now.isoformat(), "run": self.run, **_redacted(record)}, ensure_ascii=False, sort_keys=False) + "\n"
        path = self.directory / f"{now:%Y-%m-%d}.jsonl"
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            data = memoryview(line.encode("utf-8"))
            while data:
                data = data[os.write(fd, data) :]
        finally:
            os.close(fd)
