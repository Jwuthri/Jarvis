"""WritePolicy (roots, symlinks, .git, deny rules, protected folders), the tool path check, the three
write tools with a fake sandbox job, execute's errors, redaction and audit records, and the audit line
of a write call."""

import json
import os
import site
import stat
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path

from jarvis.worker import write_tools
from jarvis.worker.audit import AuditLog
from jarvis.worker.fs_tools import ToolCancelled
from jarvis.worker.policy import (
    CREDENTIAL_STORE,
    EMPTY_PATH,
    GIT_FOLDER,
    HOME_HIDDEN,
    INVALID_PATH,
    LINK_LEAVES,
    NOT_A_FILE,
    OUTSIDE_WRITE_ROOTS,
    SECRET_FILE,
    WritePolicy,
    check_tool_paths,
    default_protected,
    write_protected,
)
from jarvis.worker.redact import redact
from jarvis.worker.sandbox import CommandResult, CommandStopped
from jarvis.worker.write_tools import (
    AUDIT_COMMAND_MAX_CHARS,
    COMMAND_MAX_CHARS,
    WRITE_MAX_BYTES,
    WRITE_TOOL_DECLARATIONS,
    WRITE_TOOL_NAMES,
    describe_call,
    execute,
)

FAKE_SK = "sk-FAKEFAKEFAKEFAKEFAKEFAKE0000"


class FakeJob:
    """A SandboxJob stand-in: records each command and returns a scripted result."""

    def __init__(self, result: CommandResult | Exception | None = None) -> None:
        self.result = result or CommandResult(0, "ok\n", False, False)
        self.calls: list[tuple[str, Path, float, threading.Event | None]] = []

    def run(self, command, cwd, timeout_s, *, cancel=None):
        self.calls.append((command, cwd, timeout_s, cancel))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class Fixture(unittest.TestCase):
    """A home folder with a project (the write root), a protected checkout and state folder, and an
    outside folder."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = Path(os.path.realpath(tmp.name))
        self.top = top
        self.home = top / "home"
        self.root = self.home / "project"
        self.outside = top / "outside"
        self.state = self.home / ".jarvis"
        self.checkout = top / "jarvis-checkout"
        for folder in (self.root / "src", self.outside, self.state, self.checkout, self.home / ".ssh"):
            folder.mkdir(parents=True)
        (self.root / "src" / "app.py").write_text("print('hello')\n")
        (self.outside / "notes.txt").write_text("outside\n")
        self.protected = [self.state, self.checkout]
        self.policy = WritePolicy([self.root], self.home, protected=self.protected)
        self.cancel = threading.Event()

    def check(self, path: str):
        return self.policy.check(path, base=self.policy.base)

    def call(self, name: str, args, job: FakeJob | None = None):
        return execute(self.policy, job or FakeJob(), name, args, cancel=self.cancel)


class WriteRootsTest(Fixture):
    def test_good_roots_are_resolved_and_deduplicated(self) -> None:
        link = self.home / "link-to-project"
        link.symlink_to(self.root)
        policy = WritePolicy([self.root, link, self.outside], self.home, protected=self.protected)
        self.assertEqual(policy.roots, [self.root, self.outside])
        self.assertEqual(policy.base, self.root)

    def test_bad_roots_are_rejected(self) -> None:
        (self.root / "file.txt").write_text("x")
        (self.root / "repo" / ".git" / "objects").mkdir(parents=True)
        (self.root / "secrets").mkdir()
        cases = {
            "none": [],
            "missing": [self.root / "missing"],
            "a file": [self.root / "file.txt"],
            "file system root": [Path("/")],
            "home": [self.home],
            "holds home": [self.top],
            "hidden in home": [self.home / ".ssh"],
            "denied by name": [self.root / "secrets"],
            "inside .git": [self.root / "repo" / ".git" / "objects"],
            "the .git folder": [self.root / "repo" / ".git"],
            "inside the state folder": [self.state],
            "inside the checkout": [self.checkout],
            "holds the checkout": [self.top / "jarvis-checkout"],
        }
        for name, roots in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                WritePolicy(roots, self.home, protected=self.protected)
        inner = self.checkout / "web"
        inner.mkdir()
        with self.assertRaises(ValueError):
            WritePolicy([inner], self.home, protected=self.protected)
        holder = self.top / "holder"
        (holder / "state").mkdir(parents=True)
        with self.assertRaises(ValueError):
            WritePolicy([holder], self.home, protected=[holder / "state"])

    def test_the_default_protected_folders(self) -> None:
        protected = default_protected(Path("~/.jarvis"))
        self.assertEqual(protected[0], Path("~/.jarvis").expanduser())
        checkout = protected[1]
        self.assertTrue((checkout / "brain" / "jarvis" / "worker" / "policy.py").exists())


class WriteCheckTest(Fixture):
    def test_relative_absolute_and_tilde_paths(self) -> None:
        verdict = self.check("src/app.py")
        self.assertTrue(verdict.allowed)
        self.assertEqual(verdict.path, self.root / "src" / "app.py")
        self.assertTrue(self.check(str(self.root / "new" / "deep" / "file.txt")).allowed)
        self.assertEqual(self.check("~/project/src/app.py").path, self.root / "src" / "app.py")
        self.assertEqual(self.check("~/elsewhere.txt").reason, OUTSIDE_WRITE_ROOTS)

    def test_outside_paths(self) -> None:
        for path in ("../outside.txt", "src/../../x", str(self.outside / "notes.txt"), "/etc/hosts", "."):
            with self.subTest(path):
                self.assertFalse(self.check(path).allowed)
        self.assertEqual(self.check(str(self.outside / "notes.txt")).reason, OUTSIDE_WRITE_ROOTS)
        self.assertEqual(self.check(".").reason, NOT_A_FILE)  # the root itself is a folder

    def test_deny_rules_are_the_read_policys(self) -> None:
        self.assertEqual(self.check("deploy/prod.env").reason, SECRET_FILE)
        self.assertEqual(self.check("conf/.SSH/config").reason, CREDENTIAL_STORE)
        self.assertEqual(self.check("~/.zshrc").reason, HOME_HIDDEN)
        self.assertEqual(self.check("api_token").reason, SECRET_FILE)

    def test_git_folders_in_every_case(self) -> None:
        (self.root / ".git").mkdir()
        for path in (".git/config", ".git/hooks/pre-commit", "sub/.git/HEAD", ".GIT/config", ".Git/hooks/x"):
            with self.subTest(path):
                self.assertEqual(self.check(path).reason, GIT_FOLDER)
        self.assertTrue(self.check(".gitignore").allowed)
        self.assertTrue(self.check(".github/workflows/ci.yml").allowed)
        (self.root / "hooks").symlink_to(self.root / ".git")
        self.assertEqual(self.check("hooks/config").reason, GIT_FOLDER)

    def test_symlinks_inside_the_root_are_followed(self) -> None:
        (self.root / "alias").symlink_to(self.root / "src")
        (self.root / "app-link.py").symlink_to(self.root / "src" / "app.py")
        self.assertEqual(self.check("alias/app.py").path, self.root / "src" / "app.py")
        self.assertEqual(self.check("app-link.py").path, self.root / "src" / "app.py")

    def test_symlinks_that_leave_the_root_are_refused(self) -> None:
        (self.root / "out").symlink_to(self.outside)
        (self.root / "out-file").symlink_to(self.outside / "notes.txt")
        (self.root / "dangling").symlink_to(self.outside / "missing.txt")
        self.assertEqual(self.check("out/new.txt").reason, LINK_LEAVES)
        self.assertEqual(self.check("out-file").reason, LINK_LEAVES)
        self.assertEqual(self.check("dangling").reason, LINK_LEAVES)
        # A link that leaves and comes back is refused too: the outside link could change.
        (self.outside / "back").symlink_to(self.root / "src")
        self.assertEqual(self.check("out/back/app.py").reason, LINK_LEAVES)

    def test_a_link_to_another_write_root_is_fine(self) -> None:
        policy = WritePolicy([self.root, self.outside], self.home, protected=self.protected)
        (self.root / "other").symlink_to(self.outside)
        self.assertEqual(policy.check("other/notes.txt", base=policy.base).path, self.outside / "notes.txt")

    def test_folders_and_special_files_cannot_be_written(self) -> None:
        self.assertEqual(self.check("src").reason, NOT_A_FILE)
        os.mkfifo(self.root / "pipe")
        self.assertEqual(self.check("pipe").reason, NOT_A_FILE)

    def test_empty_and_invalid_paths(self) -> None:
        self.assertEqual(self.check("").reason, EMPTY_PATH)
        self.assertEqual(self.check("  ").reason, EMPTY_PATH)
        self.assertEqual(self.check("a\x00b").reason, INVALID_PATH)
        self.assertEqual(self.check("\ud800.txt").reason, INVALID_PATH)
        self.assertEqual(self.policy.check(None, base=self.policy.base).reason, EMPTY_PATH)  # type: ignore[arg-type]

    def test_root_of_and_display(self) -> None:
        other = self.top / "other"
        other.mkdir()
        policy = WritePolicy([self.root, other], self.home, protected=self.protected)
        self.assertEqual(policy.root_of(other / "app.py"), other)
        self.assertEqual(policy.root_of(self.root / "src" / "app.py"), self.root)
        self.assertEqual(policy.display(self.root / "src" / "app.py"), "src/app.py")

    def test_nested_roots_are_refused(self) -> None:
        # The inner root's undo copy would sit inside the outer root, so a restore could never finish.
        nested = self.root / "src"
        for roots in ([self.root, nested], [nested, self.root]):
            with self.subTest(roots=roots), self.assertRaisesRegex(ValueError, "must not overlap the write root"):
                WritePolicy(roots, self.home, protected=self.protected)
        self.assertEqual(WritePolicy([self.root, self.root], self.home, protected=self.protected).roots, [self.root])

    def test_the_python_that_runs_the_brain_is_protected(self) -> None:
        # The sandbox launcher starts on this Python before the sandbox is in place.
        protected = write_protected(self.top / "state")
        for path in (sys.prefix, os.path.dirname(os.path.realpath(sys.executable)), *site.getsitepackages()):
            self.assertIn(Path(path), protected)
        self.assertEqual(protected[:2], default_protected(self.top / "state"))
        venv_like = Path(sys.prefix)
        with self.assertRaisesRegex(ValueError, "Jarvis's own code or state"):
            WritePolicy([venv_like], Path("/nonexistent-home"), protected=protected)


class ToolPathTest(Fixture):
    def test_good_tool_paths(self) -> None:
        tools = self.top / "opt" / "tools"
        tools.mkdir(parents=True)
        self.assertEqual(check_tool_paths([tools, tools, self.outside], self.home, protected=self.protected), [tools, self.outside])

    def test_bad_tool_paths(self) -> None:
        pyenv = self.home / ".pyenv" / "versions" / "3.12"
        pyenv.mkdir(parents=True)
        bad = (self.root / "missing", Path("/"), self.home, self.top, self.home / ".ssh", pyenv, self.state, self.checkout)
        for path in bad:
            with self.subTest(path=path), self.assertRaises(ValueError):
                check_tool_paths([path], self.home, protected=self.protected)


class WriteFileTest(Fixture):
    def test_create_with_parent_folders(self) -> None:
        call = self.call("write_file", {"path": "docs/guide/intro.md", "content": "# Intro\n"})
        self.assertFalse(call.result.is_error)
        self.assertEqual(call.result.content, "created docs/guide/intro.md (8 bytes)")
        self.assertEqual((self.root / "docs" / "guide" / "intro.md").read_text(), "# Intro\n")
        self.assertEqual(call.audit, write_tools.WriteAudit("write_file", str(self.root / "docs/guide/intro.md"), "allowed", 8))

    def test_replace_keeps_the_mode_and_leaves_no_temporary_file(self) -> None:
        script = self.root / "src" / "run.sh"
        script.write_text("old\n")
        script.chmod(0o750)
        call = self.call("write_file", {"path": "src/run.sh", "content": "new\n"})
        self.assertEqual(call.result.content, "replaced src/run.sh (4 bytes)")
        self.assertEqual(script.read_text(), "new\n")
        self.assertEqual(stat.S_IMODE(script.stat().st_mode), 0o750)
        self.assertEqual(sorted(os.listdir(self.root / "src")), ["app.py", "run.sh"])

    def test_an_empty_file_and_unicode(self) -> None:
        self.assertFalse(self.call("write_file", {"path": "empty.txt", "content": ""}).result.is_error)
        self.assertEqual((self.root / "empty.txt").read_bytes(), b"")
        self.call("write_file", {"path": "u.txt", "content": "héllo ✓"})
        self.assertEqual((self.root / "u.txt").read_text(encoding="utf-8"), "héllo ✓")

    def test_the_size_cap(self) -> None:
        call = self.call("write_file", {"path": "big.txt", "content": "x" * (WRITE_MAX_BYTES + 1)})
        self.assertTrue(call.result.is_error)
        self.assertIn(f"at most {WRITE_MAX_BYTES} bytes", call.result.content)
        self.assertFalse((self.root / "big.txt").exists())
        self.assertFalse(self.call("write_file", {"path": "max.txt", "content": "x" * WRITE_MAX_BYTES}).result.is_error)

    def test_refusals(self) -> None:
        (self.root / ".git").mkdir()
        for path, reason in ((".git/config", GIT_FOLDER), ("../escape.txt", OUTSIDE_WRITE_ROOTS), ("prod.env", SECRET_FILE)):
            with self.subTest(path):
                call = self.call("write_file", {"path": path, "content": "x"})
                self.assertTrue(call.result.is_error)
                self.assertEqual(call.result.verdict, "denied")
                self.assertEqual(call.result.content, f"Refused by the write policy: {reason}")
                self.assertEqual(call.audit.verdict, "denied")
                self.assertEqual(call.audit.target, path)
        self.assertFalse((self.root / ".git" / "config").exists())

    def test_the_redaction_mark_is_never_written_back(self) -> None:
        (self.root / "settings.ini").write_text(f"api_key = {FAKE_SK}\nname = app\n")
        call = self.call("write_file", {"path": "settings.ini", "content": "api_key = [redacted]\nname = new\n"})
        self.assertTrue(call.result.is_error)
        self.assertIn("stands for a hidden value", call.result.content)
        edit = self.call("edit_file", {"path": "settings.ini", "old_text": "name = app", "new_text": "api_key = [redacted]"})
        self.assertTrue(edit.result.is_error)
        self.assertFalse(self.call("edit_file", {"path": "settings.ini", "old_text": "name = app", "new_text": "name = new"}).result.is_error)
        self.assertEqual((self.root / "settings.ini").read_text(), f"api_key = {FAKE_SK}\nname = new\n")

    def test_a_folder_swapped_for_a_link_after_the_check_is_refused(self) -> None:
        class Stale(WritePolicy):
            """Answers as if the check had run before the folder was swapped for a symlink."""

            def check(self, path, *, base):
                verdict = super().check(path, base=base)
                return verdict if not path.startswith("swapped/") else type(verdict)(True, base / path, "allowed")

        policy = Stale([self.root], self.home, protected=self.protected)
        (self.root / "swapped").symlink_to(self.outside)
        call = execute(policy, FakeJob(), "write_file", {"path": "swapped/notes.txt", "content": "pwned"}, cancel=self.cancel)
        self.assertTrue(call.result.is_error)
        self.assertIn("not a plain folder", call.result.content)
        self.assertEqual((self.outside / "notes.txt").read_text(), "outside\n")

    def test_a_file_swapped_for_a_fifo_is_refused(self) -> None:
        class Stale(WritePolicy):
            def check(self, path, *, base):
                return type(super().check("x.txt", base=base))(True, base / path, "allowed")

        policy = Stale([self.root], self.home, protected=self.protected)
        os.mkfifo(self.root / "pipe")
        call = execute(policy, FakeJob(), "write_file", {"path": "pipe", "content": "x"}, cancel=self.cancel)
        self.assertEqual(call.result.verdict, "denied")


class EditFileTest(Fixture):
    def test_exactly_one_occurrence(self) -> None:
        call = self.call("edit_file", {"path": "src/app.py", "old_text": "hello", "new_text": "bye"})
        self.assertEqual(call.result.content, "edited src/app.py: replaced 1 occurrence at line 1 (13 bytes now)")
        self.assertEqual((self.root / "src" / "app.py").read_text(), "print('bye')\n")
        self.assertEqual(call.audit.bytes, 13)

    def test_zero_or_several_occurrences(self) -> None:
        (self.root / "twice.txt").write_text("a\na\n")
        missing = self.call("edit_file", {"path": "twice.txt", "old_text": "b", "new_text": "c"})
        self.assertEqual(missing.result.content, "Error: old_text was not found in the file")
        several = self.call("edit_file", {"path": "twice.txt", "old_text": "a", "new_text": "c"})
        self.assertIn("occurs 2 times", several.result.content)
        self.assertEqual((self.root / "twice.txt").read_text(), "a\na\n")

    def test_deleting_text_and_the_line_number(self) -> None:
        (self.root / "f.txt").write_text("one\ntwo\nthree\n")
        call = self.call("edit_file", {"path": "f.txt", "old_text": "three\n", "new_text": ""})
        self.assertIn("at line 3", call.result.content)
        self.assertEqual((self.root / "f.txt").read_text(), "one\ntwo\n")

    def test_errors(self) -> None:
        (self.root / "bin.dat").write_bytes(b"\xff\xfe\x00")
        cases = {
            "no such file": {"path": "nope.txt", "old_text": "a", "new_text": "b"},
            "not UTF-8": {"path": "bin.dat", "old_text": "a", "new_text": "b"},
            "must not be empty": {"path": "src/app.py", "old_text": "", "new_text": "b"},
            "is required": {"path": "src/app.py", "old_text": "a"},
        }
        for expected, args in cases.items():
            with self.subTest(expected):
                call = self.call("edit_file", args)
                self.assertTrue(call.result.is_error)
                self.assertIn(expected, call.result.content)

    def test_the_mode_is_kept(self) -> None:
        (self.root / "src" / "app.py").chmod(0o600)
        self.call("edit_file", {"path": "src/app.py", "old_text": "hello", "new_text": "x"})
        self.assertEqual(stat.S_IMODE((self.root / "src" / "app.py").stat().st_mode), 0o600)


class RunCommandTest(Fixture):
    def test_the_command_runs_in_the_first_root_with_the_default_timeout(self) -> None:
        job = FakeJob(CommandResult(0, "built\n", False, False))
        call = self.call("run_command", {"command": "make"}, job)
        self.assertEqual(job.calls, [("make", self.root, 60, self.cancel)])
        self.assertEqual(call.result.content, "exit code 0\nbuilt\n")
        self.assertFalse(call.result.is_error)
        self.assertEqual(call.audit, write_tools.WriteAudit("run_command", "make", "allowed", 6, 0, False))

    def test_failure_timeout_and_no_output(self) -> None:
        call = self.call("run_command", {"command": "false"}, FakeJob(CommandResult(1, "", False, False)))
        self.assertEqual(call.result.content, "exit code 1\n(no output)")
        self.assertTrue(call.result.is_error)
        call = self.call("run_command", {"command": "sleep 9", "timeout_s": 2}, FakeJob(CommandResult(-15, "", True, False)))
        self.assertIn("ran past its timeout of 2 s", call.result.content)
        self.assertTrue(call.result.is_error)
        self.assertTrue(call.audit.timed_out)

    def test_output_is_redacted_and_never_audited(self) -> None:
        job = FakeJob(CommandResult(0, f"key={FAKE_SK}\n", False, False))
        call = self.call("run_command", {"command": f"echo {FAKE_SK}"}, job)
        self.assertNotIn(FAKE_SK, call.result.content)
        self.assertNotIn(FAKE_SK, call.audit.target)
        self.assertNotIn("key=", repr(call.audit))

    def test_the_audited_command_is_redacted_then_cut(self) -> None:
        command = "x" * (AUDIT_COMMAND_MAX_CHARS - 10) + " " + FAKE_SK
        call = self.call("run_command", {"command": command})
        self.assertLessEqual(len(call.audit.target), AUDIT_COMMAND_MAX_CHARS)
        self.assertNotIn("sk-FAKE", call.audit.target)

    def test_argument_checks(self) -> None:
        cases = {
            "required": {},
            "must not be empty": {"command": ""},
            "longer than": {"command": "x" * (COMMAND_MAX_CHARS + 1)},
            "NUL": {"command": "a\x00b"},
            "from 1 to 300": {"command": "ls", "timeout_s": 0},
            "from 1 to 300 ": {"command": "ls", "timeout_s": 301},
            "integer": {"command": "ls", "timeout_s": True},
            "unexpected argument": {"command": "ls", "cwd": "/"},
        }
        for expected, args in cases.items():
            with self.subTest(expected):
                job = FakeJob()
                call = self.call("run_command", args, job)
                self.assertTrue(call.result.is_error)
                self.assertIn(expected.strip(), call.result.content)
                self.assertEqual(job.calls, [])
        self.assertFalse(self.call("run_command", {"command": "x" * COMMAND_MAX_CHARS, "timeout_s": 300}).result.is_error)

    def test_a_stopped_command_cancels_the_tool(self) -> None:
        with self.assertRaises(ToolCancelled):
            self.call("run_command", {"command": "sleep 30"}, FakeJob(CommandStopped()))

    def test_a_set_cancel_flag_stops_before_anything_runs(self) -> None:
        self.cancel.set()
        job = FakeJob()
        with self.assertRaises(ToolCancelled):
            self.call("write_file", {"path": "x.txt", "content": "x"}, job)
        self.assertFalse((self.root / "x.txt").exists())

    def test_a_launcher_that_cannot_start_is_an_error_result(self) -> None:
        call = self.call("run_command", {"command": "ls"}, FakeJob(PermissionError(13, "Permission denied")))
        self.assertTrue(call.result.is_error)
        self.assertEqual(call.result.content, "Error: the change could not be made (Permission denied)")


class ExecuteTest(Fixture):
    def test_unknown_tools_and_bad_arguments(self) -> None:
        self.assertIn("no write tool named", self.call("delete_everything", {}).result.content)
        self.assertIn("must be an object", self.call("write_file", ["x"]).result.content)
        self.assertIn("unexpected argument 'mode'", self.call("write_file", {"path": "a", "content": "b", "mode": 1}).result.content)
        self.assertIn("must be a string", self.call("write_file", {"path": "a", "content": 3}).result.content)
        self.assertIn("not valid Unicode", self.call("write_file", {"path": "a", "content": "\ud800"}).result.content)

    def test_declarations(self) -> None:
        self.assertEqual(WRITE_TOOL_NAMES, ("write_file", "edit_file", "run_command"))
        for tool in WRITE_TOOL_DECLARATIONS:
            self.assertFalse(tool["input_schema"]["additionalProperties"])
        run = WRITE_TOOL_DECLARATIONS[2]["input_schema"]["properties"]["timeout_s"]
        self.assertEqual((run["minimum"], run["maximum"]), (1, 300))

    def test_describe_call_never_shows_content(self) -> None:
        self.assertEqual(describe_call("write_file", {"path": "a.txt", "content": "SECRET CONTENT"}), "write a.txt")
        self.assertEqual(describe_call("edit_file", {"path": "a.txt", "old_text": "x", "new_text": "y"}), "edit a.txt")
        self.assertEqual(describe_call("run_command", {"command": f"echo {FAKE_SK}\nrm -rf x"}), "run: echo [redacted] rm -rf x")
        self.assertLessEqual(len(describe_call("run_command", {"command": "y" * 1000})), 120)


class WriteAuditLineTest(Fixture):
    def test_one_line_without_content(self) -> None:
        audit = AuditLog(self.top / "audit", clock=lambda: datetime(2026, 12, 19, tzinfo=timezone.utc))
        call = self.call("write_file", {"path": "a.txt", "content": f"password={FAKE_SK}"})
        audit.write_call("job-4", call.audit)
        command = self.call("run_command", {"command": f"curl -H 'Authorization: Bearer {FAKE_SK}'"})
        audit.write_call("job-4", command.audit)
        audit.undo("snapshot", undo_id="r-job-4", roots=[str(self.root)], entries=3, size=10)
        lines = [json.loads(line) for line in (self.top / "audit" / "2026-12-19.jsonl").read_text().splitlines()]
        self.assertEqual(lines[0]["event"], "write")
        self.assertEqual(
            {key: lines[0][key] for key in ("tool", "target", "verdict", "bytes", "exit_code", "timed_out", "error")},
            {"tool": "write_file", "target": redact(str(self.root / "a.txt")), "verdict": "allowed", "bytes": len(f"password={FAKE_SK}"),
             "exit_code": None, "timed_out": None, "error": None},
        )
        text = (self.top / "audit" / "2026-12-19.jsonl").read_text()
        self.assertNotIn("password", text)
        self.assertNotIn(FAKE_SK, text)
        self.assertEqual(lines[1]["exit_code"], 0)
        self.assertEqual(lines[2], {**lines[2], "event": "undo_snapshot", "undo_id": "r-job-4", "entries": 3, "bytes": 10})


if __name__ == "__main__":
    unittest.main()
