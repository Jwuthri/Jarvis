"""The four read tools: results, policy on every entry, caps, time budgets with injected clocks, cancellation
between files, and execute's error results and redaction."""

import os
import tempfile
import threading
import unittest
from pathlib import Path

from jarvis.worker import fs_tools
from jarvis.worker.fs_tools import (
    LINE_CUT_MARK,
    READ_MAX_BYTES,
    TOOL_DECLARATIONS,
    TOOL_NAMES,
    ToolCancelled,
    describe_call,
    execute,
    find_files,
    list_dir,
    read_file,
    search_text,
)
from jarvis.worker.policy import ReadPolicy

FAKE_SK = "sk-FAKEFAKEFAKEFAKEFAKEFAKE0000"


class StepClock:
    """A clock for the tools' time budgets: each call returns the previous value plus ``step``."""

    def __init__(self, step: float) -> None:
        self.step = step
        self.now = 0.0
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        value = self.now
        self.now += self.step
        return value


class ToolFixture(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = Path(os.path.realpath(tmp.name))
        self.home = top / "home"
        self.root = self.home / "project"
        self.outside = top / "outside"
        (self.root / "brain" / "jarvis").mkdir(parents=True)
        (self.root / "web").mkdir()
        (self.root / ".ssh").mkdir()
        (self.root / "secrets").mkdir()
        self.outside.mkdir()
        self.write("brain/jarvis/frames.py", "def pace():\n    # Frame pacing is decided here.\n    return 1.0\n")
        self.write("brain/jarvis/session.py", "import frames\nFRAME_PACING = frames.pace()\n")
        self.write("web/app.js", "// frame pacing on the client\n")
        self.write("README.md", "Jarvis\n")
        self.write(".env", "frame pacing secret\n")
        self.write(".ssh/frames.py", "frame pacing in a denied folder\n")
        self.write("secrets/frames.py", "frame pacing in a secret folder\n")
        (self.outside / "frames.py").write_text("frame pacing outside\n")
        (self.root / "outlink.py").symlink_to(self.outside / "frames.py")
        (self.root / "outdir").symlink_to(self.outside)
        self.policy = ReadPolicy([self.root], self.home)
        self.cancel = threading.Event()

    def write(self, relative: str, text: str) -> Path:
        path = self.root / relative
        path.write_text(text)
        return path


class ListDirTest(ToolFixture):
    def test_entries_with_kind_and_size_and_hidden_count(self) -> None:
        os.mkfifo(self.root / "pipe")
        text = list_dir(self.policy, ".", cancel=self.cancel)
        lines = text.splitlines()
        self.assertEqual(lines[0], ".: 3 entries")
        self.assertIn("file  README.md (7 bytes)", lines)
        self.assertIn("dir   brain/", lines)
        self.assertIn("dir   web/", lines)
        self.assertNotIn(".env", text)
        self.assertNotIn("secrets", text)
        self.assertNotIn("outlink", text)
        self.assertNotIn("pipe", text)
        self.assertEqual(lines[-1], "[6 entries hidden by policy]")  # .env .ssh secrets outlink.py outdir pipe

    def test_a_broken_symlink_is_other(self) -> None:
        (self.root / "web" / "dangling").symlink_to(self.root / "web" / "gone")
        self.assertIn("other dangling", list_dir(self.policy, "web", cancel=self.cancel))

    def test_at_most_200_entries(self) -> None:
        many = self.root / "many"
        many.mkdir()
        for index in range(205):
            (many / f"f{index:03}.txt").write_text("")
        lines = list_dir(self.policy, "many", cancel=self.cancel).splitlines()
        self.assertEqual(lines[0], "many: 200 entries")
        self.assertEqual(lines[1], "file  f000.txt (0 bytes)")
        self.assertEqual(lines[-1], "[5 more entries not shown: the list stops at 200]")

    def test_files_and_missing_paths(self) -> None:
        with self.assertRaisesRegex(fs_tools._Failed, "use read_file"):
            list_dir(self.policy, "README.md", cancel=self.cancel)
        with self.assertRaisesRegex(fs_tools._Failed, "no such folder"):
            list_dir(self.policy, "nope", cancel=self.cancel)

    def test_cancel_between_entries(self) -> None:
        self.cancel.set()
        with self.assertRaises(ToolCancelled):
            list_dir(self.policy, ".", cancel=self.cancel)


class ReadFileTest(ToolFixture):
    def test_numbered_lines_with_the_total(self) -> None:
        text = read_file(self.policy, "brain/jarvis/frames.py", cancel=self.cancel)
        self.assertEqual(
            text,
            "brain/jarvis/frames.py lines 1-3 of 3:\n"
            "     1\tdef pace():\n"
            "     2\t    # Frame pacing is decided here.\n"
            "     3\t    return 1.0",
        )

    def test_at_most_400_lines_then_a_continuation(self) -> None:
        self.write("long.txt", "".join(f"line {n}\n" for n in range(1, 1001)))
        lines = read_file(self.policy, "long.txt", max_lines=1000, cancel=self.cancel).splitlines()
        self.assertEqual(lines[0], "long.txt lines 1-400 of 1000:")
        self.assertEqual(len(lines), 402)
        self.assertEqual(lines[-1], "[more lines follow; continue with start_line=401]")
        part = read_file(self.policy, "long.txt", start_line=990, max_lines=5, cancel=self.cancel).splitlines()
        self.assertEqual(part[0], "long.txt lines 990-994 of 1000:")
        self.assertEqual(part[1], "   990\tline 990")

    def test_at_most_40_kb(self) -> None:
        self.write("wide.txt", ("y" * 199 + "\n") * 400)
        text = read_file(self.policy, "wide.txt", cancel=self.cancel)
        body = text.splitlines()[1:-1]
        self.assertLessEqual(sum(len(line) + 1 for line in body), READ_MAX_BYTES)
        self.assertIn("[the output stops at 40 KB; continue with start_line=", text)

    def test_long_lines_are_cut_with_a_mark(self) -> None:
        self.write("minified.js", "z" * 2000 + "\n")
        line = read_file(self.policy, "minified.js", cancel=self.cancel).splitlines()[1]
        self.assertEqual(line, "     1\t" + "z" * 500 + LINE_CUT_MARK)

    def test_binary_files_are_refused(self) -> None:
        (self.root / "image.bin").write_bytes(b"PNG\x00\x01\x02" + b"x" * 100)
        with self.assertRaisesRegex(fs_tools._Failed, "binary"):
            read_file(self.policy, "image.bin", cancel=self.cancel)

    def test_files_over_20_mb_are_refused(self) -> None:
        huge = self.root / "huge.log"
        with open(huge, "wb") as handle:
            handle.truncate(20_000_001)
        with self.assertRaisesRegex(fs_tools._Failed, "larger than 20 MB"):
            read_file(self.policy, "huge.log", cancel=self.cancel)

    def test_large_files_say_more_lines_follow_without_a_total(self) -> None:
        self.write("big.log", "a fairly ordinary log line of some length\n" * 60_000)  # about 2.5 MB
        lines = read_file(self.policy, "big.log", max_lines=2, cancel=self.cancel).splitlines()
        self.assertEqual(lines[0], "big.log lines 1-2:")
        self.assertEqual(lines[-1], "[more lines follow; continue with start_line=3]")

    def test_empty_files_and_start_past_the_end(self) -> None:
        self.write("empty.txt", "")
        self.assertEqual(read_file(self.policy, "empty.txt", cancel=self.cancel), "empty.txt is empty (0 lines)")
        with self.assertRaisesRegex(fs_tools._Failed, "past the end of the file, which has 3 lines"):
            read_file(self.policy, "brain/jarvis/frames.py", start_line=10, cancel=self.cancel)

    def test_folders_fifos_and_missing_files(self) -> None:
        os.mkfifo(self.root / "pipe")
        with self.assertRaisesRegex(fs_tools._Failed, "use list_dir"):
            read_file(self.policy, "brain", cancel=self.cancel)
        with self.assertRaisesRegex(fs_tools._Denied, "only regular files"):
            read_file(self.policy, "pipe", cancel=self.cancel)
        with self.assertRaisesRegex(fs_tools._Failed, "no such file"):
            read_file(self.policy, "missing.txt", cancel=self.cancel)

    def test_a_private_key_body_is_redacted_when_its_first_line_is_not_shown(self) -> None:
        # From start_line=2 the body lines reached the base64 heuristic alone, and some leaked.
        body = ["FakeKeyBody0ForTests/NotARealSecret0Only/Synthetic0Line0Of64/End", "short/line/a1B2", "zz"]
        self.write("deploy_key", "-----BEGIN RSA PRIVATE KEY-----\n" + "\n".join(body) + "\n-----END RSA PRIVATE KEY-----\nafter\n")
        for start in (1, 2, 3):
            with self.subTest(start=start):
                text = read_file(self.policy, "deploy_key", start_line=start, cancel=self.cancel)
                for line in body:
                    self.assertNotIn(line, text)
                self.assertIn("     6\tafter", text)

    def test_a_yaml_block_under_a_secret_key_is_redacted(self) -> None:
        self.write("deploy.yml", "db:\n  password: |\n    Hunter2MultiLine\n    second\n  host: db.local\n")
        text = read_file(self.policy, "deploy.yml", start_line=3, cancel=self.cancel)
        self.assertNotIn("Hunter2", text)
        self.assertNotIn("second", text)
        self.assertIn("host: db.local", text)

    def test_a_long_line_is_redacted_before_it_is_cut(self) -> None:
        # A cut at 500 characters must not leave a piece of a token too short to be recognised.
        token = "ghp_" + "aB3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zA0bC"
        self.write("wide.js", "w" * 484 + " " + token + "\n")
        text = read_file(self.policy, "wide.js", cancel=self.cancel)
        self.assertNotIn("aB3dEf6hIj", text)

    def test_invalid_utf8_is_replaced(self) -> None:
        (self.root / "latin.txt").write_bytes(b"caf\xe9\n")
        self.assertIn("caf�", read_file(self.policy, "latin.txt", cancel=self.cancel))


class FindFilesTest(ToolFixture):
    def test_matches_ignore_case_and_skip_denied_and_linked_folders(self) -> None:
        self.write("web/Frames.PY", "")
        text = find_files(self.policy, "frames.py", ".", cancel=self.cancel)
        lines = text.splitlines()
        self.assertEqual(lines[0], "2 files matching 'frames.py' under .:")
        self.assertEqual(lines[1:3], ["brain/jarvis/frames.py", "web/Frames.PY"])
        self.assertNotIn("outside", text)
        self.assertNotIn(".ssh", text)
        self.assertNotIn("secrets/", text)
        # .ssh, secrets, outdir (which leads outside), .env and outlink.py: every denied entry met, whatever the pattern.
        self.assertEqual(lines[-1], "[5 entries hidden by policy]")

    def test_the_hidden_count_does_not_depend_on_the_pattern(self) -> None:
        # Counting only denied files whose name matched told the model their names, letter by letter.
        self.write("aws_prod_secret_alpha.txt", "x\n")
        counts = {find_files(self.policy, pattern, ".", cancel=self.cancel).splitlines()[-1] for pattern in ("aws_p*", "aws_q*", "zzz", "*")}
        self.assertEqual(counts, {"[6 entries hidden by policy]"})
        searches = {
            search_text(self.policy, "x", ".", glob=glob, cancel=self.cancel).splitlines()[-1]
            for glob in ("aws_p*", "aws_q*", "zzz")
        }
        self.assertEqual(searches, {"[6 entries hidden by policy]"})

    def test_a_matching_symlink_out_of_the_root_is_hidden(self) -> None:
        text = find_files(self.policy, "outlink.py", ".", cancel=self.cancel)
        self.assertTrue(text.startswith("0 files matching"))
        self.assertIn("hidden by policy", text)

    def test_the_result_cap(self) -> None:
        for index in range(5):
            self.write(f"web/m{index}.js", "")
        text = find_files(self.policy, "*.js", ".", cancel=self.cancel, max_results=3)
        self.assertEqual(len([line for line in text.splitlines() if line.endswith(".js")]), 3)
        self.assertIn("[the result stops at 3 files]", text)

    def test_the_visited_cap(self) -> None:
        text = find_files(self.policy, "*", ".", cancel=self.cancel, max_visited=3)
        self.assertIn("[the search stopped after visiting 3 entries; narrow the path]", text)

    def test_the_time_budget_uses_the_injected_clock(self) -> None:
        clock = StepClock(2.0)
        text = find_files(self.policy, "*", ".", cancel=self.cancel, clock=clock, budget_s=5.0)
        self.assertIn("[the search stopped after 5 seconds; narrow the path]", text)
        self.assertLessEqual(clock.calls, 4)

    def test_cancel_between_files(self) -> None:
        cancel = self.cancel

        class CancellingClock(StepClock):
            def __call__(self) -> float:
                if self.calls == 2:
                    cancel.set()
                return super().__call__()

        with self.assertRaises(ToolCancelled):
            find_files(self.policy, "*", ".", cancel=cancel, clock=CancellingClock(0.0))

    def test_a_file_is_not_a_folder(self) -> None:
        with self.assertRaisesRegex(fs_tools._Failed, "not a folder"):
            find_files(self.policy, "*", "README.md", cancel=self.cancel)


class SearchTextTest(ToolFixture):
    def test_literal_matches_with_line_numbers(self) -> None:
        text = search_text(self.policy, "pacing", ".", cancel=self.cancel)
        lines = text.splitlines()
        self.assertEqual(lines[0], "2 matching lines for 'pacing' in .:")
        self.assertEqual(lines[1], "brain/jarvis/frames.py:2:     # Frame pacing is decided here.")
        self.assertEqual(lines[2], "web/app.js:1: // frame pacing on the client")
        for hidden in ("secret", "denied folder", "outside"):
            self.assertNotIn(hidden, text)
        self.assertIn("hidden by policy", lines[-1])

    def test_the_text_is_never_a_regular_expression(self) -> None:
        self.assertTrue(search_text(self.policy, "pac.ng", ".", cancel=self.cancel).startswith("0 matching lines"))
        self.write("web/regex.txt", "a (.*)+ b\n")
        self.assertIn("web/regex.txt:1:", search_text(self.policy, "(.*)+", ".", cancel=self.cancel))

    def test_ignore_case_and_glob(self) -> None:
        text = search_text(self.policy, "FRAME PACING", ".", ignore_case=True, glob="*.PY", cancel=self.cancel)
        self.assertIn("brain/jarvis/frames.py:2:", text)
        self.assertNotIn("web/app.js", text)
        self.assertTrue(search_text(self.policy, "FRAME PACING", ".", cancel=self.cancel).startswith("0 matching"))
        self.assertTrue(search_text(self.policy, "FRAME_PACING", "web", cancel=self.cancel).startswith("0 matching"))

    def test_one_file_as_the_path(self) -> None:
        text = search_text(self.policy, "return", "brain/jarvis/frames.py", cancel=self.cancel)
        self.assertEqual(text, "1 matching line for 'return' in brain/jarvis/frames.py:\nbrain/jarvis/frames.py:3:     return 1.0")

    def test_binary_and_large_files_are_skipped(self) -> None:
        (self.root / "web" / "blob.bin").write_bytes(b"\x00pacing")
        self.write("web/big.txt", "pacing\n" + "x" * 2_000_001)
        text = search_text(self.policy, "pacing", "web", cancel=self.cancel)
        self.assertNotIn("blob.bin", text.splitlines()[1])
        self.assertIn("[1 file over 2 MB skipped]", text)
        self.assertIn("[1 binary file skipped]", text)
        with self.assertRaisesRegex(fs_tools._Failed, "binary"):
            search_text(self.policy, "pacing", "web/blob.bin", cancel=self.cancel)

    def test_the_match_cap_and_line_cut(self) -> None:
        self.write("web/many.txt", "".join(f"hit {n} " + "w" * 400 + "\n" for n in range(10)))
        text = search_text(self.policy, "hit", "web/many.txt", cancel=self.cancel, max_matches=3)
        lines = text.splitlines()
        self.assertEqual(len(lines), 5)
        self.assertTrue(lines[1].endswith(LINE_CUT_MARK))
        self.assertEqual(len(lines[1]), len("web/many.txt:1: ") + 300 + len(LINE_CUT_MARK))
        self.assertEqual(lines[-1], "[the result stops at 3 matches]")

    def test_the_time_budget_between_files(self) -> None:
        text = search_text(self.policy, "pacing", ".", cancel=self.cancel, clock=StepClock(3.0), budget_s=8.0)
        self.assertIn("[the search stopped after 8 seconds; narrow the path]", text)

    def test_the_time_budget_inside_a_long_file(self) -> None:
        self.write("web/long.txt", "nothing here\n" * 5000)
        clock = StepClock(100.0)  # the start reads 0, every later reading is past the budget
        text = search_text(self.policy, "pacing", "web/long.txt", cancel=self.cancel, clock=clock, budget_s=8.0)
        self.assertIn("stopped after 8 seconds", text)
        self.assertEqual(clock.calls, 2)  # the start, then the check at line 2000

    def test_cancel_before_the_next_file(self) -> None:
        self.cancel.set()
        with self.assertRaises(ToolCancelled):
            search_text(self.policy, "pacing", ".", cancel=self.cancel)

    def test_a_match_inside_a_redacted_secret_is_not_a_match(self) -> None:
        # Whether a guessed prefix of a secret matched leaked the secret one character at a time.
        token = "ghp_aB3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zA0bC"
        self.write("web/config.py", f'GH = "{token}"\nname = "ghp_ is a prefix"\n')
        right, wrong = token[:8], token[:7] + "Z"
        for needle in (right, wrong, token[4:12], token, "B3dEf"):
            with self.subTest(needle):
                text = search_text(self.policy, needle, "web", cancel=self.cancel)
                self.assertTrue(text.startswith("0 matching lines"), text)
        self.assertTrue(search_text(self.policy, right.lower(), "web", ignore_case=True, cancel=self.cancel).startswith("0 matching"))
        # Text outside the secret still matches, and the line is shown redacted.
        text = search_text(self.policy, 'GH = "', "web", cancel=self.cancel)
        self.assertIn('web/config.py:1: GH = "[redacted]"', text)
        self.assertIn("web/config.py:2:", search_text(self.policy, "ghp_", "web", cancel=self.cancel))
        # Nor can a piece of the redaction mark probe what it hides.
        self.assertTrue(search_text(self.policy, "dact", "web/config.py", cancel=self.cancel).startswith("0 matching"))

    def test_private_key_lines_never_match(self) -> None:
        body = "FakeKeyBody0ForTests/NotARealSecret0Only/Synthetic0Line0Of64/End"
        self.write("web/deploy_key", f"-----BEGIN RSA PRIVATE KEY-----\n{body}\n-----END RSA PRIVATE KEY-----\n")
        self.assertTrue(search_text(self.policy, "RealSecret", "web", cancel=self.cancel).startswith("0 matching"))

    def test_a_long_line_is_redacted_before_it_is_cut(self) -> None:
        token = "ghp_" + "aB3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zA0bC"
        self.write("web/wide.js", "hit " + "w" * 280 + " " + token + "\n")
        text = search_text(self.policy, "hit", "web", cancel=self.cancel)
        self.assertNotIn("aB3dEf6hIj", text)


class ExecuteTest(ToolFixture):
    def test_results_are_redacted(self) -> None:
        self.write("web/config.py", f"OPENAI_API_KEY = '{FAKE_SK}'\nclient = make({FAKE_SK!r})\n")
        for name, args in (
            ("read_file", {"path": "web/config.py"}),
            ("search_text", {"text": "make", "path": "web"}),
        ):
            with self.subTest(name):
                result = execute(self.policy, name, args, cancel=self.cancel)
                self.assertFalse(result.is_error)
                self.assertEqual(result.verdict, "allowed")
                self.assertNotIn(FAKE_SK, result.content)
                self.assertIn("[redacted]", result.content)

    def test_policy_refusals_are_error_results(self) -> None:
        result = execute(self.policy, "read_file", {"path": ".env"}, cancel=self.cancel)
        self.assertEqual((result.is_error, result.verdict), (True, "denied"))
        self.assertEqual(result.content, "Refused by the read policy: credential folders and files are off limits")
        outside = execute(self.policy, "list_dir", {"path": str(self.outside)}, cancel=self.cancel)
        self.assertEqual(outside.verdict, "denied")

    def test_bad_arguments_are_error_results(self) -> None:
        cases = [
            ("read_file", {}, "'path' is required"),
            ("read_file", {"path": ""}, "non-empty string"),
            ("read_file", {"path": 3}, "non-empty string"),
            ("read_file", {"path": "a", "start_line": "1"}, "integer"),
            ("read_file", {"path": "a", "start_line": True}, "integer"),
            ("read_file", {"path": "a", "max_lines": 0}, "at least 1"),
            ("read_file", {"path": "a", "mode": "w"}, "unexpected argument 'mode'"),
            ("search_text", {"text": "a\nb", "path": "."}, "one line"),
            ("search_text", {"text": "a", "path": ".", "ignore_case": "yes"}, "true or false"),
            ("find_files", {"name_pattern": "x" * 201, "path": "."}, "longer than 200"),
            ("rm", {"path": "a"}, "there is no tool named 'rm'"),
            ("list_dir", ["."], "must be an object"),
        ]
        for name, args, reason in cases:
            with self.subTest(name=name, args=args):
                result = execute(self.policy, name, args, cancel=self.cancel)
                self.assertEqual((result.is_error, result.verdict), (True, "error"))
                self.assertIn(reason, result.content)

    def test_a_path_that_is_not_encodable_is_an_error_result(self) -> None:
        # A lone surrogate raised out of the policy into the agent loop.
        for name, args in (("read_file", {"path": "\ud800"}), ("list_dir", {"path": "a/\udfff"}), ("search_text", {"text": "a", "path": "\ud800"})):
            with self.subTest(name):
                result = execute(self.policy, name, args, cancel=self.cancel)
                self.assertEqual((result.is_error, result.verdict), (True, "denied"))
                self.assertIn("not valid", result.content)
        self.assertIn("NUL", execute(self.policy, "search_text", {"text": "a\x00", "path": "."}, cancel=self.cancel).content)

    def test_a_file_name_that_is_not_utf8_gives_an_encodable_result(self) -> None:
        try:
            (self.root / os.fsdecode(b"web/caf\xe9.txt")).write_text("x\n")
        except (OSError, UnicodeError):
            self.skipTest("this file system refuses names that are not UTF-8")
        result = execute(self.policy, "list_dir", {"path": "web"}, cancel=self.cancel)
        result.content.encode("utf-8")  # no lone surrogate left
        self.assertIn("caf\\udce9.txt", result.content)

    def test_max_lines_above_the_cap_is_clamped(self) -> None:
        result = execute(self.policy, "read_file", {"path": "README.md", "max_lines": 5000}, cancel=self.cancel)
        self.assertFalse(result.is_error)

    def test_cancel_propagates(self) -> None:
        self.cancel.set()
        with self.assertRaises(ToolCancelled):
            execute(self.policy, "find_files", {"name_pattern": "*", "path": "."}, cancel=self.cancel)


class DeclarationsAndNotesTest(unittest.TestCase):
    def test_four_tools_with_closed_schemas(self) -> None:
        self.assertEqual(TOOL_NAMES, ("list_dir", "read_file", "find_files", "search_text"))
        for tool in TOOL_DECLARATIONS:
            with self.subTest(tool["name"]):
                self.assertEqual(set(tool), {"name", "description", "input_schema"})
                schema = tool["input_schema"]
                self.assertEqual(schema["type"], "object")
                self.assertFalse(schema["additionalProperties"])
                self.assertIn("path", schema["required"])
                self.assertTrue(set(schema["required"]) <= set(schema["properties"]))
        search = next(tool for tool in TOOL_DECLARATIONS if tool["name"] == "search_text")
        self.assertIn("not a regular expression", search["description"])

    def test_notes_come_from_the_tool_name_and_arguments(self) -> None:
        self.assertEqual(describe_call("read_file", {"path": "brain/jarvis/session.py"}), "read brain/jarvis/session.py lines 1-400")
        self.assertEqual(describe_call("read_file", {"path": "a.py", "start_line": 401, "max_lines": 50}), "read a.py lines 401-450")
        self.assertEqual(describe_call("list_dir", {"path": "brain"}), "list brain")
        self.assertEqual(describe_call("find_files", {"name_pattern": "*.py", "path": "."}), "find *.py in .")
        self.assertEqual(describe_call("search_text", {"text": "pacing", "path": "brain"}), 'search "pacing" in brain')
        self.assertEqual(describe_call("rm", {"path": "x"}), "call rm")
        self.assertEqual(describe_call("read_file", "nonsense"), "read ? lines 1-400")

    def test_notes_hold_no_control_characters(self) -> None:
        # A model-written path reached the brain log with terminal escapes and line breaks.
        path = "src/a.py\r[task job-1 done, 1 s]\x1b]52;c;ZWNobyBwd25lZA==\x07\u2028x\x85y\ud800"
        for note in (describe_call("read_file", {"path": path}), describe_call(path, {})):
            with self.subTest(note=note):
                self.assertTrue(note.isprintable(), repr(note))
                self.assertNotIn("\x1b", note)

    def test_notes_are_redacted_and_short(self) -> None:
        note = describe_call("search_text", {"text": FAKE_SK, "path": "x" * 500})
        self.assertNotIn(FAKE_SK, note)
        self.assertLessEqual(len(note), 120)
        self.assertLessEqual(len(describe_call("read_file", {"path": "/" + "deep/" * 100 + "file.py"})), 120)


if __name__ == "__main__":
    unittest.main()


class FoundNotesTest(ToolFixture):
    """The job note says what a call found, as counts, never file content."""

    def found(self, name: str, args: dict) -> str:
        return fs_tools.describe_found(name, execute(self.policy, name, args, cancel=self.cancel))

    def test_counts_per_tool(self) -> None:
        self.assertEqual(self.found("read_file", {"path": "brain/jarvis/frames.py"}), "3 lines")
        self.assertEqual(self.found("find_files", {"name_pattern": "*.ics", "path": "."}), "0 files")
        self.assertEqual(self.found("find_files", {"name_pattern": "frames.py", "path": "brain"}), "1 file")
        self.assertEqual(self.found("search_text", {"text": "pace", "path": "brain"}), "2 matches")
        self.assertEqual(self.found("list_dir", {"path": "brain/jarvis"}), "2 entries")
        self.assertEqual(self.found("read_file", {"path": ".ssh/frames.py"}), "refused")
        self.assertEqual(self.found("read_file", {"path": "missing.py"}), "failed")

    def test_no_content_and_the_count_survives_the_cap(self) -> None:
        note = fs_tools.with_found(fs_tools.describe_call("search_text", {"text": "x" * 40, "path": "p" * 80}), "12 matches")
        self.assertLessEqual(len(note), fs_tools.NOTE_MAX_CHARS)
        self.assertTrue(note.endswith(" → 12 matches"))
        self.assertNotIn("pace", self.found("search_text", {"text": "pace", "path": "brain"}))
