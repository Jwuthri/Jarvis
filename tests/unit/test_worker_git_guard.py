"""The git guard in temporary folders: finding repositories (folders, pointer files, commondir), the
paths it locks and guards, the strict config reader, and disarming what a job changed or created.
The real sandbox enforcing the locks runs in tests/integration/test_sandbox_macos.py."""

import os
import tempfile
import unittest
from pathlib import Path

from jarvis.worker.git_guard import DISABLED_SUFFIX, disarm, safe_config, scan

INIT_CONFIG = "[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n\tlogallrefupdates = true\n"


def make_gitdir(path: Path, config: str = INIT_CONFIG) -> Path:
    (path / "hooks").mkdir(parents=True)
    (path / "objects").mkdir()
    (path / "HEAD").write_text("ref: refs/heads/main\n")
    (path / "config").write_text(config)
    (path / "hooks" / "pre-commit.sample").write_text("#!/bin/sh\n")
    return path


class GitGuardFixture(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name)) / "root"
        self.root.mkdir()

    def rel(self, paths) -> list[str]:
        return sorted(os.path.relpath(path, self.root) for path in paths)


class ScanTest(GitGuardFixture):
    def test_folders_pointer_files_and_commondir(self) -> None:
        make_gitdir(self.root / ".git")
        (self.root / "lib" / "sub").mkdir(parents=True)
        make_gitdir(self.root / ".git" / "modules" / "sub")
        (self.root / "lib" / "sub" / ".git").write_text("gitdir: ../../.git/modules/sub\n")
        worktree = make_gitdir(self.root / "wt-meta")
        (worktree / "commondir").write_text("../shared\n")
        make_gitdir(self.root / "shared")
        (self.root / "wt").mkdir()
        (self.root / "wt" / ".git").write_text(f"gitdir: {worktree}\n")
        (self.root / "notes").mkdir()
        (self.root / "notes" / ".git").write_text("not a pointer\n")
        found = scan([str(self.root)])
        self.assertEqual(self.rel(found.gitdirs), [".git", ".git/modules/sub", "shared", "wt-meta"])
        # Every path that leads to a repository is locked; the root itself is locked by the sandbox.
        self.assertEqual(
            self.rel(found.locked),
            [".git", ".git/modules", ".git/modules/sub", "lib", "lib/sub", "lib/sub/.git", "shared", "wt", "wt-meta", "wt/.git"],
        )
        self.assertIn(str(self.root / ".git" / "config"), found.guarded)
        self.assertIn(str(self.root / ".git" / "hooks"), found.guarded)
        self.assertIn(str(self.root / "shared" / "worktrees"), found.guarded)
        self.assertIn(str(self.root / ".git" / "hooks" / "pre-commit.sample"), found.fingerprints)

    def test_a_pointer_outside_the_roots_is_not_followed(self) -> None:
        with tempfile.TemporaryDirectory() as elsewhere:
            make_gitdir(Path(elsewhere) / "repo.git")
            (self.root / ".git").write_text(f"gitdir: {os.path.realpath(elsewhere)}/repo.git\n")
            self.assertEqual(scan([str(self.root)]).gitdirs, ())

    def test_an_unreadable_folder_raises(self) -> None:
        (self.root / "closed").mkdir()
        os.chmod(self.root / "closed", 0)
        self.addCleanup(os.chmod, self.root / "closed", 0o755)
        if os.access(self.root / "closed", os.R_OK):
            self.skipTest("running as a user who can read any folder")
        with self.assertRaises(OSError):
            scan([str(self.root)])


class SafeConfigTest(unittest.TestCase):
    def test_what_git_init_remote_add_and_branch_write_is_safe(self) -> None:
        self.assertTrue(safe_config(
            INIT_CONFIG + "\tignorecase = true\n\tprecomposeunicode = true\n"
            '[remote "origin"]\n\turl = https://example.invalid/r.git\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
            '[branch "main"]\n\tremote = origin\n\tmerge = refs/heads/main\n# a comment\n; another\n'
            "[user]\n\tname = Jarvis worker\n\temail = jarvis-worker@localhost\n"
        ))

    def test_anything_that_can_run_a_program_or_is_not_understood_is_unsafe(self) -> None:
        for text in (
            "[core]\n\tfsmonitor = touch /tmp/x\n",
            "[core]\n\thooksPath = ../hooks\n",
            "[core]\n\tpager = sh\n",
            "[core]\n\tsshCommand = sh\n",
            "[alias]\n\tst = !sh\n",
            '[filter "x"]\n\tclean = sh\n',
            '[diff "x"]\n\ttextconv = sh\n',
            "[include]\n\tpath = ../evil.cfg\n",
            '[includeIf "gitdir:/"]\n\tpath = ../evil.cfg\n',
            "[core] fsmonitor = sh\n",  # a key on the section line
            "[core]\n\tbare = false \\\n\tfsmonitor = sh\n",  # a continued value
            "\tbare = false\n",  # a key before any section
            "[core\n",
            "[core]\n\t=x\n",
        ):
            with self.subTest(text=text):
                self.assertFalse(safe_config(text))


class DisarmTest(GitGuardFixture):
    def test_a_new_repository_keeps_a_safe_config_and_its_samples(self) -> None:
        before = scan([str(self.root)])
        make_gitdir(self.root / "new" / ".git")
        self.assertEqual(disarm(before, [str(self.root)]), [])

    def test_what_could_run_outside_the_sandbox_is_renamed(self) -> None:
        make_gitdir(self.root / ".git")
        before = scan([str(self.root)])
        (self.root / ".git" / "config").write_text(INIT_CONFIG + "\tfsmonitor = touch /tmp/x\n")
        (self.root / ".git" / "hooks" / "post-checkout").write_text("#!/bin/sh\n")
        (self.root / ".git" / "hooks" / "pre-commit.sample").write_text("#!/bin/sh\necho changed\n")
        (self.root / ".git" / "hooks" / "pre-push").symlink_to("../../run.sh")
        make_gitdir(self.root / "new" / ".git", INIT_CONFIG + "[alias]\n\tst = !sh\n")
        (self.root / "evil").mkdir()
        (self.root / "evil" / "config").write_text("[core]\n\tpager = sh\n")
        (self.root / "w").mkdir()
        (self.root / "w" / ".git").write_text("gitdir: ../evil\n")
        (self.root / ".git" / "config.disabled-by-user").write_text("ignored: not a control file\n")
        disabled = disarm(before, [str(self.root)])
        self.assertEqual(
            self.rel(disabled),
            [".git/config", ".git/hooks/post-checkout", ".git/hooks/pre-commit.sample", ".git/hooks/pre-push",
             "evil/config", "new/.git/config"],
        )
        for path in disabled:
            self.assertFalse(os.path.lexists(path))
            self.assertTrue(os.path.lexists(path + DISABLED_SUFFIX))
        # Disabled once: a second look finds nothing new to disarm against the scan that renamed them.
        self.assertEqual(disarm(scan([str(self.root)]), [str(self.root)]), [])

    def test_a_hooks_folder_kept_in_the_work_tree_is_guarded_and_checked_through_the_link(self) -> None:
        make_gitdir(self.root / ".git")
        (self.root / "githooks").mkdir()
        (self.root / "githooks" / "pre-commit").write_text("#!/bin/sh\nmake lint\n")
        os.rename(self.root / ".git" / "hooks", self.root / "old-hooks")
        (self.root / ".git" / "hooks").symlink_to("../githooks")
        before = scan([str(self.root)])
        self.assertIn(str(self.root / "githooks"), before.guarded)
        (self.root / "githooks" / "pre-commit").write_text("#!/bin/sh\ntouch /tmp/x\n")
        self.assertEqual(self.rel(disarm(before, [str(self.root)])), [".git/hooks/pre-commit"])
        self.assertTrue((self.root / "githooks" / f"pre-commit{DISABLED_SUFFIX}").exists())

    def test_a_renamed_copy_never_replaces_another(self) -> None:
        make_gitdir(self.root / ".git")
        before = scan([str(self.root)])
        (self.root / ".git" / "config").write_text("[core]\n\tpager = sh\n")
        (self.root / ".git" / f"config{DISABLED_SUFFIX}").write_text("older\n")
        self.assertEqual(self.rel(disarm(before, [str(self.root)])), [".git/config"])
        self.assertEqual((self.root / ".git" / f"config{DISABLED_SUFFIX}").read_text(), "older\n")
        self.assertTrue((self.root / ".git" / f"config{DISABLED_SUFFIX}-2").exists())

    def test_an_unchanged_repository_is_left_alone(self) -> None:
        make_gitdir(self.root / ".git", INIT_CONFIG + "[alias]\n\tst = status\n")  # the user's own alias
        before = scan([str(self.root)])
        (self.root / "file.txt").write_text("work\n")
        self.assertEqual(disarm(before, [str(self.root)]), [])
        self.assertTrue((self.root / ".git" / "config").exists())


if __name__ == "__main__":
    unittest.main()
