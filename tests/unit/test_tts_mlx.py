"""Text to speech with mlx-audio (Qwen3-TTS, Kokoro), with stand-in model calls and a stand-in Hugging Face cache."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np

from jarvis.live.local_voice import tts_mlx
from jarvis.live.local_voice.base import OUT_RATE, SpeechError
from jarvis.live.local_voice.tts_mlx import MlxAudioSpeech, split_voice

from tests.unit.test_stt_mlx import REVISION, hub


class FakeModel:
    sample_rate = OUT_RATE

    def get_supported_speakers(self) -> list[str]:
        return ["ryan", "vivian"]


class TtsMlxTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.cache = Path(tempfile.mkdtemp(prefix="jarvis-hub-"))
        self.addCleanup(shutil.rmtree, self.cache, True)
        env = mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(self.cache)})
        env.start()
        self.addCleanup(env.stop)
        modules = mock.patch.dict(sys.modules, {**hub(True), "mlx_audio": types.ModuleType("mlx_audio")})
        modules.start()
        self.addCleanup(modules.stop)
        self.opened: list[tuple[str, str]] = []
        self.spoken: list[tuple[str, str, str, float]] = []
        self.model = FakeModel()
        self.patch(tts_mlx, "_open", self.open)
        self.patch(tts_mlx, "_chunks", self.chunks)

    def patch(self, target: Any, name: str, value: Any) -> None:
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def cached(self, repo: str) -> Path:
        folder = self.cache / ("models--" + repo.replace("/", "--"))
        (folder / "snapshots" / REVISION).mkdir(parents=True)
        (folder / "refs").mkdir()
        (folder / "refs" / "main").write_text(REVISION, encoding="ascii")
        return folder / "snapshots" / REVISION

    def open(self, model: str, folder: str) -> Any:
        self.opened.append((model, folder))
        return self.model

    def chunks(self, model: str, state: Any, text: str, speaker: str, speed: float) -> Any:
        self.spoken.append((model, text, speaker, speed))
        yield np.full(240, 0.5, np.float32)
        yield np.array([-1.0, 2.0], np.float32)  # clipped

    def test_voice_names(self) -> None:
        self.assertEqual(split_voice("qwen3-tts:ryan"), ("qwen3-tts", "ryan"))
        self.assertEqual(split_voice("kokoro:af_heart"), ("kokoro", "af_heart"))
        for voice in ("default", "Samantha", "kokoro", "kokoro:", "piper:amy"):
            self.assertIsNone(split_voice(voice))
        with self.assertRaises(ValueError):
            MlxAudioSpeech("Samantha")

    async def test_load_once_then_speak_sentences(self) -> None:
        folder = self.cached(tts_mlx.REPOS["qwen3-tts"])
        engine = MlxAudioSpeech("qwen3-tts:Ryan")  # the model's speakers are lower case; any case works
        await asyncio.gather(engine.load(), engine.load())
        self.assertEqual(os.environ["HF_HUB_OFFLINE"], "1")
        pcm = await engine.synthesize("Hello there.")
        self.assertEqual(self.opened, [("qwen3-tts", str(folder))])
        self.assertEqual(self.spoken, [("qwen3-tts", "Hello.", "Ryan", 1.0), ("qwen3-tts", "Hello there.", "Ryan", 1.0)])
        samples = np.frombuffer(pcm, "<i2")
        self.assertEqual(len(samples), 242)
        self.assertEqual((samples[0], samples[-2], samples[-1]), (16383, -32767, 32767))
        await engine.close()
        await engine.synthesize("Again.")
        self.assertEqual(len(self.opened), 2)  # closed: the next sentence loads again

    async def test_only_complete_fixed_responses_are_shared_by_a_voice(self):
        self.cached(tts_mlx.REPOS["qwen3-tts"])
        engine = MlxAudioSpeech("qwen3-tts:ryan")

        async def collect(text):
            return [chunk async for chunk in engine.stream(text)]

        first, second = await asyncio.gather(collect("Started."), collect("Started."))
        self.assertEqual(first, second)
        self.assertEqual(len(first), 2)
        self.assertEqual(first, await collect("Started."))
        await collect("The note says Berlin.")
        await collect("The note says Berlin.")
        self.assertEqual([item[1] for item in self.spoken], ["Hello.", "Started.", "The note says Berlin.",
                                                            "The note says Berlin."])
        await engine.close()
        await collect("Started.")
        self.assertEqual(len(self.spoken), 6)

    async def test_stream_gives_each_chunk_as_the_model_makes_it(self) -> None:
        self.cached(tts_mlx.REPOS["qwen3-tts"])
        engine = MlxAudioSpeech("qwen3-tts:ryan")
        parts = [np.frombuffer(pcm, "<i2") for pcm in [pcm async for pcm in engine.stream("Hello there.")]]
        self.assertEqual([len(part) for part in parts], [240, 2])
        self.assertEqual((parts[0][0], parts[1][0], parts[1][1]), (16383, -32767, 32767))

    async def test_closing_a_stream_stops_the_model_and_a_failure_is_a_speech_error(self) -> None:
        self.cached(tts_mlx.REPOS["qwen3-tts"])
        engine = MlxAudioSpeech("qwen3-tts:ryan")
        await engine.load()
        made: list[int] = []

        def endless(*_: Any) -> Any:
            for number in range(10_000):
                made.append(number)
                yield np.zeros(24, np.float32)

        self.patch(tts_mlx, "_chunks", endless)
        stream = engine.stream("Go on.")
        await anext(stream)
        await stream.aclose()
        await asyncio.sleep(0.2)
        self.assertLess(len(made), 10_000)

        def broken(*_: Any) -> Any:
            yield np.zeros(24, np.float32)
            raise RuntimeError("boom")

        self.patch(tts_mlx, "_chunks", broken)
        with self.assertRaises(SpeechError) as caught:
            [pcm async for pcm in engine.stream("Hi.")]
        self.assertEqual(caught.exception.reason, "qwen3-tts could not speak the sentence (RuntimeError)")

    async def test_kokoro_speed_follows_the_rate(self) -> None:
        self.cached(tts_mlx.REPOS["kokoro"])
        await MlxAudioSpeech("kokoro:bf_emma", rate=175 // 2 * 2).synthesize("Hi.")
        self.assertEqual(self.spoken[-1][2:], ("bf_emma", 174 / 175))

    async def test_missing_model_and_package(self) -> None:
        with self.assertRaises(SpeechError) as caught:
            await MlxAudioSpeech("kokoro:af_heart").load()
        self.assertIn("mlx-community/Kokoro-82M-bf16 is not on this Mac", caught.exception.reason)
        self.cached(tts_mlx.REPOS["kokoro"])
        with mock.patch.dict(sys.modules, {"mlx_audio": None}), self.assertRaises(SpeechError) as caught:
            await MlxAudioSpeech("kokoro:af_heart").load()
        self.assertEqual(caught.exception.reason, "the mlx-audio package is not installed: pip install mlx-audio==0.6.12")

    async def test_downloads_still_on_are_refused(self) -> None:
        self.cached(tts_mlx.REPOS["kokoro"])
        with mock.patch.dict(sys.modules, hub(False)), self.assertRaises(SpeechError) as caught:
            await MlxAudioSpeech("kokoro:af_heart").load()
        self.assertEqual(caught.exception.reason, "Jarvis could not turn off downloads for kokoro")

    async def test_unknown_speaker_and_failing_model(self) -> None:
        self.cached(tts_mlx.REPOS["qwen3-tts"])
        with self.assertRaises(SpeechError) as caught:
            await MlxAudioSpeech("qwen3-tts:nobody").load()
        self.assertEqual(caught.exception.reason, "qwen3-tts has no speaker nobody")
        engine = MlxAudioSpeech("qwen3-tts:ryan")
        await engine.load()

        def broken(*args: Any) -> Any:
            raise RuntimeError("metal")
            yield

        with mock.patch.object(tts_mlx, "_chunks", broken), self.assertRaises(SpeechError) as caught:
            await engine.synthesize("Hi.")
        self.assertEqual(caught.exception.reason, "qwen3-tts could not speak the sentence (RuntimeError)")

    async def test_cancelling_stops_at_the_next_chunk(self) -> None:
        self.cached(tts_mlx.REPOS["qwen3-tts"])
        engine = MlxAudioSpeech("qwen3-tts:ryan")
        await engine.load()
        started, release = threading.Event(), threading.Event()
        produced: list[int] = []

        def slow(*args: Any) -> Any:
            for index in range(100):
                started.set()
                release.wait(5)
                produced.append(index)
                yield np.zeros(10, np.float32)

        with mock.patch.object(tts_mlx, "_chunks", slow):
            task = asyncio.ensure_future(engine.synthesize("A long sentence."))
            await asyncio.to_thread(started.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            for _ in range(100):
                if not engine._lock.locked():
                    break
                await asyncio.sleep(0.01)
        self.assertLess(len(produced), 5)

    def test_resampling_to_24_khz(self) -> None:
        pcm = tts_mlx._pcm16([np.zeros(160, np.float32)], 16000)
        self.assertEqual(len(pcm), 2 * 240)
        self.assertEqual(tts_mlx._pcm16([], OUT_RATE), b"")


if __name__ == "__main__":
    unittest.main()
