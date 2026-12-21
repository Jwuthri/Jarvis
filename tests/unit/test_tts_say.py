"""Text to speech with ``say``, against the stand-in program (tests/fixtures/fake_say.py)."""

from __future__ import annotations

import asyncio
import json
import os
import time
import unittest
from typing import Any
from unittest import mock

from jarvis.live.local_voice import tts_say
from jarvis.live.local_voice.base import SpeechError
from jarvis.live.local_voice.proc import say_folder
from jarvis.live.local_voice.tts_say import SaySpeech, list_say_voices

from tests.unit.test_local_proc import install_fixture

SAMPLES_200_MS = 24000 * 200 // 1000


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class SayTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.program = install_fixture(self, "fake_say.py")

    def configure(self, **values: Any) -> None:
        (self.program.parent / "fake_say.json").write_text(json.dumps(values), encoding="utf-8")

    def runs(self) -> list[dict[str, Any]]:
        log = self.program.parent / "fake_say.log"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def engine(self, voice: str = "default", rate: int = 0) -> SaySpeech:
        engine = SaySpeech(voice, rate, program=str(self.program))
        self.addAsyncCleanup(engine.close)
        return engine


class SaySpeechTest(SayTestCase):
    async def test_one_sentence(self) -> None:
        engine = self.engine()
        await engine.load()
        pcm = await engine.synthesize("Hello there.")
        self.assertEqual(len(pcm), 2 * SAMPLES_200_MS)
        argv = self.runs()[0]["argv"]
        folder = os.path.dirname(argv[1])
        self.assertEqual(
            argv,
            ["-o", f"{folder}/s1.wav", "--file-format=WAVE", "--data-format=LEI16@24000", "-f", f"{folder}/s1.txt"],
        )
        self.assertEqual(os.path.dirname(folder), say_folder())
        self.assertEqual(os.listdir(folder), [])

    async def test_voice_and_rate(self) -> None:
        engine = self.engine("Bad News", 200)
        await engine.synthesize("One.")
        await engine.synthesize("Two.")
        first, second = (run["argv"] for run in self.runs())
        self.assertEqual(first[:4], ["-v", "Bad News", "-r", "200"])
        self.assertTrue(first[5].endswith("/s1.wav") and second[5].endswith("/s2.wav"))
        self.assertEqual(first[6:9], ["--file-format=WAVE", "--data-format=LEI16@24000", "-f"])

    async def test_wrong_rate(self) -> None:
        self.configure(mode="wrong_rate")
        with self.assertRaises(SpeechError) as caught:
            await self.engine().synthesize("Hello.")
        self.assertEqual(caught.exception.reason, "say wrote 16000 Hz, 1 channel audio; Jarvis needs 24000 Hz mono")

    async def test_failure(self) -> None:
        self.configure(mode="fail")
        with self.assertRaises(SpeechError) as caught:
            await self.engine("x").synthesize("Hello.")
        self.assertEqual(caught.exception.reason, "say failed: Voice `x' not found")

    def test_the_error_line_of_say_holds_only_printable_characters(self) -> None:
        self.assertEqual(tts_say._first_line(b"\x1b[31mVoice \x1b[0m\tnot found\nmore"), "[31mVoice [0m not found")
        self.assertEqual(tts_say._first_line(b"\x1b\x07\n"), "no message")
        self.assertEqual(tts_say._first_line(b""), "no message")

    async def test_timeout_reaps_and_removes_files(self) -> None:
        self.configure(mode="hang")
        engine = self.engine()
        with mock.patch.object(tts_say, "SAY_TIMEOUT_S", 0.5):
            with self.assertRaises(SpeechError) as caught:
                await engine.synthesize("Hello.")
        self.assertEqual(caught.exception.reason, "say took longer than 0.5 s for one sentence")
        run = self.runs()[0]
        self.assertFalse(_alive(run["pid"]))
        self.assertEqual(os.listdir(os.path.dirname(run["argv"][1])), [])

    async def test_cancel_reaps_and_removes_files(self) -> None:
        self.configure(mode="hang")
        task = asyncio.create_task(self.engine().synthesize("Hello."))
        deadline = time.monotonic() + 5
        while not self.runs():
            self.assertLess(time.monotonic(), deadline)
            await asyncio.sleep(0.02)
        started = time.monotonic()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertLess(time.monotonic() - started, 2.0)
        run = self.runs()[0]
        self.assertFalse(_alive(run["pid"]))
        self.assertEqual(os.listdir(os.path.dirname(run["argv"][1])), [])

    async def test_the_environment_holds_no_keys(self) -> None:
        self.configure(mode="print_env")
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "secret", "GITHUB_TOKEN": "secret"}):
            with self.assertRaises(SpeechError) as caught:
                await self.engine().synthesize("Hello.")
        names = caught.exception.reason.split("env:")[1].split()
        self.assertTrue({"PATH", "HOME", "TMPDIR", "LANG"} <= set(names))
        self.assertFalse([name for name in names if name.endswith(("_KEY", "_TOKEN"))])

    async def test_load_without_the_program(self) -> None:
        with self.assertRaises(SpeechError) as caught:
            await SaySpeech("default", 0, program=str(self.program.parent / "missing")).load()
        self.assertEqual(caught.exception.reason, "the say program is not on this computer (it comes with macOS)")

    async def test_close_removes_the_folder(self) -> None:
        engine = self.engine()
        await engine.synthesize("Hello.")
        folder = os.path.dirname(self.runs()[0]["argv"][1])
        await engine.close()
        self.assertFalse(os.path.exists(folder))
        await engine.synthesize("Again.")
        self.assertEqual(len(self.runs()), 2)


class ListSayVoicesTest(SayTestCase):
    async def test_default_voices(self) -> None:
        voices = await list_say_voices(str(self.program))
        self.assertEqual(voices, ("Albert", "Bad News", "Eddy (English (UK))"))
        self.assertEqual(self.runs()[0]["argv"], ["-v", "?"])

    async def test_bad_names_duplicates_and_unreadable_lines(self) -> None:
        self.configure(
            voices=[
                "Albert              en_US    # Hello! My name is Albert.",
                "-x                  en_US    # Hello! My name is x.",
                "Albert              en_US    # Hello! My name is Albert.",
                "this line has no locale",
                "Zoe (Premium)       en_US    # Hello! My name is Zoe.",
            ]
        )
        with mock.patch.object(tts_say, "_unread_logged", False):
            with self.assertLogs("jarvis.live.local_voice.tts_say", "INFO") as logs:
                voices = await list_say_voices(str(self.program))
        self.assertEqual(voices, ("Albert", "Zoe (Premium)"))
        self.assertEqual(logs.output, ["INFO:jarvis.live.local_voice.tts_say:say -v ?: lines Jarvis cannot read: 1"])

    async def test_missing_failing_or_slow_program(self) -> None:
        self.assertEqual(await list_say_voices(str(self.program.parent / "missing")), ())
        self.configure(mode="fail")
        self.assertEqual(await list_say_voices(str(self.program)), ())
        self.configure(mode="hang")
        self.assertEqual(await list_say_voices(str(self.program), timeout_s=0.5), ())
        self.assertFalse(_alive(self.runs()[-1]["pid"]))


if __name__ == "__main__":
    unittest.main()
