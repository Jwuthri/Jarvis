"""Child processes of the local voice: their environment, how they stop, and their private folder."""

from __future__ import annotations

import asyncio
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from jarvis.live.local_voice import proc

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def install_fixture(test: unittest.TestCase, name: str) -> Path:
    """A copy of the fixture script ``name`` in a fresh 0700 folder, mode 0755, run by this interpreter.

    The copy's first line names this test's Python, so the script runs the same way on every computer.
    """
    folder = Path(tempfile.mkdtemp(prefix="jarvis-fixture-"))
    test.addCleanup(shutil.rmtree, folder, True)
    _, rest = (FIXTURES / name).read_text(encoding="utf-8").split("\n", 1)
    target = folder / name
    target.write_text(f"#!{sys.executable}\n{rest}", encoding="utf-8")
    target.chmod(0o755)
    return target


def dead_pid() -> int:
    """The id of a process that has ended."""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


class ChildEnvTest(unittest.TestCase):
    def test_exactly_four_variables(self) -> None:
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "secret", "LANG": "de_DE.UTF-8"}):
            env = proc.child_env("/tmp/x")
        self.assertEqual(set(env), {"PATH", "HOME", "TMPDIR", "LANG"})
        self.assertEqual(env["PATH"], "/usr/bin:/bin")
        self.assertEqual(env["TMPDIR"], "/tmp/x")
        self.assertEqual(env["LANG"], "de_DE.UTF-8")
        self.assertEqual(env["HOME"], str(Path.home()))

    def test_lang_default(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("LANG", None)
            self.assertEqual(proc.child_env("/tmp/x")["LANG"], "en_US.UTF-8")


class StopProcessTest(unittest.IsolatedAsyncioTestCase):
    async def test_kills_and_reaps(self) -> None:
        child = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(30)")
        started = time.monotonic()
        await proc.stop_process(child)
        self.assertIsNotNone(child.returncode)
        self.assertLess(time.monotonic() - started, 2.0)
        with self.assertRaises(ProcessLookupError):
            os.kill(child.pid, 0)

    async def test_an_ended_process(self) -> None:
        child = await asyncio.create_subprocess_exec(sys.executable, "-c", "raise SystemExit(4)")
        await child.wait()
        await proc.stop_process(child)
        self.assertEqual(child.returncode, 4)


class SayFolderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="jarvis-root-")
        self.addCleanup(shutil.rmtree, self.root, True)
        patcher = mock.patch.object(proc.tempfile, "gettempdir", return_value=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("_folder", "_folder_pid"):
            self.addCleanup(setattr, proc, name, getattr(proc, name))
            setattr(proc, name, None)

    def test_private_and_one_per_process(self) -> None:
        folder = proc.say_folder()
        self.assertEqual(os.path.dirname(folder), self.root)
        self.assertTrue(os.path.basename(folder).startswith(f"jarvis-say-{os.getpid()}-"))
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        self.assertEqual(proc.say_folder(), folder)

    def test_a_removed_folder_is_made_again(self) -> None:
        folder = proc.say_folder()
        os.rmdir(folder)
        again = proc.say_folder()
        self.assertTrue(os.path.isdir(again))

    def test_stale_folders_of_ended_processes_are_removed(self) -> None:
        dead = os.path.join(self.root, f"jarvis-say-{dead_pid()}-abc")
        live = os.path.join(self.root, f"jarvis-say-{os.getppid()}-abc")
        other = os.path.join(self.root, "something-else")
        for path in (dead, live, other):
            os.mkdir(path)
        Path(dead, "s1.txt").write_text("old", encoding="utf-8")
        proc.say_folder()
        self.assertFalse(os.path.exists(dead))
        self.assertTrue(os.path.isdir(live))
        self.assertTrue(os.path.isdir(other))


if __name__ == "__main__":
    unittest.main()
