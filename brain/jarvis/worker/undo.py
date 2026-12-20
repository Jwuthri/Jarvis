"""Undo for write jobs: a snapshot of every write root before the job starts, and its restore.

Snapshots are ``<state-dir>/undo/<id>.tar.gz`` (folder 0700, archive 0600), made with tarfile. The
first member is a manifest with the roots; root ``i`` is stored under ``root-<i>/``. Symbolic links
are stored as links (never followed); sockets, FIFOs and devices are skipped and counted. A root with
more than ROOT_MAX_ENTRIES entries or ROOT_MAX_BYTES of file data cannot be snapshotted, and the job
then does not start. The KEEP newest archives are kept.

Restore extracts each root with tarfile's "data" filter into a new hidden folder next to the root,
then swaps by renames: the root is renamed to ``<root>.before-undo-<time>``, which is kept and never
deleted, and the extracted copy takes its place. Symbolic links are created last, after every file,
so nothing is ever written through one; the data filter alone would refuse a link to an absolute path.

A write job holds ``job_lock`` from its snapshot to its end; restore takes the same lock and so is
refused while a job runs, also from another process (the ``python -m jarvis undo`` command).
"""

from __future__ import annotations

import argparse
import fcntl
import io
import json
import os
import re
import secrets
import shutil
import stat
import tarfile
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from jarvis.worker.audit import utc_now

DEFAULT_STATE_DIR = Path("~/.jarvis")
UNDO_FOLDER = "undo"
ROOT_MAX_BYTES = 1 << 30  # 1 GB of file data
ROOT_MAX_ENTRIES = 50_000
KEEP = 10
MANIFEST = "jarvis-undo.json"
SUFFIX = ".tar.gz"
LOCK_FILE = "job.lock"
FOLDER_MODE_MASK = 0o755  # what restore keeps of a folder's stored mode
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,150}")


class UndoError(Exception):
    """A snapshot or restore that cannot be done. The message is safe to show: paths and counts only."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    id: str
    archive: Path
    roots: tuple[str, ...]
    entries: int
    size: int  # bytes of file data archived
    skipped: int  # sockets, FIFOs and devices


@dataclass(frozen=True, slots=True)
class SnapshotInfo:
    id: str
    created: str
    roots: tuple[str, ...]
    entries: int
    archive_bytes: int


@dataclass(frozen=True, slots=True)
class Restored:
    id: str
    roots: tuple[str, ...]
    kept: tuple[str, ...]  # where the content that was in each root now is


def snapshot_id(run: str, job_id: str) -> str:
    """The id of a job's snapshot: the brain's run (AuditLog.run) and the job id."""
    return f"{run}-{job_id}"


def _check_id(undo_id: str) -> str:
    if not isinstance(undo_id, str) or not _ID.fullmatch(undo_id):
        raise UndoError("the undo id is not valid")
    return undo_id


def _private_folder(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)  # mkdir's mode is reduced by the umask and ignored for an existing folder
    return path


@dataclass(slots=True)
class _Count:
    entries: int = 0
    size: int = 0
    skipped: int = 0

    def add(self, root: str, mode: int, size: int) -> bool:
        """Count one entry; False for a socket, FIFO or device, which is skipped. Raises UndoError past a cap."""
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
            self.skipped += 1
            return False
        self.entries += 1
        if stat.S_ISREG(mode):
            self.size += size
        if self.entries > ROOT_MAX_ENTRIES:
            raise UndoError(f"the write root {root} has more than {ROOT_MAX_ENTRIES} entries, too many for an undo snapshot")
        if self.size > ROOT_MAX_BYTES:
            raise UndoError(f"the write root {root} holds more than {ROOT_MAX_BYTES >> 30} GB, too much for an undo snapshot")
        return True


def _walk(root: str, stop: threading.Event | None = None) -> Iterator[tuple[str, os.stat_result]]:
    """Every entry under ``root`` (not the root itself), without following links, in a stable order.
    Raises UndoError when ``root`` is not a plain folder, an entry cannot be read, or ``stop`` is set."""
    def failed(error: OSError) -> None:
        raise UndoError(f"the write root {root} cannot be read completely for the undo snapshot ({error.strerror})")

    try:
        if not stat.S_ISDIR(os.lstat(root).st_mode):
            raise UndoError(f"the write root {root} is no longer a plain folder")
    except FileNotFoundError:
        raise UndoError(f"the write root {root} no longer exists") from None
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=failed):
        dirnames.sort()
        for name in sorted(dirnames + filenames):
            if stop is not None and stop.is_set():
                raise UndoError("the undo snapshot was stopped")
            path = os.path.join(dirpath, name)
            try:
                info = os.lstat(path)
            except OSError as exc:
                raise UndoError(f"the write root {root} changed while the undo snapshot was taken ({exc.strerror})") from None
            yield path, info


class UndoStore:
    def __init__(self, state_dir: Path = DEFAULT_STATE_DIR, *, clock: Callable[[], datetime] = utc_now) -> None:
        _private_folder(state_dir.expanduser())
        self.directory = _private_folder(state_dir.expanduser() / UNDO_FOLDER)
        self._clock = clock

    def archive_path(self, undo_id: str) -> Path:
        return self.directory / f"{_check_id(undo_id)}{SUFFIX}"

    @contextmanager
    def job_lock(self) -> Iterator[None]:
        """Held by a write job from its snapshot to its end, and by a restore. Raises UndoError when
        it is already held, in this process or another."""
        fd = os.open(self.directory / LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise UndoError("a write job or a restore is running") from None
            yield
        finally:
            os.close(fd)

    # Snapshot.

    def snapshot(self, undo_id: str, roots: Sequence[Path], *, stop: threading.Event | None = None) -> Snapshot:
        """Archive ``roots`` (resolved folders). Call it inside ``job_lock``. Raises UndoError when a
        root is too large or cannot be read, or ``stop`` is set; nothing is left behind then. Other
        OSErrors (a full disk) pass through, also with nothing left behind."""
        target = self.archive_path(undo_id)
        if target.exists():
            raise UndoError(f"an undo snapshot named {undo_id} already exists")
        for root in roots:
            # The roots were resolved at start-up; one that has become a link since would archive
            # whatever it points to.
            try:
                if not stat.S_ISDIR(os.lstat(root).st_mode):
                    raise UndoError(f"the write root {root} is no longer a plain folder")
            except FileNotFoundError:
                raise UndoError(f"the write root {root} no longer exists") from None
        root_paths = [os.path.realpath(root) for root in roots]
        # Counted before anything is written, so a root that is too large fails fast.
        entries = 0
        for root in root_paths:
            count = _Count()
            for _path, info in _walk(root, stop):
                count.add(root, info.st_mode, info.st_size)
            entries += count.entries
        temp = self.directory / f".{undo_id}.{secrets.token_hex(4)}.tmp"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
        counts: list[_Count] = []
        try:
            with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
                manifest = json.dumps(
                    {"version": 1, "id": undo_id, "created": self._clock().isoformat(), "roots": root_paths, "entries": entries}
                ).encode("utf-8")
                info = tarfile.TarInfo(MANIFEST)
                info.size = len(manifest)
                info.mode = 0o600
                info.mtime = int(self._clock().timestamp())
                tar.addfile(info, io.BytesIO(manifest))
                for index, root in enumerate(root_paths):
                    counts.append(self._archive_root(tar, root, f"root-{index}", stop))
                raw.flush()
                os.fsync(raw.fileno())
            os.rename(temp, target)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
        self._prune()
        return Snapshot(
            undo_id, target, tuple(root_paths), sum(c.entries for c in counts), sum(c.size for c in counts),
            sum(c.skipped for c in counts),
        )

    @staticmethod
    def _archive_root(tar: tarfile.TarFile, root: str, prefix: str, stop: threading.Event | None) -> _Count:
        """Add one root under ``prefix``. The caps are checked again while archiving, because the root
        can change after the first count; so is the type of each file, on the open descriptor."""
        count = _Count()
        # Hard links are kept only within one root: each root is extracted into its own folder.
        tar.inodes.clear()
        tar.add(root, arcname=prefix, recursive=False)
        for path, info in _walk(root, stop):
            if not count.add(root, info.st_mode, info.st_size):
                continue
            arcname = f"{prefix}/{os.path.relpath(path, root)}"
            if stat.S_ISREG(info.st_mode):
                # O_NONBLOCK: a FIFO swapped in after the lstat would otherwise block the open forever.
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
                try:
                    handle = open(os.open(path, flags), "rb")
                except OSError as exc:
                    raise UndoError(f"the file {path} cannot be read for the undo snapshot ({exc.strerror})") from None
                with handle:
                    opened = os.fstat(handle.fileno())
                    if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                        raise UndoError(f"the file {path} changed while the undo snapshot was taken")
                    member = tar.gettarinfo(arcname=arcname, fileobj=handle)
                    tar.addfile(member, handle)
            else:
                tar.addfile(tar.gettarinfo(path, arcname=arcname))
        return count

    def _prune(self) -> None:
        archives = [path for path in self.directory.iterdir() if path.name.endswith(SUFFIX) and _ID.fullmatch(path.name[: -len(SUFFIX)])]
        archives.sort(key=lambda path: path.stat().st_mtime_ns, reverse=True)
        for old in archives[KEEP:]:
            old.unlink()

    # List and restore.

    def _manifest(self, tar: tarfile.TarFile) -> dict:
        first = tar.next()
        if first is None or first.name != MANIFEST or not first.isreg():
            raise UndoError("the undo archive has no manifest")
        data = tar.extractfile(first)
        assert data is not None
        manifest = json.loads(data.read(1_000_000))
        roots = manifest.get("roots")
        if not isinstance(roots, list) or not roots or not all(
            isinstance(root, str) and os.path.isabs(root) and os.path.normpath(root) == root and root != os.sep
            for root in roots
        ):
            raise UndoError("the undo archive's manifest is not valid")
        return manifest

    def list(self) -> list[SnapshotInfo]:
        """The snapshots, newest first."""
        out: list[SnapshotInfo] = []
        paths = [path for path in self.directory.iterdir() if path.name.endswith(SUFFIX) and _ID.fullmatch(path.name[: -len(SUFFIX)])]
        paths.sort(key=lambda path: path.stat().st_mtime_ns, reverse=True)
        for path in paths:
            with tarfile.open(path, mode="r:gz") as tar:
                manifest = self._manifest(tar)
            entries = manifest.get("entries")
            out.append(
                SnapshotInfo(
                    path.name[: -len(SUFFIX)], str(manifest.get("created", "?")), tuple(manifest["roots"]),
                    entries if isinstance(entries, int) else -1, path.stat().st_size,
                )
            )
        return out

    def restore(self, undo_id: str) -> Restored:
        """Put every root of the snapshot back as it was. Refused (UndoError) while a write job runs."""
        archive = self.archive_path(undo_id)
        if not archive.is_file() or archive.is_symlink():
            raise UndoError(f"there is no undo snapshot named {undo_id}")
        with self.job_lock():
            with tarfile.open(archive, mode="r:gz") as tar:
                roots: list[str] = self._manifest(tar)["roots"]
                members = tar.getmembers()[1:]
                prefixes = [f"root-{index}" for index in range(len(roots))]
                for member in members:
                    if member.name.split("/", 1)[0] not in prefixes:
                        raise UndoError("the undo archive holds an entry outside its roots")
                staged: list[tuple[str, str, str, int]] = []  # (root, staging folder, extracted copy, its mode)
                try:
                    for index, root in enumerate(roots):
                        staged.append((root, *self._extract(tar, members, index, root)))
                except BaseException:
                    for _root, staging, _copy, _mode in staged:
                        shutil.rmtree(staging)
                    raise
            stamp = self._clock().strftime("%Y%m%dT%H%M%SZ")
            kept: list[str] = []
            try:
                while staged:
                    root, staging, copy, mode = staged[0]
                    kept.append(self._swap(root, copy, stamp))
                    staged.pop(0)
                    os.rmdir(staging)
                    # Last: a folder without write permission could not have been moved into place.
                    os.chmod(root, mode)
            finally:
                # A failed swap must not leave full copies next to the roots, one more at every retry.
                for _root, staging, _copy, _mode in staged:
                    shutil.rmtree(staging)
        return Restored(undo_id, tuple(roots), tuple(kept))

    @staticmethod
    def _extract(tar: tarfile.TarFile, members: list[tarfile.TarInfo], index: int, root: str) -> tuple[str, str, int]:
        """Extract root ``index`` into a new hidden folder next to ``root``. Returns that folder, the
        extracted copy of the root in it, and the mode the copy must get once it is in place."""
        parent = os.path.dirname(root)
        if not os.path.isdir(parent):
            raise UndoError(f"the folder {parent} that held the write root no longer exists")
        prefix = f"root-{index}"
        mine = [member for member in members if member.name == prefix or member.name.startswith(prefix + "/")]
        if not mine or mine[0].name != prefix or not mine[0].isdir():
            raise UndoError("the undo archive is not complete")
        links = [member for member in mine if member.issym()]
        staging = os.path.join(parent, f".{os.path.basename(root)}.undo-{secrets.token_hex(4)}")
        os.mkdir(staging, 0o700)
        try:
            tar.extractall(staging, members=[member for member in mine if not member.issym()], filter="data")
            for link in links:
                path = os.path.join(staging, link.name)
                tarfile.data_filter(_named_like(link), staging)  # refuses an absolute name or one with ".."
                if not os.path.realpath(os.path.dirname(path)).startswith(os.path.realpath(staging) + os.sep):
                    raise UndoError("the undo archive holds a link inside a link")
                os.symlink(link.linkname, path)
            # The data filter leaves a folder's mode to the umask; put back each one's own (without
            # group or other write and the special bits, as the filter does for files), deepest first.
            folders = [member for member in mine[1:] if member.isdir()]
            for member in sorted(folders, key=lambda member: member.name.count("/"), reverse=True):
                path = os.path.join(staging, member.name)
                if stat.S_ISDIR(os.lstat(path).st_mode):
                    os.chmod(path, member.mode & FOLDER_MODE_MASK)
        except tarfile.FilterError as exc:
            shutil.rmtree(staging)
            raise UndoError(f"the undo archive holds an entry the safe extraction refuses ({type(exc).__name__})") from None
        except OSError as exc:
            shutil.rmtree(staging)
            raise UndoError(f"the undo archive cannot be extracted ({exc.strerror or type(exc).__name__})") from None
        except BaseException:
            shutil.rmtree(staging)
            raise
        return staging, os.path.join(staging, prefix), mine[0].mode & FOLDER_MODE_MASK

    @staticmethod
    def _swap(root: str, copy: str, stamp: str) -> str:
        kept = f"{root}.before-undo-{stamp}"
        suffix = 1
        while os.path.lexists(kept):
            suffix += 1
            kept = f"{root}.before-undo-{stamp}-{suffix}"
        if os.path.lexists(root):
            os.rename(root, kept)
        else:
            kept = ""
        try:
            os.rename(copy, root)
        except OSError:
            if kept:
                os.rename(kept, root)
            raise
        return kept


def _named_like(link: tarfile.TarInfo) -> tarfile.TarInfo:
    """A regular-file member with the link's name: the data filter then checks only the name."""
    probe = tarfile.TarInfo(link.name)
    probe.mode = 0o644
    return probe


# The command line: python -m jarvis undo --list | python -m jarvis undo <id>

def cli(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="jarvis undo", description="List or restore the undo snapshots of write jobs.")
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR, help=f"Jarvis's state folder (default {DEFAULT_STATE_DIR})")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="list the snapshots, newest first")
    group.add_argument("id", nargs="?", help="restore this snapshot")
    args = parser.parse_args(argv)
    try:
        store = UndoStore(args.state_dir)
        if args.list:
            snapshots = store.list()
            if not snapshots:
                print("no undo snapshots")
            for item in snapshots:
                print(f"{item.id}  {item.created}  {item.entries} entries  {', '.join(item.roots)}")
            return 0
        restored = store.restore(args.id)
    except (UndoError, OSError, tarfile.TarError, json.JSONDecodeError) as exc:
        print(f"jarvis undo: {exc}")
        return 1
    for root, kept in zip(restored.roots, restored.kept):
        print(f"restored {root}" + (f"; what was there is kept in {kept}" if kept else ""))
    return 0
