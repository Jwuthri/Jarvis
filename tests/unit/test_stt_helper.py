"""The Apple speech helper engine, against the reference stand-in helper (tests/fixtures/fake_speech_helper.py)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from jarvis.live.local_voice import stt_helper
from jarvis.live.local_voice.base import SpeechError
from jarvis.live.local_voice.stt_helper import NO_HELPER, HelperSpeech, helper_problem

from tests.unit.test_local_proc import install_fixture

LOGGER = "jarvis.live.local_voice.stt_helper"
PCM = bytes(1500)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class HelperProblemTest(unittest.TestCase):
    def setUp(self) -> None:
        self.path = install_fixture(self, "fake_speech_helper.py")

    def test_a_good_helper(self) -> None:
        self.assertIsNone(helper_problem(str(self.path)))

    def test_none_set(self) -> None:
        self.assertEqual(helper_problem(""), NO_HELPER)

    def test_not_an_executable_file(self) -> None:
        for path in ("fake_speech_helper.py", str(self.path.parent / "missing"), str(self.path.parent)):
            self.assertEqual(helper_problem(path), f"the speech helper {path} is not an executable file")
        self.path.chmod(0o644)
        self.assertEqual(helper_problem(str(self.path)), f"the speech helper {self.path} is not an executable file")

    def test_symbolic_link(self) -> None:
        link = self.path.parent / "link"
        link.symlink_to(self.path)
        self.assertEqual(helper_problem(str(link)), f"the speech helper {link} is a symbolic link: give the real path")

    def test_group_writable_file(self) -> None:
        self.path.chmod(0o775)
        self.assertEqual(
            helper_problem(str(self.path)), f"the speech helper {self.path} can be changed by other users: fix its permissions"
        )

    def test_group_writable_folder(self) -> None:
        self.path.parent.chmod(0o770)
        self.addCleanup(self.path.parent.chmod, 0o700)
        self.assertEqual(
            helper_problem(str(self.path)), f"the speech helper {self.path} can be changed by other users: fix its permissions"
        )

    def nested(self, mode: int) -> Path:
        """The helper moved two folders down, into ``outer/bin``, with ``outer`` at ``mode``."""
        outer = self.path.parent / "outer"
        (outer / "bin").mkdir(parents=True, mode=0o755)
        target = outer / "bin" / self.path.name
        self.path.rename(target)
        outer.chmod(mode)
        self.addCleanup(outer.chmod, 0o755)
        return target

    def test_a_folder_above_that_others_can_write(self) -> None:
        target = self.nested(0o777)
        self.assertEqual(
            helper_problem(str(target)),
            f"the speech helper {target} lies in {os.path.realpath(target.parent.parent)}, which other users can change: fix its permissions",
        )

    def test_a_sticky_folder_above_is_accepted(self) -> None:
        self.assertIsNone(helper_problem(str(self.nested(0o1777))))

    def test_a_folder_above_that_only_administrators_can_write(self) -> None:
        target = self.nested(0o775)
        with mock.patch.object(stt_helper, "_admin_gid", return_value=os.stat(target.parent.parent).st_gid):
            self.assertIsNone(helper_problem(str(target)))
        with mock.patch.object(stt_helper, "_admin_gid", return_value=None):
            self.assertIn("which other users can change", helper_problem(str(target)) or "")

    def test_a_folder_of_another_user_above(self) -> None:
        target = self.nested(0o755)
        outer = os.path.realpath(target.parent.parent)
        real_lstat = os.lstat

        def lstat(entry: str) -> os.stat_result:
            info = real_lstat(entry)
            if entry != outer:
                return info
            return os.stat_result((info.st_mode, info.st_ino, info.st_dev, info.st_nlink, os.getuid() + 4242, *info[5:10]))

        with mock.patch.object(stt_helper.os, "lstat", lstat):
            self.assertEqual(helper_problem(str(target)), f"the speech helper {target} lies in a folder of another user: {outer}")

    def test_a_linked_folder_is_checked_where_it_lies_and_where_it_points(self) -> None:
        open_folder = self.path.parent / "open"
        open_folder.mkdir(mode=0o755)
        open_folder.chmod(0o777)
        self.addCleanup(open_folder.chmod, 0o755)
        (open_folder / "link").symlink_to(self.path.parent)
        through = open_folder / "link" / self.path.name
        self.assertIn(f"lies in {os.path.realpath(open_folder)}, which other users can change", helper_problem(str(through)) or "")
        (self.path.parent / "safe_link").symlink_to(self.path.parent)
        self.assertIsNone(helper_problem(str(self.path.parent / "safe_link" / self.path.name)))

    def test_another_owner(self) -> None:
        with mock.patch.object(stt_helper.os, "getuid", return_value=os.getuid() + 4242):
            problem = helper_problem(str(self.path))
        self.assertEqual(problem, f"the speech helper {self.path} belongs to another user")


class HelperSpeechTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.path = install_fixture(self, "fake_speech_helper.py")
        self.engine = HelperSpeech(str(self.path), "en-US")

    async def asyncTearDown(self) -> None:
        await self.engine.close()

    def configure(self, **values: Any) -> None:
        (self.path.parent / "fake_helper.json").write_text(json.dumps(values), encoding="utf-8")

    def received(self) -> list[dict[str, Any]]:
        log = self.path.parent / "fake_helper.log"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def starts(self) -> list[dict[str, Any]]:
        return [message for message in self.received() if message["type"] == "start"]

    async def until_received(self, kind: str) -> None:
        deadline = time.monotonic() + 5
        while not any(message["type"] == kind for message in self.received()):
            self.assertLess(time.monotonic(), deadline, f"the helper never read a {kind} message")
            await asyncio.sleep(0.02)

    async def test_handshake_and_one_utterance(self) -> None:
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        with self.assertLogs(LOGGER, "INFO") as logs:
            await self.engine.load()
            text = await self.engine.transcribe(PCM, language="en-US", vocabulary=["Jarvis"])
        self.assertEqual(text, "hello there")
        self.assertEqual(
            logs.output,
            [
                f"INFO:{LOGGER}:speech helper: {self.path} sha256 {digest}",
                f"INFO:{LOGGER}:speech helper: fake helper: starting",
                f"INFO:{LOGGER}:speech helper: ready (speech-analyzer, en-US, on device by its own report)",
            ],
        )
        self.assertEqual(self.starts()[0]["argv"], ["--rate", "16000", "--language", "en-US"])
        self.assertEqual(
            [message for message in self.received() if message["type"] != "start"],
            [{"type": "audio", "id": "u-1", "bytes": 1500}, {"type": "end", "id": "u-1"}],
        )

    async def test_one_utterance_in_two_audio_messages(self) -> None:
        with mock.patch.object(stt_helper, "AUDIO_CHUNK_BYTES", 1000):
            await self.engine.transcribe(PCM, language="en-US", vocabulary=[])
            await self.engine.transcribe(bytes(), language="en-US", vocabulary=[])
        self.assertEqual(
            [message for message in self.received() if message["type"] != "start"],
            [
                {"type": "audio", "id": "u-1", "bytes": 1000},
                {"type": "audio", "id": "u-1", "bytes": 500},
                {"type": "end", "id": "u-1"},
                {"type": "end", "id": "u-2"},
            ],
        )
        self.assertEqual(len(self.starts()), 1)

    async def test_nothing_heard(self) -> None:
        self.configure(text="")
        self.assertEqual(await self.engine.transcribe(PCM, language="en-US", vocabulary=[]), "")

    async def test_error_codes(self) -> None:
        sentences = {
            "not_authorized": "Speech recognition is not allowed for Jarvis: allow it in "
            "System Settings > Privacy & Security > Speech Recognition",
            "no_on_device": "this Mac cannot recognise en-US on device",
            "locale_unsupported": "Apple speech does not support en-US",
            "assets_missing": "Apple's speech model for en-US is not installed: install it from the Mac app (Settings > Voice)",
            "failed": "recognition failed",
            "bad_input": "x" * 200,
        }
        for code, sentence in sentences.items():
            with self.subTest(code=code):
                self.configure(mode="error", code=code, message="recognition failed" if code != "bad_input" else "x" * 500)
                engine = HelperSpeech(str(self.path), "en-US")
                for _ in range(2):  # the helper keeps running after an error that is not fatal
                    with self.assertRaises(SpeechError) as caught:
                        await engine.transcribe(PCM, language="en-US", vocabulary=[])
                    self.assertEqual(caught.exception.reason, sentence)
                await engine.close()
        self.assertEqual(len(self.starts()), len(sentences))

    async def test_a_fatal_error_at_start(self) -> None:
        self.configure(mode="error", code="no_on_device", fatal=True)
        with self.assertRaises(SpeechError) as caught:
            await self.engine.load()
        self.assertEqual(caught.exception.reason, "this Mac cannot recognise en-US on device")
        self.assertFalse(_alive(self.starts()[0]["pid"]))

    async def test_no_ready_line(self) -> None:
        self.configure(mode="no_ready")
        with mock.patch.object(stt_helper, "READY_TIMEOUT_S", 0.5):
            with self.assertRaises(SpeechError) as caught:
                await self.engine.load()
        self.assertEqual(caught.exception.reason, "the speech helper did not say it was ready within 0.5 s")
        self.assertFalse(_alive(self.starts()[0]["pid"]))

    async def test_a_helper_that_is_not_on_device_is_refused(self) -> None:
        self.path.write_text(
            f"#!{sys.executable}\nimport sys\n"
            'print(\'{"type":"ready","engine":"sf-speech","locale":"en-US","on_device":false}\', flush=True)\n'
            "sys.stdin.read()\n",
            encoding="utf-8",
        )
        with self.assertRaises(SpeechError) as caught:
            await self.engine.load()
        self.assertEqual(
            caught.exception.reason, "the speech helper does not promise to recognise on this Mac, so Jarvis does not use it"
        )

    async def test_exit_then_start_again_at_the_next_utterance(self) -> None:
        self.configure(mode="exit_now")
        await self.engine.load()
        with self.assertLogs(LOGGER, "INFO") as logs:
            with self.assertRaises(SpeechError) as caught:
                await self.engine.transcribe(PCM, language="en-US", vocabulary=[])
        self.assertEqual(caught.exception.reason, "the speech helper stopped (exit 3)")
        self.assertIn(f"INFO:{LOGGER}:speech helper: stopped (exit 3), 0 stderr lines while running", logs.output)
        self.configure()
        self.assertEqual(await self.engine.transcribe(PCM, language="en-US", vocabulary=[]), "hello there")
        self.assertEqual(len(self.starts()), 2)

    async def test_a_killed_helper_starts_again(self) -> None:
        await self.engine.load()
        os.kill(self.starts()[0]["pid"], 9)
        await asyncio.sleep(0.2)
        self.assertEqual(await self.engine.transcribe(PCM, language="en-US", vocabulary=[]), "hello there")
        self.assertEqual(len(self.starts()), 2)

    async def test_cancel_sends_cancel(self) -> None:
        self.configure(mode="slow")
        task = asyncio.create_task(self.engine.transcribe(PCM, language="en-US", vocabulary=[]))
        await self.until_received("end")
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await self.until_received("cancel")
        self.assertEqual(self.received()[-1], {"type": "cancel", "id": "u-1"})

    async def test_no_answer_in_time(self) -> None:
        self.configure(mode="slow")
        with mock.patch.object(stt_helper, "FINAL_TIMEOUT_S", 0.5):
            with self.assertRaises(SpeechError) as caught:
                await self.engine.transcribe(PCM, language="en-US", vocabulary=[])
        self.assertEqual(caught.exception.reason, "the speech helper did not answer in 0.5 s")
        self.assertFalse(_alive(self.starts()[0]["pid"]))

    async def test_stderr_is_logged_before_ready_then_counted(self) -> None:
        with self.assertLogs(LOGGER, "INFO") as logs:
            await self.engine.transcribe(PCM, language="en-US", vocabulary=[])
            await self.engine.transcribe(PCM, language="en-US", vocabulary=[])
            await self.engine.close()
        self.assertIn(f"INFO:{LOGGER}:speech helper: fake helper: starting", logs.output)
        self.assertFalse(any("end of" in line for line in logs.output))
        self.assertEqual(logs.output[-1], f"INFO:{LOGGER}:speech helper: stopped (exit 0), 2 stderr lines while running")

    async def test_the_environment_holds_no_keys(self) -> None:
        self.configure(mode="print_env")
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "secret", "GITHUB_TOKEN": "secret"}):
            with self.assertLogs(LOGGER, "INFO") as logs:
                await self.engine.load()
        line = next(line for line in logs.output if "speech helper: env:" in line)
        names = line.split("env:")[1].split()
        self.assertTrue({"PATH", "HOME", "TMPDIR", "LANG"} <= set(names))
        self.assertFalse([name for name in names if name.endswith(("_KEY", "_TOKEN"))])

    async def test_closing_input_ends_the_helper(self) -> None:
        await self.engine.load()
        pid = self.starts()[0]["pid"]
        with self.assertLogs(LOGGER, "INFO") as logs:
            await self.engine.close()
        self.assertEqual(logs.output, [f"INFO:{LOGGER}:speech helper: stopped (exit 0), 0 stderr lines while running"])
        self.assertFalse(_alive(pid))

    async def test_a_bad_helper_path(self) -> None:
        with self.assertRaises(SpeechError) as caught:
            await HelperSpeech("", "en-US").load()
        self.assertEqual(caught.exception.reason, NO_HELPER)


if __name__ == "__main__":
    unittest.main()
