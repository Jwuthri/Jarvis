"""The three tools of a write job, their declarations for the model, and ``execute``, which runs one call.

- ``write_file(path, content)``: at most 200 KB of UTF-8, written to a temporary file in the same
  folder and renamed over the target; missing parent folders inside the root are created.
- ``edit_file(path, old_text, new_text)``: ``old_text`` must occur exactly once.
- ``run_command(command, timeout_s)``: ``/bin/sh -c`` inside the sandbox, in the first write root.

Every path passes WritePolicy.check; the file is then reached from its write root one folder at a
time with O_NOFOLLOW, so a symbolic link swapped in after the check is refused. Text that holds the
redaction mark is refused, so a secret the model saw as "[redacted]" is never overwritten with the
mark. Every result is redacted. A refusal or a failure is a normal result with ``is_error`` set; so is a command that exits
non-zero or runs past its timeout.

``execute`` also returns the audit record of the call: the path or the command (cut to 500
characters), the verdict, the bytes written or the size of the output, the exit code and whether it
timed out. Never file content or command output. Write it with AuditLog.write_call, not tool_call,
whose ``args`` would hold the content.
"""

from __future__ import annotations

import errno
import os
import secrets
import stat
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jarvis.worker.fs_tools import NOTE_MAX_CHARS, PATH_MAX_CHARS, ToolCancelled, ToolResult, Verdict
from jarvis.worker.policy import NOT_A_FILE, WritePolicy
from jarvis.worker.redact import REDACTED, redact
from jarvis.worker.sandbox import OUTPUT_MAX_BYTES, CommandStopped, SandboxJob

WRITE_MAX_BYTES = 200_000
EDIT_MAX_FILE_BYTES = 2_000_000
COMMAND_MAX_CHARS = 4000
COMMAND_TIMEOUT_DEFAULT_S = 60
COMMAND_TIMEOUT_MAX_S = 300
AUDIT_COMMAND_MAX_CHARS = 500
NEW_FILE_MODE = 0o644  # reduced by the brain's umask
NOT_PLAIN_FOLDER = "a folder in the path is not a plain folder (it is a file or a symbolic link)"


class _Denied(Exception):
    """The write policy refused a path. The message is the policy's short reason."""


class _Failed(Exception):
    """A bad argument or a file that cannot be changed. The message is a short reason for the model."""


@dataclass(frozen=True, slots=True)
class WriteAudit:
    """What the audit log records about one call: never content or output."""

    tool: str
    target: str  # the resolved path, or the command redacted and cut to AUDIT_COMMAND_MAX_CHARS
    verdict: Verdict
    bytes: int  # bytes written, or the size of the command's output
    exit_code: int | None = None
    timed_out: bool | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class WriteCall:
    result: ToolResult
    audit: WriteAudit


# Argument checks.

def _check_args(args: dict[str, Any], allowed: set[str]) -> None:
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise _Failed(f"unexpected argument {unknown[0]!r}")


def _string(args: dict[str, Any], name: str, *, allow_empty: bool = False) -> str:
    if name not in args:
        raise _Failed(f"the argument {name!r} is required")
    value = args[name]
    if not isinstance(value, str):
        raise _Failed(f"the argument {name!r} must be a string")
    if not allow_empty and not value:
        raise _Failed(f"the argument {name!r} must not be empty")
    return value


def _encoded(text: str, name: str) -> bytes:
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise _Failed(f"the argument {name!r} is not valid Unicode text") from None


def _no_redaction_mark(text: str, name: str) -> None:
    """The model sees secrets as REDACTED; text it writes back with that mark would replace the real
    value with the mark."""
    if REDACTED in text:
        raise _Failed(
            f"the argument {name!r} holds {REDACTED}, which stands for a hidden value; writing it would destroy "
            "that value. Change the file with edit_file around the hidden part instead"
        )


# Reaching a file without following links.

def _open_parent(policy: WritePolicy, target: Path, *, create: bool) -> int:
    """A descriptor of ``target``'s folder, reached from its write root one folder at a time with
    O_NOFOLLOW; missing folders are created when ``create`` is set."""
    root = policy.root_of(target)
    parts = target.parent.relative_to(root).parts
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(root, flags)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                raise _Failed("a folder in the path does not exist") from None
            except OSError as exc:
                # O_NOFOLLOW refuses a symbolic link with ELOOP, O_DIRECTORY a file with ENOTDIR.
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise _Denied(NOT_PLAIN_FOLDER) from None
                raise
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _replace(parent_fd: int, name: str, data: bytes, *, mode: int | None) -> None:
    """Write ``data`` to a new temporary file in the folder, then rename it over ``name``."""
    temp = f".{name}.jarvis-{secrets.token_hex(4)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(temp, flags, NEW_FILE_MODE, dir_fd=parent_fd)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
            if mode is not None:
                os.fchmod(fd, mode)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    except BaseException:
        try:
            os.unlink(temp, dir_fd=parent_fd)
        except FileNotFoundError:
            pass
        raise


def _existing(parent_fd: int, name: str) -> os.stat_result | None:
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise _Denied(NOT_A_FILE)
    return info


def _allowed(policy: WritePolicy, path: str) -> Path:
    verdict = policy.check(path, base=policy.base)
    if not verdict.allowed:
        raise _Denied(verdict.reason)
    assert verdict.path is not None
    return verdict.path


# The tools.

def write_file(policy: WritePolicy, path: str, content: str) -> tuple[str, Path, int]:
    """Create or replace a file. Returns the message, the resolved path and the bytes written."""
    data = _encoded(content, "content")
    _no_redaction_mark(content, "content")
    if len(data) > WRITE_MAX_BYTES:
        raise _Failed(f"the content is {len(data)} bytes; at most {WRITE_MAX_BYTES} bytes can be written at once")
    target = _allowed(policy, path)
    parent = _open_parent(policy, target, create=True)
    try:
        info = _existing(parent, target.name)
        _replace(parent, target.name, data, mode=None if info is None else stat.S_IMODE(info.st_mode))
    finally:
        os.close(parent)
    action = "created" if info is None else "replaced"
    return f"{action} {policy.display(target)} ({len(data)} bytes)", target, len(data)


def edit_file(policy: WritePolicy, path: str, old_text: str, new_text: str) -> tuple[str, Path, int]:
    """Replace the one occurrence of ``old_text``. Returns the message, the resolved path and the bytes written."""
    _encoded(old_text, "old_text")
    _no_redaction_mark(new_text, "new_text")
    if len(_encoded(new_text, "new_text")) > WRITE_MAX_BYTES:
        raise _Failed(f"new_text is longer than {WRITE_MAX_BYTES} bytes")
    target = _allowed(policy, path)
    parent = _open_parent(policy, target, create=False)
    try:
        info = _existing(parent, target.name)
        if info is None:
            raise _Failed("no such file")
        if info.st_size > EDIT_MAX_FILE_BYTES:
            raise _Failed(f"the file is larger than {EDIT_MAX_FILE_BYTES // 1_000_000} MB; write it whole or edit it with a command")
        fd = os.open(target.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0), dir_fd=parent)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise _Denied(NOT_A_FILE)
            raw = handle.read(EDIT_MAX_FILE_BYTES + 1)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise _Failed("the file is not UTF-8 text") from None
        count = text.count(old_text)
        if count == 0:
            raise _Failed("old_text was not found in the file")
        if count > 1:
            raise _Failed(f"old_text occurs {count} times; include more of the surrounding text so it occurs exactly once")
        start = text.index(old_text)
        updated = (text[:start] + new_text + text[start + len(old_text) :]).encode("utf-8")
        if len(raw) > EDIT_MAX_FILE_BYTES or len(updated) > EDIT_MAX_FILE_BYTES:
            raise _Failed(f"the file would be larger than {EDIT_MAX_FILE_BYTES // 1_000_000} MB")
        _replace(parent, target.name, updated, mode=stat.S_IMODE(info.st_mode))
    finally:
        os.close(parent)
    line = text.count("\n", 0, start) + 1
    return f"edited {policy.display(target)}: replaced 1 occurrence at line {line} ({len(updated)} bytes now)", target, len(updated)


def run_command(job: SandboxJob, cwd: Path, command: str, timeout_s: int, *, cancel: threading.Event) -> tuple[str, int, bool, int]:
    """Run the command in the sandbox. Returns the message, the exit code, whether it timed out and
    the size of its output. Raises ToolCancelled when the job is stopped."""
    try:
        result = job.run(command, cwd, timeout_s, cancel=cancel)
    except CommandStopped:
        raise ToolCancelled() from None
    lines = [f"exit code {result.exit_code}"]
    if result.timed_out:
        lines.append(f"[the command ran past its timeout of {timeout_s} s and was stopped]")
    lines.append(result.output if result.output else "(no output)")
    return "\n".join(lines), result.exit_code, result.timed_out, len(result.output.encode("utf-8", errors="replace"))


# Declarations for the model, and the dispatcher.

_PATH_PROPERTY = {
    "type": "string",
    "description": "A path relative to the first write folder, or an absolute path inside a write folder.",
}
WRITE_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "write_file",
        "description": (
            f"Create a file or replace its whole content with UTF-8 text (at most {WRITE_MAX_BYTES // 1000} KB). "
            "Missing parent folders inside the write folder are created. Files inside .git folders and files whose "
            "names suggest secrets cannot be written, nor can content that holds [redacted]."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"path": _PATH_PROPERTY, "content": {"type": "string", "description": "The whole new content of the file."}},
            "required": ["path", "content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "edit_file",
        "description": (
            "Replace one piece of text in a UTF-8 file. old_text must occur exactly once in the file; include enough "
            "surrounding lines to make it unique. Read the file first: the text must match exactly, including spaces. "
            "new_text must not hold [redacted]."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": _PATH_PROPERTY,
                "old_text": {"type": "string", "description": "The exact text to replace; it must occur exactly once."},
                "new_text": {"type": "string", "description": "The text to put in its place (may be empty)."},
            },
            "required": ["path", "old_text", "new_text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_command",
        "description": (
            "Run a shell command with /bin/sh in the first write folder, inside a sandbox: it can change files only in "
            "the write folders, cannot read or list the rest of the machine, and has no network unless the job says so. "
            f"stdin is closed. Output (stdout and stderr together) is cut to {OUTPUT_MAX_BYTES // 1000} KB. "
            f"Timeout {COMMAND_TIMEOUT_DEFAULT_S} s by default, at most {COMMAND_TIMEOUT_MAX_S} s."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": f"The command line, 1 to {COMMAND_MAX_CHARS} characters."},
                "timeout_s": {
                    "type": "integer", "minimum": 1, "maximum": COMMAND_TIMEOUT_MAX_S,
                    "description": f"Seconds before the command is stopped (default {COMMAND_TIMEOUT_DEFAULT_S}).",
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
]
WRITE_TOOL_NAMES = tuple(tool["name"] for tool in WRITE_TOOL_DECLARATIONS)


def _command_args(args: dict[str, Any]) -> tuple[str, int]:
    _check_args(args, {"command", "timeout_s"})
    command = _string(args, "command")
    if len(command) > COMMAND_MAX_CHARS:
        raise _Failed(f"the command is longer than {COMMAND_MAX_CHARS} characters")
    if "\x00" in command:
        raise _Failed("the command must not hold a NUL character")
    _encoded(command, "command")
    timeout = args.get("timeout_s", COMMAND_TIMEOUT_DEFAULT_S)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= COMMAND_TIMEOUT_MAX_S:
        raise _Failed(f"the argument 'timeout_s' must be an integer from 1 to {COMMAND_TIMEOUT_MAX_S}")
    return command, timeout


def _audit_target(name: str, args: Any) -> str:
    """The path or command for the audit line when the call failed before it was resolved."""
    if not isinstance(args, dict):
        return ""
    value = args.get("command" if name == "run_command" else "path", "")
    return _audit_text(value) if isinstance(value, str) else ""


def _audit_text(text: str) -> str:
    """Redacted before it is cut, so a cut cannot leave a piece of a secret too short to be recognised."""
    return redact(text)[:AUDIT_COMMAND_MAX_CHARS]


def execute(
    policy: WritePolicy, job: SandboxJob, name: str, args: Any, *, cancel: threading.Event,
    max_timeout_s: int = COMMAND_TIMEOUT_MAX_S,
) -> WriteCall:
    """Run one write tool call. Refusals and bad arguments are results with ``is_error`` set; the
    content is always redacted. A command's timeout is cut to ``max_timeout_s`` (what is left of the
    job's time). Raises ToolCancelled when the job is stopped."""
    if cancel.is_set():
        raise ToolCancelled()
    target = _audit_target(name, args)
    try:
        if not isinstance(args, dict):
            raise _Failed("the arguments must be an object")
        if name == "write_file":
            _check_args(args, {"path", "content"})
            message, path, written = write_file(policy, _path(args), _string(args, "content", allow_empty=True))
            return _ok(message, WriteAudit(name, str(path), "allowed", written))
        if name == "edit_file":
            _check_args(args, {"path", "old_text", "new_text"})
            message, path, written = edit_file(
                policy, _path(args), _string(args, "old_text"), _string(args, "new_text", allow_empty=True)
            )
            return _ok(message, WriteAudit(name, str(path), "allowed", written))
        if name == "run_command":
            command, timeout = _command_args(args)
            timeout = min(timeout, max(1, max_timeout_s))
            message, code, timed_out, size = run_command(job, policy.base, command, timeout, cancel=cancel)
            result = ToolResult(_encodable(redact(message)), code != 0 or timed_out, "allowed")
            return WriteCall(result, WriteAudit(name, _audit_text(command), "allowed", size, code, timed_out))
        raise _Failed(f"there is no write tool named {name!r}; the write tools are {', '.join(WRITE_TOOL_NAMES)}")
    except _Denied as exc:
        reason = str(exc)
        return WriteCall(ToolResult(redact(f"Refused by the write policy: {reason}"), True, "denied"), WriteAudit(name, target, "denied", 0, error=reason))
    except _Failed as exc:
        reason = str(exc)
        return WriteCall(ToolResult(redact(f"Error: {reason}"), True, "error"), WriteAudit(name, target, "error", 0, error=reason))
    except OSError as exc:
        reason = f"the change could not be made ({exc.strerror or type(exc).__name__})"
        return WriteCall(ToolResult(redact(f"Error: {reason}"), True, "error"), WriteAudit(name, target, "error", 0, error=reason))


def _path(args: dict[str, Any]) -> str:
    path = _string(args, "path")
    if len(path) > PATH_MAX_CHARS:
        raise _Failed(f"the argument 'path' is longer than {PATH_MAX_CHARS} characters")
    return path


def _ok(message: str, audit: WriteAudit) -> WriteCall:
    return WriteCall(ToolResult(_encodable(redact(message)), False, "allowed"), audit)


def _encodable(text: str) -> str:
    return text.encode("utf-8", errors="backslashreplace").decode("utf-8")


def _short(value: Any, limit: int) -> str:
    text = redact(value if isinstance(value, str) else repr(value))
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe_found(audit: WriteAudit) -> str:
    """What one write call did, from its audit record: sizes and the exit code, never content."""
    if audit.verdict != "allowed":
        return "refused" if audit.verdict == "denied" else "failed"
    if audit.exit_code is not None:
        return f"exit {audit.exit_code}" + (", timed out" if audit.timed_out else "")
    return f"{audit.bytes} bytes written"


def describe_call(name: str, args: Any) -> str:
    """The job note for one call: the path or the start of the command, redacted (never content)."""
    args = args if isinstance(args, dict) else {}
    if name == "write_file":
        note = f"write {_short(args.get('path', '?'), 80)}"
    elif name == "edit_file":
        note = f"edit {_short(args.get('path', '?'), 80)}"
    elif name == "run_command":
        note = f"run: {_short(args.get('command', '?'), 100)}"
    else:
        note = f"call {_short(name, 40)}"
    return note if len(note) <= NOTE_MAX_CHARS else note[: NOTE_MAX_CHARS - 1] + "…"
