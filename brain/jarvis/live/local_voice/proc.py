"""Child processes of the local voice: their environment, how they stop, and their private folder.

Every child of the local voice (the ``say`` program, the Apple speech helper) starts with a minimal
environment: the brain's own environment holds the provider keys, and a child needs none of them.
Every exit path ends with ``stop_process``, so no child outlives the call that started it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)

STOP_WAIT_S = 2.0  # how long stop_process waits for a killed child to be reaped
FOLDER_PREFIX = "jarvis-say-"
_STALE_FOLDER = re.compile(rf"{re.escape(FOLDER_PREFIX)}(?P<pid>\d+)-")

_folder: str | None = None
_folder_pid: int | None = None


def child_env(tmpdir: str) -> dict[str, str]:
    """The whole environment of a child process: PATH, HOME, TMPDIR and LANG, nothing else."""
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(Path.home()),
        "TMPDIR": tmpdir,
        "LANG": os.environ.get("LANG") or "en_US.UTF-8",
    }


async def stop_process(proc: asyncio.subprocess.Process) -> None:
    """Kill ``proc`` if it still runs, then reap it, waiting at most ``STOP_WAIT_S``."""
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):  # it ended between the check and the kill
            proc.kill()
    try:
        async with asyncio.timeout(STOP_WAIT_S):
            await proc.wait()
    except TimeoutError:
        log.warning("child process %d did not end within %g s of being killed", proc.pid, STOP_WAIT_S)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists and belongs to another user
    return True


def _remove_stale_folders(root: str) -> None:
    """Remove the say folders in ``root`` that this user owns and whose process has ended."""
    try:
        names = os.listdir(root)
    except OSError as exc:
        log.warning("could not list %s for old speech folders (%s)", root, type(exc).__name__)
        return
    for name in names:
        match = _STALE_FOLDER.match(name)
        if match is None:
            continue
        pid = int(match.group("pid"))
        if pid == os.getpid() or _pid_alive(pid):
            continue
        path = os.path.join(root, name)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            continue
        try:
            shutil.rmtree(path)
        except OSError as exc:
            log.warning("could not remove the old speech folder %s (%s)", path, type(exc).__name__)


def say_folder() -> str:
    """This process's private folder (mode 0700) for the temporary files of the local voice.

    Made on first use, after removing the folders that ended processes left behind. A process gets a
    new folder when the old one is gone.
    """
    global _folder, _folder_pid
    pid = os.getpid()
    if _folder is not None and _folder_pid == pid and os.path.isdir(_folder):
        return _folder
    root = tempfile.gettempdir()
    _remove_stale_folders(root)
    _folder = tempfile.mkdtemp(prefix=f"{FOLDER_PREFIX}{pid}-", dir=root)
    _folder_pid = pid
    return _folder
