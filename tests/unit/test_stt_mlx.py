"""Speech to text with an MLX model in the brain, with stand-in packages and a stand-in Hugging Face cache."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from jarvis.live.local_voice import stt_mlx
from jarvis.live.local_voice.base import SpeechError
from jarvis.live.local_voice.stt_mlx import MlxWhisperSpeech, ParakeetSpeech, Qwen3AsrSpeech, model_folder

REPO = "mlx-community/whisper-turbo"
REVISION = "0123456789abcdef0123456789abcdef01234567"
PCM = bytes(3200)

# A stand-in for the mlx_whisper package that notes, at import, whether downloads were already off.
FAKE_PACKAGE = """
import os
SEEN_AT_IMPORT = {name: os.environ.get(name) for name in ("HF_HUB_OFFLINE", "HF_HUB_DISABLE_TELEMETRY")}
"""


def hub(offline: bool) -> dict[str, types.ModuleType]:
    """Stand-in ``huggingface_hub`` modules whose HF_HUB_OFFLINE is ``offline``."""
    package = types.ModuleType("huggingface_hub")
    constants = types.ModuleType("huggingface_hub.constants")
    constants.HF_HUB_OFFLINE = offline  # type: ignore[attr-defined]
    package.constants = constants  # type: ignore[attr-defined]
    return {"huggingface_hub": package, "huggingface_hub.constants": constants}


class MlxTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.cache = Path(tempfile.mkdtemp(prefix="jarvis-hub-"))
        self.addCleanup(shutil.rmtree, self.cache, True)
        repo = self.cache / ("models--" + REPO.replace("/", "--"))
        self.folder = repo / "snapshots" / REVISION
        self.folder.mkdir(parents=True)
        (repo / "refs").mkdir()
        (repo / "refs" / "main").write_text(REVISION + "\n", encoding="ascii")
        env = mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(self.cache)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("HF_HUB_OFFLINE", "HF_HUB_DISABLE_TELEMETRY"):
            os.environ.pop(name, None)
        modules = mock.patch.dict(sys.modules, hub(True))
        modules.start()
        self.addCleanup(modules.stop)
        sys.modules.pop("mlx_whisper", None)
        packages = tempfile.mkdtemp(prefix="jarvis-packages-")
        self.addCleanup(shutil.rmtree, packages, True)
        Path(packages, "mlx_whisper.py").write_text(FAKE_PACKAGE, encoding="utf-8")
        sys.path.insert(0, packages)
        self.addCleanup(sys.path.remove, packages)
        self.calls: list[tuple[Any, int, str]] = []

    def seam(self, text: str = "hello") -> Any:
        def call(state: Any, pcm: bytes, language: str) -> str:
            self.calls.append((state, len(pcm), language))
            return text

        return call


class ModelFolderTest(MlxTestCase):
    def test_repo_id_resolves_to_the_snapshot(self) -> None:
        self.assertEqual(model_folder(REPO), str(self.folder))

    def test_hf_home(self) -> None:
        with mock.patch.dict(os.environ, {"HF_HOME": str(self.cache.parent / "nowhere")}):
            os.environ.pop("HF_HUB_CACHE")
            self.assertIsNone(model_folder(REPO))

    def test_absolute_folder(self) -> None:
        self.assertEqual(model_folder(str(self.folder)), str(self.folder))
        self.assertIsNone(model_folder("/nonexistent/whisper"))

    def test_bad_revision(self) -> None:
        (self.folder.parent.parent / "refs" / "main").write_text("../../elsewhere", encoding="ascii")
        self.assertIsNone(model_folder(REPO))


class MlxWhisperTest(MlxTestCase):
    async def test_load_warms_up_once_with_the_folder(self) -> None:
        engine = MlxWhisperSpeech(REPO)
        with mock.patch.object(stt_mlx, "_mlx_whisper_call", self.seam("what time is it")):
            with self.assertLogs("jarvis.live.local_voice.stt_mlx", "INFO") as logs:
                await engine.load()
            await engine.load()
            text = await engine.transcribe(PCM, language="de-DE", vocabulary=["Jarvis"])
        self.assertEqual(text, "what time is it")
        module = sys.modules["mlx_whisper"]
        self.assertEqual(module.SEEN_AT_IMPORT, {"HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"})  # type: ignore[attr-defined]
        warm_up, utterance = self.calls
        self.assertEqual(warm_up, ((module, str(self.folder)), 16000, "en"))
        self.assertEqual(utterance, ((module, str(self.folder)), len(PCM), "de"))
        self.assertEqual(len(logs.records), 1)
        self.assertRegex(logs.output[0], rf"speech-to-text: mlx-whisper model {self.folder} loaded in \d+\.\d s")

    async def test_cache_miss(self) -> None:
        with self.assertRaises(SpeechError) as caught:
            await MlxWhisperSpeech("mlx-community/nothing").load()
        self.assertEqual(
            caught.exception.reason,
            "the model mlx-community/nothing is not on this Mac: download it once (see the README, Try it on your Mac)",
        )

    async def test_missing_path(self) -> None:
        with self.assertRaises(SpeechError) as caught:
            await MlxWhisperSpeech("/nonexistent/whisper").load()
        self.assertIn("the model /nonexistent/whisper is not on this Mac", caught.exception.reason)

    async def test_missing_package(self) -> None:
        with mock.patch.dict(sys.modules, {"mlx_whisper": None}):
            with self.assertRaises(SpeechError) as caught:
                await MlxWhisperSpeech(REPO).load()
        self.assertEqual(caught.exception.reason, "the mlx-whisper package is not installed: pip install mlx-whisper==0.4.3")

    async def test_downloads_still_on_are_refused(self) -> None:
        with mock.patch.dict(sys.modules, hub(False)), mock.patch.object(stt_mlx, "_mlx_whisper_call", self.seam()):
            with self.assertRaises(SpeechError) as caught:
                await MlxWhisperSpeech(REPO).load()
        self.assertEqual(caught.exception.reason, "Jarvis could not turn off downloads for mlx-whisper")
        self.assertEqual(self.calls, [])

    async def test_a_failing_package_call(self) -> None:
        def broken(state: Any, pcm: bytes, language: str) -> str:
            raise RuntimeError("bad weights")

        with mock.patch.object(stt_mlx, "_mlx_whisper_call", broken):
            with self.assertRaises(SpeechError) as caught:
                await MlxWhisperSpeech(REPO).load()
        self.assertEqual(caught.exception.reason, f"mlx-whisper could not load the model in {self.folder} (RuntimeError)")

    async def test_transcriptions_run_one_at_a_time(self) -> None:
        running = 0
        most = 0
        guard = threading.Lock()

        def slow(state: Any, pcm: bytes, language: str) -> str:
            nonlocal running, most
            with guard:
                running += 1
                most = max(most, running)
            time.sleep(0.05)
            with guard:
                running -= 1
            return "x"

        engine = MlxWhisperSpeech(REPO)
        with mock.patch.object(stt_mlx, "_mlx_whisper_call", slow):
            await engine.load()
            texts = await asyncio.gather(
                *(engine.transcribe(PCM, language="en", vocabulary=[]) for _ in range(3))
            )
        self.assertEqual(texts, ["x", "x", "x"])
        self.assertEqual(most, 1)

    async def test_concurrent_and_cancelled_loads_share_one_load(self) -> None:
        opened = []
        started = threading.Event()
        release = threading.Event()

        def open_model(module: Any, folder: str) -> Any:
            opened.append(folder)
            started.set()
            release.wait(5)
            return (module, folder)

        engine = MlxWhisperSpeech(REPO)
        with mock.patch.object(stt_mlx, "_mlx_whisper_open", open_model), mock.patch.object(
            stt_mlx, "_mlx_whisper_call", self.seam()
        ):
            first = asyncio.create_task(engine.load())
            second = asyncio.create_task(engine.load())
            await asyncio.to_thread(started.wait, 5)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            release.set()
            await second
            await engine.load()
        self.assertEqual(opened, [str(self.folder)])
        self.assertEqual(len(self.calls), 1)

    async def test_a_failed_load_runs_again(self) -> None:
        engine = MlxWhisperSpeech(REPO)
        with mock.patch.dict(sys.modules, {"mlx_whisper": None}):
            with self.assertRaises(SpeechError):
                await engine.load()
        with mock.patch.object(stt_mlx, "_mlx_whisper_call", self.seam()):
            await engine.load()
        self.assertEqual(len(self.calls), 1)

    async def test_close_drops_the_model(self) -> None:
        engine = MlxWhisperSpeech(REPO)
        with mock.patch.object(stt_mlx, "_mlx_whisper_call", self.seam()):
            await engine.load()
            await engine.close()
            await engine.transcribe(PCM, language="en", vocabulary=[])
        self.assertEqual([size for _, size, _ in self.calls], [16000, 16000, len(PCM)])


class ParakeetTest(MlxTestCase):
    async def test_load_and_transcribe(self) -> None:
        package = types.ModuleType("parakeet_mlx")
        loaded: list[str] = []

        def from_pretrained(folder: str) -> str:
            loaded.append(folder)
            return "model"

        package.from_pretrained = from_pretrained  # type: ignore[attr-defined]
        with mock.patch.dict(sys.modules, {"parakeet_mlx": package}), mock.patch.object(
            stt_mlx, "_parakeet_call", self.seam("bonjour")
        ):
            engine = ParakeetSpeech(str(self.folder))
            await engine.load()
            text = await engine.transcribe(PCM, language="fr-FR", vocabulary=[])
        self.assertEqual(text, "bonjour")
        self.assertEqual(loaded, [str(self.folder)])
        self.assertEqual(self.calls, [("model", 16000, "en"), ("model", len(PCM), "fr")])

    async def test_missing_package(self) -> None:
        with mock.patch.dict(sys.modules, {"parakeet_mlx": None}):
            with self.assertRaises(SpeechError) as caught:
                await ParakeetSpeech(REPO).load()
        self.assertEqual(caught.exception.reason, "the parakeet-mlx package is not installed: pip install parakeet-mlx==0.8.2")


class Qwen3AsrTest(MlxTestCase):
    async def test_load_and_transcribe_with_the_vocabulary(self) -> None:
        calls: list[tuple[Any, int, str, tuple[str, ...]]] = []

        def call(state: Any, pcm: bytes, language: str, vocabulary: Any = ()) -> str:
            calls.append((state, len(pcm), language, tuple(vocabulary)))
            return "hello jarvis"

        with mock.patch.dict(sys.modules, {"mlx_audio": types.ModuleType("mlx_audio")}), mock.patch.object(
            stt_mlx, "_qwen3_asr_open", lambda module, folder: f"model in {folder}"
        ), mock.patch.object(stt_mlx, "_qwen3_asr_call", call):
            engine = Qwen3AsrSpeech(REPO, "qwen3-asr-0.6b")
            await engine.load()
            text = await engine.transcribe(PCM, language="en-GB", vocabulary=["Jarvis"])
        self.assertEqual(text, "hello jarvis")
        model = f"model in {self.folder}"
        self.assertEqual(calls, [(model, 16000, "en", ()), (model, len(PCM), "en", ("Jarvis",))])

    def test_the_package_call(self) -> None:
        seen: dict[str, Any] = {}

        class Model:
            def generate(self, audio: Any, **kwargs: Any) -> Any:
                seen.update(kwargs, size=len(audio))
                return types.SimpleNamespace(text=" hi")

        self.assertEqual(stt_mlx._qwen3_asr_call(Model(), PCM, "fr", ["Jarvis"]), " hi")
        self.assertEqual(seen, {"language": "fr", "hotwords": ["Jarvis"], "size": 1600})
        stt_mlx._qwen3_asr_call(Model(), PCM, "", [])
        self.assertEqual((seen["language"], seen["hotwords"]), (None, None))

    async def test_missing_package(self) -> None:
        with mock.patch.dict(sys.modules, {"mlx_audio": None}), self.assertRaises(SpeechError) as caught:
            await Qwen3AsrSpeech(REPO, "qwen3-asr-0.6b").load()
        self.assertEqual(caught.exception.reason, "the mlx-audio package is not installed: pip install mlx-audio==0.6.12")


if __name__ == "__main__":
    unittest.main()
