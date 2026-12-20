"""Undo snapshots in temporary folders: modes, content, links, skipped special files, the caps, pruning,
list, restore by swap (the old content kept), refusal while a job runs, crafted archives, and the CLI."""

import io
import json
import os
import stat
import tarfile
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from jarvis.worker import undo
from jarvis.worker.undo import KEEP, UndoError, UndoStore, cli, snapshot_id


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


class UndoFixture(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(os.path.realpath(tmp.name))
        self.root = self.top / "work" / "project"
        (self.root / "src").mkdir(parents=True)
        (self.root / "src" / "app.py").write_text("print('v1')\n")
        (self.root / "README.md").write_text("readme\n")
        (self.root / "run.sh").write_text("#!/bin/sh\n")
        (self.root / "run.sh").chmod(0o755)
        self.state = self.top / "state"
        self.clock = Clock()
        self.store = UndoStore(self.state, clock=self.clock)

    def take(self, undo_id: str = "run-job-1", roots: list[Path] | None = None):
        with self.store.job_lock():
            return self.store.snapshot(undo_id, roots or [self.root])

    def tree(self, folder: Path) -> dict[str, str]:
        out = {}
        for path in sorted(folder.rglob("*")):
            rel = str(path.relative_to(folder))
            if path.is_symlink():
                out[rel] = "-> " + os.readlink(path)
            elif path.is_file():
                out[rel] = path.read_text()
            else:
                out[rel] = "/"
        return out


class SnapshotTest(UndoFixture):
    def test_folders_and_archive_are_private(self) -> None:
        snap = self.take()
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.state / "undo").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(snap.archive.stat().st_mode), 0o600)
        self.assertEqual(snap.archive, self.state / "undo" / "run-job-1.tar.gz")
        self.assertEqual((snap.entries, snap.skipped), (4, 0))
        self.assertEqual(snap.size, len("print('v1')\n") + len("readme\n") + len("#!/bin/sh\n"))

    def test_an_existing_state_folder_is_tightened(self) -> None:
        loose = self.top / "loose"
        loose.mkdir(mode=0o755)
        UndoStore(loose)
        self.assertEqual(stat.S_IMODE(loose.stat().st_mode), 0o700)

    def test_the_manifest_comes_first(self) -> None:
        snap = self.take()
        with tarfile.open(snap.archive) as tar:
            names = tar.getnames()
            manifest = json.loads(tar.extractfile(names[0]).read())
        self.assertEqual(names[0], "jarvis-undo.json")
        self.assertEqual(manifest["roots"], [str(self.root)])
        self.assertEqual(manifest["entries"], 4)
        self.assertIn("root-0/src/app.py", names)

    def test_links_are_stored_as_links_and_special_files_skipped(self) -> None:
        (self.root / "abs-link").symlink_to("/usr/bin/env")
        (self.root / "rel-link").symlink_to("src/app.py")
        (self.root / "dir-link").symlink_to(self.top)  # must not be followed
        os.mkfifo(self.root / "fifo")
        with self.assertNoLogs(level="ERROR"):
            snap = self.take()
        self.assertEqual(snap.skipped, 1)
        with tarfile.open(snap.archive) as tar:
            links = {m.name: m.linkname for m in tar.getmembers() if m.issym()}
            self.assertNotIn("root-0/dir-link/work", tar.getnames())
        self.assertEqual(links, {"root-0/abs-link": "/usr/bin/env", "root-0/rel-link": "src/app.py", "root-0/dir-link": str(self.top)})

    def test_too_many_entries_or_bytes_refuse_the_snapshot(self) -> None:
        with mock.patch.object(undo, "ROOT_MAX_ENTRIES", 3), self.assertRaises(UndoError) as caught:
            self.take()
        self.assertIn("more than 3 entries", str(caught.exception))
        with mock.patch.object(undo, "ROOT_MAX_BYTES", 10), self.assertRaises(UndoError):
            self.take("run-job-2")
        self.assertEqual([p.name for p in (self.state / "undo").iterdir() if p.name != "job.lock"], [])

    def test_an_unreadable_file_refuses_the_snapshot_and_leaves_nothing(self) -> None:
        secret = self.root / "locked.txt"
        secret.write_text("x")
        secret.chmod(0)
        self.addCleanup(secret.chmod, 0o600)
        if os.access(secret, os.R_OK):
            self.skipTest("running as root")
        with self.assertRaises(UndoError) as caught:
            self.take()
        self.assertIn("locked.txt", str(caught.exception))
        self.assertEqual([p.name for p in (self.state / "undo").iterdir() if p.name != "job.lock"], [])

    def test_ids_are_checked_and_unique(self) -> None:
        for bad in ("", "../x", "a/b", ".hidden", "x" * 200):
            with self.subTest(bad=bad), self.assertRaises(UndoError):
                self.take(bad)
        self.take("same")
        with self.assertRaises(UndoError):
            self.take("same")
        self.assertEqual(snapshot_id("20261219T100000Z-42", "job-3"), "20261219T100000Z-42-job-3")

    def test_only_the_newest_are_kept(self) -> None:
        for number in range(KEEP + 2):
            snap = self.take(f"run-job-{number}")
            os.utime(snap.archive, ns=(number * 10**9, number * 10**9))
        names = sorted(p.name for p in (self.state / "undo").glob("*.tar.gz"))
        self.assertEqual(len(names), KEEP)
        self.assertNotIn("run-job-0.tar.gz", names)
        self.assertNotIn("run-job-1.tar.gz", names)

    def test_several_roots(self) -> None:
        other = self.top / "other"
        other.mkdir()
        (other / "o.txt").write_text("o\n")
        snap = self.take(roots=[self.root, other])
        self.assertEqual(snap.roots, (str(self.root), str(other)))
        (other / "o.txt").write_text("changed\n")
        (self.root / "README.md").unlink()
        self.store.restore("run-job-1")
        self.assertEqual((other / "o.txt").read_text(), "o\n")
        self.assertEqual((self.root / "README.md").read_text(), "readme\n")


class RestoreTest(UndoFixture):
    def test_restore_swaps_and_keeps_what_was_there(self) -> None:
        before = self.tree(self.root)
        self.take()
        (self.root / "src" / "app.py").write_text("print('v2')\n")
        (self.root / "new.txt").write_text("new\n")
        (self.root / "README.md").unlink()
        after_job = self.tree(self.root)
        restored = self.store.restore("run-job-1")
        self.assertEqual(self.tree(self.root), before)
        self.assertEqual(restored.roots, (str(self.root),))
        kept = Path(restored.kept[0])
        self.assertEqual(kept.name, "project.before-undo-" + kept.name.rsplit("-", 1)[1])
        self.assertTrue(kept.name.startswith("project.before-undo-20261219T"))
        self.assertEqual(self.tree(kept), after_job)
        self.assertTrue(os.access(self.root / "run.sh", os.X_OK))
        self.assertEqual(sorted(p.name for p in self.root.parent.iterdir()), ["project", kept.name])

    def test_links_come_back_as_links(self) -> None:
        (self.root / "abs-link").symlink_to("/usr/bin/env")
        (self.root / "rel-link").symlink_to("src/app.py")
        (self.root / "hard.txt").hardlink_to(self.root / "README.md")
        self.take()
        for name in ("abs-link", "rel-link"):
            (self.root / name).unlink()
        self.store.restore("run-job-1")
        self.assertEqual(os.readlink(self.root / "abs-link"), "/usr/bin/env")
        self.assertEqual(os.readlink(self.root / "rel-link"), "src/app.py")
        self.assertEqual((self.root / "hard.txt").read_text(), "readme\n")

    def test_restoring_twice_keeps_both_earlier_versions(self) -> None:
        self.take()
        first = self.store.restore("run-job-1")
        second = self.store.restore("run-job-1")
        self.assertNotEqual(first.kept, second.kept)
        for kept in (*first.kept, *second.kept):
            self.assertTrue(Path(kept).is_dir())

    def test_a_deleted_root_is_put_back(self) -> None:
        self.take()
        import shutil

        shutil.rmtree(self.root)
        restored = self.store.restore("run-job-1")
        self.assertEqual(restored.kept, ("",))
        self.assertEqual((self.root / "README.md").read_text(), "readme\n")

    def test_refused_while_a_job_runs(self) -> None:
        self.take()
        with self.store.job_lock():
            with self.assertRaises(UndoError) as caught:
                self.store.restore("run-job-1")
        self.assertEqual(str(caught.exception), "a write job or a restore is running")
        second = UndoStore(self.state)  # another process's view of the same folder
        with self.store.job_lock(), self.assertRaises(UndoError):
            with second.job_lock():
                pass

    def test_unknown_or_bad_ids(self) -> None:
        for bad in ("missing", "../../etc/passwd", ""):
            with self.subTest(bad=bad), self.assertRaises(UndoError):
                self.store.restore(bad)

    def write_archive(self, undo_id: str, members: list[tuple[tarfile.TarInfo, bytes | None]], roots: list[str]) -> None:
        path = self.state / "undo" / f"{undo_id}.tar.gz"
        with tarfile.open(path, "w:gz") as tar:
            manifest = json.dumps({"version": 1, "roots": roots}).encode()
            info = tarfile.TarInfo("jarvis-undo.json")
            info.size = len(manifest)
            tar.addfile(info, io.BytesIO(manifest))
            for member, data in members:
                tar.addfile(member, io.BytesIO(data) if data is not None else None)

    def member(self, name: str, kind: bytes = tarfile.REGTYPE, data: bytes = b"", link: str = "") -> tuple[tarfile.TarInfo, bytes | None]:
        info = tarfile.TarInfo(name)
        info.type = kind
        info.mode = 0o755 if kind == tarfile.DIRTYPE else 0o644
        info.linkname = link
        info.size = len(data) if kind == tarfile.REGTYPE else 0
        return info, data if kind == tarfile.REGTYPE else None

    def test_a_crafted_archive_cannot_write_outside(self) -> None:
        victim = self.top / "victim.txt"
        cases = {
            "dot-dot": [self.member("root-0", tarfile.DIRTYPE), self.member("root-0/../../victim.txt", data=b"pwned")],
            "absolute": [self.member("root-0", tarfile.DIRTYPE), self.member(str(victim), data=b"pwned")],
            "through a link": [
                self.member("root-0", tarfile.DIRTYPE), self.member("root-0/out", tarfile.SYMTYPE, link=str(self.top)),
                self.member("root-0/out/victim.txt", data=b"pwned"),
            ],
            "link inside a link": [
                self.member("root-0", tarfile.DIRTYPE), self.member("root-0/out", tarfile.SYMTYPE, link=str(self.top)),
                self.member("root-0/out/victim.txt", tarfile.SYMTYPE, link="/etc/passwd"),
            ],
            "device": [self.member("root-0", tarfile.DIRTYPE), self.member("root-0/dev", tarfile.CHRTYPE)],
            "hard link out": [self.member("root-0", tarfile.DIRTYPE), self.member("root-0/h", tarfile.LNKTYPE, link=str(victim))],
            "another root": [self.member("root-0", tarfile.DIRTYPE), self.member("root-1/x", data=b"x")],
        }
        before = self.tree(self.root)
        for name, members in cases.items():
            with self.subTest(name):
                self.write_archive(f"evil-{name.replace(' ', '-')}", members, [str(self.root)])
                with self.assertRaises((UndoError, tarfile.TarError, OSError)):
                    self.store.restore(f"evil-{name.replace(' ', '-')}")
                self.assertFalse(victim.exists())
                self.assertEqual(self.tree(self.root), before)
        leftovers = [p.name for p in self.root.parent.iterdir() if p.name != "project"]
        self.assertEqual(leftovers, [])

    def test_a_bad_manifest_is_refused(self) -> None:
        for roots in ([], ["relative/path"], ["/"], ["/a/../b"], "x"):
            with self.subTest(roots=roots):
                self.write_archive("bad", [], roots)  # type: ignore[arg-type]
                with self.assertRaises(UndoError):
                    self.store.restore("bad")


class ListAndCliTest(UndoFixture):
    def test_list_newest_first(self) -> None:
        first = self.take("run-job-1")
        os.utime(first.archive, ns=(10**9, 10**9))
        self.take("run-job-2")
        listed = self.store.list()
        self.assertEqual([item.id for item in listed], ["run-job-2", "run-job-1"])
        self.assertEqual(listed[0].roots, (str(self.root),))
        self.assertEqual(listed[0].entries, 4)
        self.assertTrue(listed[0].created.startswith("2026-12-19T10:00"))

    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli(["--state-dir", str(self.state), *args])
        return code, out.getvalue()

    def test_cli_list_and_restore(self) -> None:
        self.assertEqual(self.run_cli("--list"), (0, "no undo snapshots\n"))
        self.take()
        code, out = self.run_cli("--list")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("run-job-1  2026-12-19T10:00"))
        (self.root / "README.md").write_text("changed\n")
        code, out = self.run_cli("run-job-1")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith(f"restored {self.root}; what was there is kept in {self.root}.before-undo-"))
        self.assertEqual((self.root / "README.md").read_text(), "readme\n")

    def test_cli_errors(self) -> None:
        self.assertEqual(self.run_cli("missing"), (1, "jarvis undo: there is no undo snapshot named missing\n"))
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            cli(["--state-dir", str(self.state)])


class SnapshotRaceTest(UndoFixture):
    """A command left running (or a race) can change the root while it is archived."""

    def test_a_fifo_swapped_in_after_the_check_neither_blocks_nor_is_read(self) -> None:
        fifo = self.root / "src" / "app.py"
        real_walk = undo._walk
        passes: list[str] = []

        def walk(root, stop=None):
            passes.append(root)  # the first pass counts, the second archives
            for path, info in real_walk(root, stop):
                if path == str(fifo) and len(passes) == 2:
                    # Between the walk's lstat and the open, the file becomes a FIFO with no writer.
                    os.unlink(path)
                    os.mkfifo(path)
                yield path, info

        done = threading.Event()
        errors: list[BaseException] = []

        def take() -> None:
            try:
                with mock.patch.object(undo, "_walk", walk):
                    self.take()
            except BaseException as exc:  # recorded for the assertion
                errors.append(exc)
            finally:
                done.set()

        threading.Thread(target=take, daemon=True).start()
        self.assertTrue(done.wait(5), "the snapshot blocked on a FIFO")
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], UndoError)
        self.assertIn("changed while the undo snapshot was taken", str(errors[0]))
        self.assertEqual([p.name for p in (self.state / "undo").iterdir() if p.name.endswith(".tmp")], [])

    def test_an_entry_that_vanishes_or_a_root_that_is_not_a_folder_is_a_clear_error(self) -> None:
        real_lstat = os.lstat

        def lstat(path, *args, **kwargs):
            if str(path).endswith("README.md"):
                raise FileNotFoundError(2, "No such file or directory")
            return real_lstat(path, *args, **kwargs)

        with mock.patch.object(undo.os, "lstat", lstat), self.assertRaisesRegex(UndoError, "changed while the undo snapshot"):
            self.take()
        link = self.top / "link"
        link.symlink_to(self.root)
        with self.assertRaisesRegex(UndoError, "no longer a plain folder"):
            self.take("run-job-2", [link])
        with self.assertRaisesRegex(UndoError, "no longer exists"):
            self.take("run-job-3", [self.top / "gone"])

    def test_a_stop_ends_the_snapshot_and_leaves_nothing(self) -> None:
        stop = threading.Event()
        stop.set()
        with self.store.job_lock(), self.assertRaisesRegex(UndoError, "stopped"):
            self.store.snapshot("run-job-1", [self.root], stop=stop)
        self.assertEqual(list((self.state / "undo").glob("*.tar.gz")), [])
        self.assertEqual(list((self.state / "undo").glob("*.tmp")), [])


class RestoreModesTest(UndoFixture):
    def test_folder_modes_are_put_back(self) -> None:
        (self.root / "private").mkdir()
        (self.root / "private" / "notes.txt").write_text("n\n")
        (self.root / "readonly").mkdir()
        (self.root / "readonly" / "f").write_text("r\n")
        os.chmod(self.root / "private", 0o700)
        os.chmod(self.root / "readonly", 0o555)
        os.chmod(self.root, 0o700)
        self.addCleanup(os.chmod, self.root / "readonly", 0o755)
        self.take()
        (self.root / "src" / "app.py").write_text("print('v2')\n")
        old_umask = os.umask(0o022)
        try:
            self.store.restore("run-job-1")
        finally:
            os.umask(old_umask)
        mode = lambda path: stat.S_IMODE(os.stat(path).st_mode)  # noqa: E731
        self.assertEqual(mode(self.root), 0o700)
        self.assertEqual(mode(self.root / "private"), 0o700)
        self.assertEqual(mode(self.root / "readonly"), 0o555)
        self.assertEqual(mode(self.root / "src"), 0o755)
        self.assertEqual((self.root / "src" / "app.py").read_text(), "print('v1')\n")

    def test_a_failed_swap_leaves_no_staged_copy(self) -> None:
        self.take()
        with mock.patch.object(UndoStore, "_swap", side_effect=PermissionError(1, "Operation not permitted")):
            with self.assertRaises(PermissionError):
                self.store.restore("run-job-1")
        self.assertEqual(sorted(p.name for p in self.root.parent.iterdir()), ["project"])


if __name__ == "__main__":
    unittest.main()
