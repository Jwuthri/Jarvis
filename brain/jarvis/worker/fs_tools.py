"""The worker's four read tools, their declarations for the model, and ``execute``, which runs one call.

Each tool is a pure function meant for ``asyncio.to_thread``: no subprocess, no shell, and no regular
expression from the model (a model-written pattern could block a thread forever; search_text matches
a literal substring and find_files a shell-style name pattern). Every path a tool opens or lists,
including each entry met while walking, passes ReadPolicy.check. Every tool has hard caps, and the
cancel flag is checked between files, so a stopped job stops its tool at the next file.

``execute`` turns a policy refusal or a bad argument into a normal result with ``is_error`` set and
redacts every result before it is returned. File content never leaves this module except in a result.
"""

from __future__ import annotations

import fnmatch
import os
import re
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from jarvis.worker.policy import NOT_REGULAR, ReadPolicy
from jarvis.worker.redact import REDACTED, LineRedactor, redact

Clock = Callable[[], float]
Verdict = Literal["allowed", "denied", "error"]

LIST_MAX_ENTRIES = 200
LIST_SCAN_MAX = 20_000  # names read from one folder before sorting
READ_MAX_LINES = 400
READ_MAX_BYTES = 40_000
READ_LINE_MAX_CHARS = 500
READ_MAX_FILE_BYTES = 20_000_000
READ_COUNT_LINES_MAX_BYTES = 2_000_000  # the total line count is reported for files up to this size
BINARY_SNIFF_BYTES = 8192
FIND_MAX_RESULTS = 200
FIND_MAX_VISITED = 20_000
FIND_BUDGET_S = 5.0
SEARCH_MAX_MATCHES = 100
SEARCH_MAX_FILE_BYTES = 2_000_000
SEARCH_LINE_MAX_CHARS = 300
SEARCH_BUDGET_S = 8.0
SEARCH_TIME_CHECK_LINES = 2000  # lines between budget checks inside one file
PATTERN_MAX_CHARS = 200
PATH_MAX_CHARS = 4096
NOTE_MAX_CHARS = 120
LINE_CUT_MARK = " [line cut]"
_MASK = "\x00"  # stands for a redaction mark when a search confirms a match; never in the searched text


class ToolCancelled(Exception):
    """The job was stopped; raised by a tool at the next file it would have opened."""


class _Denied(Exception):
    """The policy refused a path. The message is the policy's short reason."""


class _Failed(Exception):
    """A bad argument or a file that cannot be read. The message is a short reason for the model."""


@dataclass(frozen=True, slots=True)
class ToolResult:
    content: str  # redacted
    is_error: bool
    verdict: Verdict


# Argument checks.

_NUMBERED_LINE = re.compile(r"^ *\d+\t")


def _check_args(args: dict[str, Any], allowed: set[str]) -> None:
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise _Failed(f"unexpected argument {unknown[0]!r}")


def _text_arg(args: dict[str, Any], name: str, *, max_chars: int, default: str | None = None) -> str:
    value = args.get(name, default)
    if value is None:
        raise _Failed(f"the argument {name!r} is required")
    if not isinstance(value, str) or not value.strip():
        raise _Failed(f"the argument {name!r} must be a non-empty string")
    if len(value) > max_chars:
        raise _Failed(f"the argument {name!r} is longer than {max_chars} characters")
    return value


def _int_arg(args: dict[str, Any], name: str, *, default: int, minimum: int) -> int:
    value = args.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise _Failed(f"the argument {name!r} must be an integer")
    if value < minimum:
        raise _Failed(f"the argument {name!r} must be at least {minimum}")
    return value


def _bool_arg(args: dict[str, Any], name: str, *, default: bool) -> bool:
    value = args.get(name, default)
    if not isinstance(value, bool):
        raise _Failed(f"the argument {name!r} must be true or false")
    return value


# File helpers.

def _allowed(policy: ReadPolicy, path: str) -> Path:
    verdict = policy.check(path, base=policy.base)
    if not verdict.allowed:
        raise _Denied(verdict.reason)
    assert verdict.path is not None
    return verdict.path


def _open_regular(path: Path) -> tuple[int, os.stat_result]:
    """An open descriptor of a regular file. O_NONBLOCK keeps a file swapped for a FIFO after the policy
    check from blocking the thread, and O_NOFOLLOW refuses one swapped for a symlink."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise _Failed("no such file") from None
    except PermissionError:
        raise _Failed("permission denied") from None
    except OSError as exc:
        raise _Failed(f"the file cannot be opened ({exc.strerror or type(exc).__name__})") from None
    info = os.fstat(fd)
    if stat.S_ISDIR(info.st_mode):
        os.close(fd)
        raise _Failed("this is a folder; use list_dir")
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise _Denied(NOT_REGULAR)
    return fd, info


def _looks_binary(head: bytes) -> bool:
    return b"\x00" in head


def _check_cancel(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise ToolCancelled()


def _count(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


@dataclass(slots=True)
class _WalkStats:
    hidden: int = 0
    unreadable: int = 0
    visited: int = 0
    stopped: Literal["results", "visited", "time"] | None = None


# The tools.

def list_dir(policy: ReadPolicy, path: str, *, cancel: threading.Event) -> str:
    folder = _allowed(policy, path)
    if not folder.exists():
        raise _Failed("no such folder")
    if not folder.is_dir():
        raise _Failed("this is a file; use read_file")
    names: list[str] = []
    scan_cut = False
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if len(names) >= LIST_SCAN_MAX:
                    scan_cut = True
                    break
                names.append(entry.name)
    except PermissionError:
        raise _Failed("permission denied") from None
    names.sort()
    lines: list[str] = []
    hidden = not_shown = 0
    for name in names:
        _check_cancel(cancel)
        if len(lines) >= LIST_MAX_ENTRIES:
            not_shown += 1
            continue
        verdict = policy.check(str(folder / name), base=policy.base)
        if not verdict.allowed:
            hidden += 1
            continue
        assert verdict.path is not None
        try:
            info = os.stat(verdict.path)
        except OSError:
            lines.append(f"other {name}")
            continue
        if stat.S_ISDIR(info.st_mode):
            lines.append(f"dir   {name}/")
        else:
            lines.append(f"file  {name} ({info.st_size} bytes)")
    header = f"{policy.display(folder)}: {_count(len(lines), 'entry', 'entries')}" if lines else f"{policy.display(folder)}: no entries shown"
    footer: list[str] = []
    if not_shown:
        footer.append(f"[{not_shown} more entries not shown: the list stops at {LIST_MAX_ENTRIES}]")
    if scan_cut:
        footer.append(f"[the folder has more than {LIST_SCAN_MAX} entries; only the first {LIST_SCAN_MAX} read were sorted]")
    if hidden:
        footer.append(f"[{_count(hidden, 'entry', 'entries')} hidden by policy]")
    return "\n".join([header, *lines, *footer])


def read_file(
    policy: ReadPolicy, path: str, *, start_line: int = 1, max_lines: int = READ_MAX_LINES, cancel: threading.Event
) -> str:
    target = _allowed(policy, path)
    fd, info = _open_regular(target)
    max_lines = min(max_lines, READ_MAX_LINES)
    if info.st_size > READ_MAX_FILE_BYTES:
        os.close(fd)
        raise _Failed(f"the file is larger than {READ_MAX_FILE_BYTES // 1_000_000} MB and cannot be read; search it with search_text instead")
    count_all = info.st_size <= READ_COUNT_LINES_MAX_BYTES
    out: list[str] = []
    out_bytes = 0
    line_no = 0
    cut_by_size = more = False
    # Lines before start_line pass through the redactor too, so the body of a private key block is
    # redacted even when the line that opens it is not shown. Each line is redacted whole, before it
    # is cut, so a cut cannot leave a piece of a secret too short to be recognised.
    redactor = LineRedactor()
    with os.fdopen(fd, "rb") as handle:
        if _looks_binary(handle.read(BINARY_SNIFF_BYTES)):
            raise _Failed("the file looks binary and cannot be read as text")
        handle.seek(0)
        for raw in handle:
            line_no += 1
            if line_no % 10_000 == 0:
                _check_cancel(cancel)
            if line_no < start_line:
                redactor.skip(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
                continue
            if len(out) >= max_lines or cut_by_size:
                more = True
                if count_all:
                    continue
                break
            text = redactor.line(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
            if len(text) > READ_LINE_MAX_CHARS:
                text = text[:READ_LINE_MAX_CHARS] + LINE_CUT_MARK
            numbered = f"{line_no:>6}\t{text}"
            size = len(numbered.encode("utf-8")) + 1
            if out and out_bytes + size > READ_MAX_BYTES:
                cut_by_size = more = True
                if count_all:
                    continue
                break
            out.append(numbered)
            out_bytes += size
    shown = policy.display(target)
    if line_no == 0:
        return f"{shown} is empty (0 lines)"
    if not out:
        if count_all:
            raise _Failed(f"start_line {start_line} is past the end of the file, which has {line_no} lines")
        raise _Failed(f"start_line {start_line} is past the end of the file")
    first, last = start_line, start_line + len(out) - 1
    total = f" of {line_no}" if count_all else ""
    lines = [f"{shown} lines {first}-{last}{total}:", *out]
    if more:
        cause = f"the output stops at {READ_MAX_BYTES // 1000} KB" if cut_by_size else "more lines follow"
        lines.append(f"[{cause}; continue with start_line={last + 1}]")
    return "\n".join(lines)


FileVisitor = Callable[[Path, Path], 'Literal["results", "time"] | None']


def _walk(
    policy: ReadPolicy,
    top: Path,
    *,
    cancel: threading.Event,
    clock: Clock,
    budget_s: float,
    max_visited: int | None,
    on_file: FileVisitor,
) -> _WalkStats:
    """Walk ``top`` without following symlinks, calling ``on_file`` with the path and the resolved path
    of every file the policy allows.

    Every folder and every file passes the policy, and every denied one is counted, whatever the
    caller looks for: a count that depended on a name pattern would tell the model which denied names
    exist. ``on_file`` returns a reason to stop, or None. The walk also stops on the time budget and
    after ``max_visited`` entries.
    """
    start = clock()
    stats = _WalkStats()

    def unreadable(_error: OSError) -> None:
        stats.unreadable += 1

    def over_limit() -> bool:
        if max_visited is not None and stats.visited >= max_visited:
            stats.stopped = "visited"
        elif clock() - start >= budget_s:
            stats.stopped = "time"
        return stats.stopped is not None

    for dirpath, dirnames, filenames in os.walk(top, followlinks=False, onerror=unreadable):
        _check_cancel(cancel)
        dirnames.sort()
        filenames.sort()
        keep: list[str] = []
        for name in dirnames:
            if over_limit():
                return stats
            stats.visited += 1
            if policy.check(os.path.join(dirpath, name), base=policy.base).allowed:
                keep.append(name)
            else:
                stats.hidden += 1
        dirnames[:] = keep
        for name in filenames:
            _check_cancel(cancel)
            if over_limit():
                return stats
            stats.visited += 1
            path = os.path.join(dirpath, name)
            verdict = policy.check(path, base=policy.base)
            if not verdict.allowed:
                stats.hidden += 1
                continue
            assert verdict.path is not None
            stats.stopped = on_file(Path(path), verdict.path)
            if stats.stopped is not None:
                return stats
    return stats


def _walk_notes(stats: _WalkStats, *, budget_s: float, max_visited: int | None, results_cap: str) -> list[str]:
    notes: list[str] = []
    if stats.stopped == "results":
        notes.append(f"[{results_cap}]")
    elif stats.stopped == "visited":
        notes.append(f"[the search stopped after visiting {max_visited} entries; narrow the path]")
    elif stats.stopped == "time":
        notes.append(f"[the search stopped after {budget_s:g} seconds; narrow the path]")
    if stats.hidden:
        notes.append(f"[{_count(stats.hidden, 'entry', 'entries')} hidden by policy]")
    if stats.unreadable:
        notes.append(f"[{_count(stats.unreadable, 'folder', 'folders')} could not be read]")
    return notes


def find_files(
    policy: ReadPolicy,
    name_pattern: str,
    path: str,
    *,
    cancel: threading.Event,
    clock: Clock = time.monotonic,
    max_results: int = FIND_MAX_RESULTS,
    max_visited: int = FIND_MAX_VISITED,
    budget_s: float = FIND_BUDGET_S,
) -> str:
    top = _allowed(policy, path)
    if not top.is_dir():
        raise _Failed("this is a file, not a folder" if top.exists() else "no such folder")
    pattern = name_pattern.lower()
    found: list[str] = []

    def on_file(file_path: Path, _resolved: Path) -> Literal["results"] | None:
        if fnmatch.fnmatchcase(file_path.name.lower(), pattern):
            found.append(policy.display(file_path))
        return "results" if len(found) >= max_results else None

    stats = _walk(policy, top, cancel=cancel, clock=clock, budget_s=budget_s, max_visited=max_visited, on_file=on_file)
    header = f"{_count(len(found), 'file', 'files')} matching {name_pattern!r} under {policy.display(top)}"
    notes = _walk_notes(stats, budget_s=budget_s, max_visited=max_visited, results_cap=f"the result stops at {max_results} files")
    return "\n".join([header + (":" if found else ""), *found, *notes])


def search_text(
    policy: ReadPolicy,
    text: str,
    path: str,
    *,
    glob: str = "*",
    ignore_case: bool = False,
    cancel: threading.Event,
    clock: Clock = time.monotonic,
    max_matches: int = SEARCH_MAX_MATCHES,
    budget_s: float = SEARCH_BUDGET_S,
) -> str:
    top = _allowed(policy, path)
    if not top.exists():
        raise _Failed("no such file or folder")
    single_file = not top.is_dir()
    needle = text.lower() if ignore_case else text
    name_glob = glob.lower()
    start = clock()
    matches: list[str] = []
    skipped = {"large": 0, "binary": 0, "unopened": 0}

    def search_file(file_path: Path, resolved: Path) -> Literal["results", "time"] | None:
        """Search one file: a reason to stop, or None. In a walk, a file that cannot be searched is
        counted and skipped; the one file given as the path fails instead."""
        if not single_file and not fnmatch.fnmatchcase(file_path.name.lower(), name_glob):
            return None
        try:
            fd, info = _open_regular(resolved)
        except (_Failed, _Denied):
            if single_file:
                raise
            skipped["unopened"] += 1
            return None
        if info.st_size > SEARCH_MAX_FILE_BYTES:
            os.close(fd)
            if single_file:
                raise _Failed(f"the file is larger than {SEARCH_MAX_FILE_BYTES // 1_000_000} MB; read parts of it with read_file")
            skipped["large"] += 1
            return None
        shown = policy.display(file_path)
        redactor = LineRedactor()
        with os.fdopen(fd, "rb") as handle:
            if _looks_binary(handle.read(BINARY_SNIFF_BYTES)):
                if single_file:
                    raise _Failed("the file looks binary")
                skipped["binary"] += 1
                return None
            handle.seek(0)
            for line_no, raw in enumerate(handle, start=1):
                if line_no % SEARCH_TIME_CHECK_LINES == 0 and clock() - start >= budget_s:
                    return "time"
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if needle not in (line.lower() if ignore_case else line):
                    redactor.skip(line)
                    continue
                # A line counts only if the text is still there once the line is redacted, with the
                # redaction marks taken out: otherwise whether a line matched would tell the model
                # whether a guessed piece of a secret is right.
                shown_line = redactor.line(line)
                searchable = shown_line.replace(REDACTED, _MASK)
                if needle not in (searchable.lower() if ignore_case else searchable):
                    continue
                if len(shown_line) > SEARCH_LINE_MAX_CHARS:
                    shown_line = shown_line[:SEARCH_LINE_MAX_CHARS] + LINE_CUT_MARK
                matches.append(f"{shown}:{line_no}: {shown_line}")
                if len(matches) >= max_matches:
                    return "results"
        return None

    if single_file:
        stats = _WalkStats(visited=1)
        stats.stopped = search_file(top, top)
    else:
        stats = _walk(policy, top, cancel=cancel, clock=clock, budget_s=budget_s, max_visited=None, on_file=search_file)
    header = f"{_count(len(matches), 'matching line', 'matching lines')} for {text!r} in {policy.display(top)}"
    notes = _walk_notes(stats, budget_s=budget_s, max_visited=None, results_cap=f"the result stops at {max_matches} matches")
    if skipped["large"]:
        notes.append(f"[{_count(skipped['large'], 'file', 'files')} over {SEARCH_MAX_FILE_BYTES // 1_000_000} MB skipped]")
    if skipped["binary"]:
        notes.append(f"[{_count(skipped['binary'], 'binary file', 'binary files')} skipped]")
    if skipped["unopened"]:
        notes.append(f"[{_count(skipped['unopened'], 'file', 'files')} could not be opened]")
    return "\n".join([header + (":" if matches else ""), *matches, *notes])


# Declarations for the model, and the dispatcher.

_PATH_PROPERTY = {
    "type": "string",
    "description": "A path relative to the first readable folder, or an absolute path inside a readable folder.",
}
TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "list_dir",
        "description": (
            f"List the entries of a folder: name, kind (file, dir or other) and the size of files. "
            f"At most {LIST_MAX_ENTRIES} entries, sorted by name. Entries the read policy hides are counted, not shown."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"path": _PATH_PROPERTY},
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_file",
        "description": (
            f"Read lines of a text file, numbered. At most {READ_MAX_LINES} lines and {READ_MAX_BYTES // 1000} KB per call; "
            f"lines longer than {READ_LINE_MAX_CHARS} characters are cut. Use start_line to read further. "
            f"Binary files and files over {READ_MAX_FILE_BYTES // 1_000_000} MB are refused."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": _PATH_PROPERTY,
                "start_line": {"type": "integer", "minimum": 1, "description": "The first line to read (default 1)."},
                "max_lines": {
                    "type": "integer", "minimum": 1, "maximum": READ_MAX_LINES,
                    "description": f"How many lines to read (default and maximum {READ_MAX_LINES}).",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "find_files",
        "description": (
            f"Find files whose name matches a shell-style pattern (for example *.py or test_*), ignoring case, "
            f"anywhere under a folder. At most {FIND_MAX_RESULTS} results; the walk stops after {FIND_MAX_VISITED} "
            f"entries or {FIND_BUDGET_S:g} seconds."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name_pattern": {"type": "string", "description": "A file name pattern with * and ?, not a regular expression."},
                "path": _PATH_PROPERTY,
            },
            "required": ["name_pattern", "path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_text",
        "description": (
            f"Search for a literal piece of text (not a regular expression) in one file, or in every file under a folder "
            f"whose name matches glob. Binary files and files over {SEARCH_MAX_FILE_BYTES // 1_000_000} MB are skipped. "
            f"At most {SEARCH_MAX_MATCHES} matching lines, each cut at {SEARCH_LINE_MAX_CHARS} characters; "
            f"the search stops after {SEARCH_BUDGET_S:g} seconds."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "The exact text to find, on one line."},
                "path": _PATH_PROPERTY,
                "glob": {"type": "string", "description": "A file name pattern such as *.py (default *, every file)."},
                "ignore_case": {"type": "boolean", "description": "Match regardless of letter case (default false)."},
            },
            "required": ["text", "path"],
            "additionalProperties": False,
        },
    },
]
TOOL_NAMES = tuple(tool["name"] for tool in TOOL_DECLARATIONS)


def _run(policy: ReadPolicy, name: str, args: dict[str, Any], cancel: threading.Event, clock: Clock) -> str:
    if name == "list_dir":
        _check_args(args, {"path"})
        return list_dir(policy, _text_arg(args, "path", max_chars=PATH_MAX_CHARS), cancel=cancel)
    if name == "read_file":
        _check_args(args, {"path", "start_line", "max_lines"})
        path = _text_arg(args, "path", max_chars=PATH_MAX_CHARS)
        start_line = _int_arg(args, "start_line", default=1, minimum=1)
        max_lines = _int_arg(args, "max_lines", default=READ_MAX_LINES, minimum=1)
        return read_file(policy, path, start_line=start_line, max_lines=max_lines, cancel=cancel)
    if name == "find_files":
        _check_args(args, {"name_pattern", "path"})
        pattern = _text_arg(args, "name_pattern", max_chars=PATTERN_MAX_CHARS)
        return find_files(policy, pattern, _text_arg(args, "path", max_chars=PATH_MAX_CHARS), cancel=cancel, clock=clock)
    if name == "search_text":
        _check_args(args, {"text", "path", "glob", "ignore_case"})
        text = _text_arg(args, "text", max_chars=PATTERN_MAX_CHARS)
        if "\n" in text or "\r" in text:
            raise _Failed("the argument 'text' must be on one line")
        if _MASK in text:
            raise _Failed("the argument 'text' must not hold a NUL character")
        path = _text_arg(args, "path", max_chars=PATH_MAX_CHARS)
        glob = _text_arg(args, "glob", max_chars=PATTERN_MAX_CHARS, default="*")
        ignore_case = _bool_arg(args, "ignore_case", default=False)
        return search_text(policy, text, path, glob=glob, ignore_case=ignore_case, cancel=cancel, clock=clock)
    raise _Failed(f"there is no tool named {name!r}; the tools are {', '.join(TOOL_NAMES)}")


def execute(
    policy: ReadPolicy, name: str, args: Any, *, cancel: threading.Event, clock: Clock = time.monotonic
) -> ToolResult:
    """Run one tool call. Refusals and bad arguments are results with ``is_error`` set; the content is
    always redacted. Raises ToolCancelled when the cancel flag stops the tool."""
    try:
        if not isinstance(args, dict):
            raise _Failed("the arguments must be an object")
        content = _run(policy, name, args, cancel, clock)
    except _Denied as exc:
        return ToolResult(redact(f"Refused by the read policy: {exc}"), True, "denied")
    except _Failed as exc:
        return ToolResult(redact(f"Error: {exc}"), True, "error")
    except OSError as exc:
        return ToolResult(redact(f"Error: the path cannot be read ({exc.strerror or type(exc).__name__})"), True, "error")
    return ToolResult(_encodable(redact(content)), False, "allowed")


def _encodable(text: str) -> str:
    """``text`` with lone surrogates (file names that are not UTF-8) written as escapes, so the result
    can always be encoded for the model and the audit log."""
    return text.encode("utf-8", errors="backslashreplace").decode("utf-8")


def _short(value: Any, limit: int) -> str:
    """A model-written argument for a note: redacted, every character that is not printable (line
    breaks, terminal escapes, lone surrogates) made a space, so a note cannot forge a log line, and cut."""
    text = redact(value if isinstance(value, str) else repr(value))
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    return text if len(text) <= limit else "…" + text[-(limit - 1) :]


def describe_found(name: str, result: ToolResult) -> str:
    """What one read call found, as counts only (never names or content from inside a file): the
    result's lines are counted, not shown."""
    if result.is_error:
        return "refused" if result.verdict == "denied" else "failed"
    lines = result.content.split("\n")
    if name == "list_dir":
        return _count(sum(line.startswith(("dir   ", "file  ", "other ")) for line in lines), "entry", "entries")
    if name == "read_file":
        return _count(sum(bool(_NUMBERED_LINE.match(line)) for line in lines), "line", "lines")
    # find_files and search_text: a header, one line per result, then bracketed notes.
    found = sum(bool(line) and not line.startswith("[") for line in lines[1:])
    if name == "find_files":
        return _count(found, "file", "files")
    if name == "search_text":
        return _count(found, "match", "matches")
    return "done"


def with_found(note: str, found: str) -> str:
    """``note → found`` within NOTE_MAX_CHARS, cutting the note rather than what was found."""
    tail = f" → {found}"
    room = NOTE_MAX_CHARS - len(tail)
    return (note if len(note) <= room else note[: room - 1] + "…") + tail


def describe_call(name: str, args: Any) -> str:
    """The job note for one call, from the tool name and its redacted, shortened arguments (never file content)."""
    args = args if isinstance(args, dict) else {}
    path = _short(args.get("path", "?"), 60)
    if name == "list_dir":
        note = f"list {path}"
    elif name == "read_file":
        start = args.get("start_line", 1)
        count = args.get("max_lines", READ_MAX_LINES)
        if isinstance(start, int) and isinstance(count, int) and not isinstance(start, bool) and not isinstance(count, bool):
            note = f"read {path} lines {start}-{start + min(count, READ_MAX_LINES) - 1}"
        else:
            note = f"read {path}"
    elif name == "find_files":
        note = f"find {_short(args.get('name_pattern', '?'), 40)} in {path}"
    elif name == "search_text":
        note = f'search "{_short(args.get("text", "?"), 40)}" in {path}'
    else:
        note = f"call {_short(name, 40)}"
    return note if len(note) <= NOTE_MAX_CHARS else note[: NOTE_MAX_CHARS - 1] + "…"
