"""Which speech engines of the local voice can run, and the process-wide engine cache."""

from __future__ import annotations

import dataclasses
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jarvis.live.local_voice import engines, tts_mlx, tts_say
from jarvis.live.local_voice.engines import (
    DEFAULT_STT_URL,
    SPEECH_ENGINES,
    SpeechSetup,
    engine_readiness,
    readiness,
    retain,
    speech_engines,
)
from jarvis.live.local_voice.stt_helper import NO_HELPER, HelperSpeech
from jarvis.live.local_voice.stt_mlx import MlxWhisperSpeech, ParakeetSpeech, Qwen3AsrSpeech
from jarvis.live.local_voice.stt_server import ServerSpeech
from jarvis.live.local_voice.tts_mlx import MlxAudioSpeech
from jarvis.live.local_voice.tts_say import SaySpeech

from tests.unit.test_local_proc import install_fixture

SETUP = SpeechSetup(
    engine="whisper-server", stt_url=DEFAULT_STT_URL, stt_model="", helper="", language="en-US", voice="default", rate=0
)
REVISION = "0123456789abcdef0123456789abcdef01234567"


class ReadinessTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(tts_say, "SAY_PROGRAM", sys.executable)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cache = Path(tempfile.mkdtemp(prefix="jarvis-hub-"))
        self.addCleanup(shutil.rmtree, self.cache, True)
        env = mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(self.cache)})
        env.start()
        self.addCleanup(env.stop)

    def cached(self, repo: str) -> None:
        folder = self.cache / ("models--" + repo.replace("/", "--"))
        (folder / "snapshots" / REVISION).mkdir(parents=True)
        (folder / "refs").mkdir()
        (folder / "refs" / "main").write_text(REVISION, encoding="ascii")

    def test_whisper_server(self) -> None:
        self.assertIsNone(readiness(SETUP, say_voices=()))
        far = dataclasses.replace(SETUP, stt_url="http://10.0.0.5:8178/v1/audio/transcriptions")
        self.assertEqual(
            readiness(far, say_voices=()),
            "the local address must be on this Mac (127.0.0.1, ::1 or localhost); 10.0.0.5 is not",
        )

    def test_mlx_package_and_model(self) -> None:
        setup = dataclasses.replace(SETUP, engine="mlx-whisper")
        with mock.patch.dict(sys.modules, {"mlx_whisper": None}):
            self.assertEqual(
                readiness(setup, say_voices=()), "the mlx-whisper package is not installed: pip install mlx-whisper==0.4.3"
            )
        with mock.patch.object(engines, "_installed", return_value=True):
            self.assertEqual(
                readiness(setup, say_voices=()),
                "the model mlx-community/whisper-turbo is not on this Mac: download it once (see the README, Try it on your Mac)",
            )
            self.cached("mlx-community/whisper-turbo")
            self.assertIsNone(readiness(setup, say_voices=()))
            parakeet = dataclasses.replace(SETUP, engine="parakeet-mlx", stt_model="me/parakeet")
            self.assertEqual(
                readiness(parakeet, say_voices=()),
                "the model me/parakeet is not on this Mac: download it once (see the README, Try it on your Mac)",
            )

    def test_apple_speech(self) -> None:
        setup = dataclasses.replace(SETUP, engine="apple-speech")
        self.assertEqual(readiness(setup, say_voices=()), NO_HELPER)
        helper = install_fixture(self, "fake_speech_helper.py")
        self.assertIsNone(readiness(dataclasses.replace(setup, helper=str(helper)), say_voices=()))

    def test_say_program_and_voice(self) -> None:
        with mock.patch.object(tts_say, "SAY_PROGRAM", "/nonexistent/say"):
            self.assertEqual(
                readiness(SETUP, say_voices=()), "the say program is not on this computer (it comes with macOS)"
            )
        voices = ("Albert", "Bad News")
        self.assertIsNone(readiness(dataclasses.replace(SETUP, voice="Bad News"), say_voices=voices))
        self.assertIsNone(readiness(SETUP, say_voices=voices))
        self.assertIsNone(readiness(dataclasses.replace(SETUP, voice="Zed"), say_voices=()))
        self.assertEqual(
            readiness(dataclasses.replace(SETUP, voice="Zed"), say_voices=voices),
            "the voice Zed is not installed on this Mac: add it in System Settings > Accessibility > Spoken Content",
        )

    def test_new_model_ids(self) -> None:
        setup = dataclasses.replace(SETUP, engine="qwen3-asr-0.6b")
        with mock.patch.dict(sys.modules, {"mlx_audio": None}):
            self.assertEqual(readiness(setup, say_voices=()), "the mlx-audio package is not installed: pip install mlx-audio==0.6.12")
        with mock.patch.object(engines, "_installed", return_value=True):
            self.assertIn("mlx-community/Qwen3-ASR-0.6B-8bit is not on this Mac", readiness(setup, say_voices=()) or "")
            self.cached("mlx-community/Qwen3-ASR-0.6B-8bit")
            self.assertIsNone(readiness(setup, say_voices=()))

    def test_mlx_voices(self) -> None:
        for voice, repo in (("qwen3-tts:ryan", tts_mlx.REPOS["qwen3-tts"]), ("kokoro:af_heart", tts_mlx.REPOS["kokoro"])):
            setup = dataclasses.replace(SETUP, voice=voice)
            with mock.patch.object(engines, "_installed", return_value=False):
                self.assertEqual(readiness(setup, say_voices=("Albert",)), "the mlx-audio package is not installed: pip install mlx-audio==0.6.12")
            with mock.patch.object(engines, "_installed", return_value=True):
                self.assertIn(f"{repo} is not on this Mac", readiness(setup, say_voices=("Albert",)) or "")
                self.cached(repo)
                self.assertIsNone(readiness(setup, say_voices=("Albert",)))  # not a say voice: say's list does not apply

    def test_model_lists(self) -> None:
        self.assertEqual([m.id for m in engines.SPEECH_MODELS], list(SPEECH_ENGINES[:4]))
        self.assertEqual([m.id for m in engines.TTS_MODELS], ["qwen3-tts", "kokoro", "say"])
        self.assertEqual(engines.DEFAULT_VOICE, "qwen3-tts:Ryan")
        qwen = engines.SPEECH_MODELS[0]
        with mock.patch.object(engines, "_installed", return_value=True):
            self.assertFalse(qwen.installed)
            self.cached(qwen.repo)
            self.assertTrue(qwen.installed)
            self.assertTrue(engines.TTS_MODELS[2].installed)
        with mock.patch.object(engines, "_installed", return_value=False):
            self.assertFalse(qwen.installed)

    def test_the_speech_engine_comes_first(self) -> None:
        setup = dataclasses.replace(SETUP, engine="apple-speech", voice="Zed")
        self.assertEqual(readiness(setup, say_voices=("Albert",)), NO_HELPER)

    def test_engine_readiness(self) -> None:
        setup = dataclasses.replace(SETUP, engine="parakeet-mlx", stt_model="me/parakeet")
        for repo in ("mlx-community/whisper-turbo", "mlx-community/Qwen3-ASR-0.6B-8bit", "mlx-community/whisper-small-mlx"):
            self.cached(repo)
        with mock.patch.object(engines, "_installed", return_value=True):
            result = engine_readiness(setup)
        self.assertEqual(
            result,
            (
                ("qwen3-asr-0.6b", None),
                ("parakeet-tdt-0.6b-v3", "the model mlx-community/parakeet-tdt-0.6b-v3 is not on this Mac: download it once (see the README, Try it on your Mac)"),
                ("whisper-small", None),
                ("whisper-large-v3-turbo", "the model mlx-community/whisper-large-v3-turbo is not on this Mac: download it once (see the README, Try it on your Mac)"),
                ("whisper-server", None),
                ("mlx-whisper", None),
                ("parakeet-mlx", "the model me/parakeet is not on this Mac: download it once (see the README, Try it on your Mac)"),
                ("apple-speech", NO_HELPER),
            ),
        )
        self.assertEqual(tuple(engine for engine, _ in result), SPEECH_ENGINES)


class CacheTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await retain(None)
        self.addAsyncCleanup(retain, None)

    async def test_one_engine_per_key(self) -> None:
        stt, tts = speech_engines(SETUP)
        self.assertIsInstance(stt, ServerSpeech)
        self.assertIsInstance(tts, SaySpeech)
        self.assertEqual(speech_engines(SETUP), (stt, tts))
        other_stt, other_tts = speech_engines(dataclasses.replace(SETUP, voice="Albert", rate=200))
        self.assertIs(other_stt, stt)
        self.assertIsNot(other_tts, tts)
        self.assertEqual((other_tts.voice, other_tts.rate), ("Albert", 200))  # type: ignore[attr-defined]
        self.assertIsNot(speech_engines(dataclasses.replace(SETUP, language="de-DE"))[0], stt)

    async def test_engine_kinds_and_defaults(self) -> None:
        mlx, _ = speech_engines(dataclasses.replace(SETUP, engine="mlx-whisper"))
        parakeet, _ = speech_engines(dataclasses.replace(SETUP, engine="parakeet-mlx", stt_model="/models/parakeet"))
        helper, _ = speech_engines(dataclasses.replace(SETUP, engine="apple-speech", helper="/Apps/jarvis-speech"))
        self.assertIsInstance(mlx, MlxWhisperSpeech)
        self.assertEqual(mlx.model, "mlx-community/whisper-turbo")  # type: ignore[attr-defined]
        self.assertIsInstance(parakeet, ParakeetSpeech)
        self.assertEqual(parakeet.model, "/models/parakeet")  # type: ignore[attr-defined]
        self.assertIsInstance(helper, HelperSpeech)
        self.assertEqual((helper.path, helper.language), ("/Apps/jarvis-speech", "en-US"))  # type: ignore[attr-defined]
        with self.assertRaises(ValueError):
            speech_engines(dataclasses.replace(SETUP, engine="nothing"))
        for engine, kind, model in (
            ("qwen3-asr-0.6b", Qwen3AsrSpeech, "mlx-community/Qwen3-ASR-0.6B-8bit"),
            ("parakeet-tdt-0.6b-v3", ParakeetSpeech, "mlx-community/parakeet-tdt-0.6b-v3"),
            ("whisper-small", MlxWhisperSpeech, "mlx-community/whisper-small-mlx"),
            ("whisper-large-v3-turbo", MlxWhisperSpeech, "mlx-community/whisper-large-v3-turbo"),
        ):
            stt, _ = speech_engines(dataclasses.replace(SETUP, engine=engine))
            self.assertIsInstance(stt, kind)
            self.assertEqual((stt.engine, stt.model), (engine, model))  # type: ignore[attr-defined]

    async def test_mlx_voices_make_an_mlx_engine(self) -> None:
        _, qwen = speech_engines(dataclasses.replace(SETUP, voice="qwen3-tts:ryan"))
        _, kokoro = speech_engines(dataclasses.replace(SETUP, voice="kokoro:af_heart", rate=350))
        self.assertIsInstance(qwen, MlxAudioSpeech)
        self.assertEqual((qwen.engine, qwen.speaker), ("qwen3-tts", "ryan"))  # type: ignore[attr-defined]
        self.assertEqual((kokoro.engine, kokoro.speaker, kokoro.speed), ("kokoro", "af_heart", 2.0))  # type: ignore[attr-defined]
        self.assertIsInstance(speech_engines(dataclasses.replace(SETUP, voice="kokoro"))[1], SaySpeech)

    async def test_say_program_is_read_when_the_engine_is_made(self) -> None:
        with mock.patch.object(tts_say, "SAY_PROGRAM", "/opt/say"):
            _, tts = speech_engines(SETUP)
        self.assertEqual(tts.program, "/opt/say")  # type: ignore[attr-defined]

    async def test_retain_closes_the_others(self) -> None:
        stt, tts = speech_engines(SETUP)
        new_voice = dataclasses.replace(SETUP, voice="Albert")
        _, other_tts = speech_engines(new_voice)
        other_stt, _ = speech_engines(dataclasses.replace(SETUP, stt_url="http://127.0.0.1:9000/x"))
        closed = []
        for engine in (stt, tts, other_tts, other_stt):
            engine.close = mock.AsyncMock(side_effect=lambda engine=engine: closed.append(engine))  # type: ignore[method-assign]
        await retain(new_voice)
        self.assertEqual(closed, [other_stt, tts])
        self.assertEqual(speech_engines(new_voice), (stt, other_tts))
        await retain(None)
        self.assertEqual(closed, [other_stt, tts, stt, other_tts])

    async def test_a_failing_close_is_logged(self) -> None:
        stt, _ = speech_engines(SETUP)
        stt.close = mock.AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        with self.assertLogs("jarvis.live.local_voice.engines", "WARNING") as logs:
            await retain(None)
        self.assertEqual(
            logs.output, ["WARNING:jarvis.live.local_voice.engines:closing the speech engine whisper-server failed (RuntimeError)"]
        )


if __name__ == "__main__":
    unittest.main()
