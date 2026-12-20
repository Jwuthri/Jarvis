"""One brain per state folder: the lock, and the brain's refusal to start on a folder another brain holds."""

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jarvis import __main__ as cli
from jarvis.state_lock import LOCK_FILE, StateDirBusy, lock_state_dir


class StateLockTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"

    def test_a_second_lock_on_the_folder_is_refused_until_the_first_is_released(self) -> None:
        fd = lock_state_dir(self.state)
        self.assertEqual(stat.S_IMODE(os.stat(self.state).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.state / LOCK_FILE).st_mode), 0o600)
        with self.assertRaisesRegex(StateDirBusy, "another Jarvis brain uses the state folder"):
            lock_state_dir(self.state)
        os.close(fd)
        os.close(lock_state_dir(self.state))

    def test_the_brain_does_not_start_on_a_folder_another_brain_holds(self) -> None:
        fd = lock_state_dir(self.state)
        self.addCleanup(os.close, fd)
        # main() configures the root logger; that must not outlive this test.
        with mock.patch.object(cli.logging, "basicConfig"), self.assertLogs("jarvis", "ERROR") as logs:
            code = cli.main(["serve", "--backend", "fake", "--state-dir", str(self.state)])
        self.assertEqual(code, 1)
        self.assertIn("the brain cannot start: another Jarvis brain uses the state folder", logs.output[0])
        self.assertFalse((self.state / "memory").exists())


if __name__ == "__main__":
    unittest.main()
