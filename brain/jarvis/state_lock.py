"""One brain per state folder.

The memory files, today's usage totals and the undo snapshots are rewritten from what the brain that
writes them holds in memory, so a second brain on the same folder would bring back a fact the user
deleted, drop facts the other one added, and overwrite the other one's spending (and so let both pass
the day cap). ``lock_state_dir`` takes an exclusive lock on a file in the folder for the life of the
process and refuses a second brain with a clear error.
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path

LOCK_FILE = "brain.lock"


class StateDirBusy(Exception):
    """Another brain holds the state folder."""


def lock_state_dir(state_dir: Path) -> int:
    """Lock ``state_dir`` for this process and return the descriptor that holds the lock; closing it
    (or the process ending) releases it. Raises StateDirBusy when another process holds it."""
    folder = state_dir.expanduser()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(folder / LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise StateDirBusy(
            f"another Jarvis brain uses the state folder {folder}; stop it, or give this one its own --state-dir"
        ) from None
    except BaseException:
        os.close(fd)
        raise
    return fd
