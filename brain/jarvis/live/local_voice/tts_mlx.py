"""Text to speech with an MLX model inside the brain, through ``mlx-audio``: Qwen3-TTS 0.6B or Kokoro-82M.

The voice setting names the model and its speaker: ``qwen3-tts:<speaker>`` or ``kokoro:<voice>``. As with
speech to text (``stt_mlx``), the model must already be in the Hugging Face cache, downloads are turned off
before the package is imported, and nothing is ever downloaded. The model loads once, then speaks one
sentence at a time in a thread. ``stream`` gives a sentence's audio chunk by chunk as the model makes it
(Qwen3-TTS every STREAM_INTERVAL_S of audio), so the first sound does not wait for the whole sentence.
Cancelling a sentence stops it at the next chunk the model gives.

The package calls sit behind ``_open`` and ``_chunks``, which tests replace.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any

from jarvis.live.local_voice.base import OUT_RATE, SpeechError
from jarvis.live.local_voice.stt_mlx import (
    LOAD_TIMEOUT_S,
    SharedLoad,
    _import_package,
    check_downloads_off,
    missing_model,
    model_folder,
    turn_downloads_off,
)

log = logging.getLogger(__name__)

QWEN3_TTS = "qwen3-tts"
KOKORO = "kokoro"
REPOS = {QWEN3_TTS: "mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-8bit", KOKORO: "mlx-community/Kokoro-82M-bf16"}
MODEL_TYPES = {QWEN3_TTS: "qwen3_tts", KOKORO: "kokoro"}  # mlx-audio guesses it from the folder name otherwise
QWEN3_SPEAKERS = ("Ryan", "Aiden", "Vivian", "Serena", "Uncle_Fu", "Dylan", "Eric", "Ono_Anna", "Sohee")  # any case works
DEFAULT_VOICES = {QWEN3_TTS: f"{QWEN3_TTS}:Ryan", KOKORO: f"{KOKORO}:af_heart"}
SAY_WORDS_PER_MINUTE = 175  # the rate Kokoro's speed 1.0 is taken to match
WARM_UP_TEXT = "Hello."
# Only fixed, public acknowledgements. Cache PCM per engine, speaker and rate in RAM.
FIXED_REPLIES = frozenset({"Started.", "Saved for later.", "Reminder set.", "Remembered.", "Saved and verified.",
                           "Copied and verified.", "Skill cancelled.", "Here it is.", "Reminder updated.",
                           "Moved to tomorrow.", "No new changes.", "Still watching.", "Stopped watching."})
STREAM_INTERVAL_S = 0.24  # Three 12.5 Hz codec frames per streaming chunk.


def split_voice(voice: str) -> tuple[str, str] | None:
    """(model, speaker) of an MLX voice name, or None for a ``say`` voice."""
    model, sep, speaker = voice.partition(":")
    return (model, speaker) if sep and model in REPOS and speaker else None


def _open(model: str, folder: str) -> Any:
    from mlx_audio.tts.utils import load_model

    return load_model(folder, model_type=MODEL_TYPES[model])


def _chunks(model: str, state: Any, text: str, speaker: str, speed: float) -> Iterator[Any]:
    """The audio of ``text`` as float arrays at the model's rate, chunk by chunk."""
    if model == QWEN3_TTS:
        results = state.generate_custom_voice(
            text=text, speaker=speaker.lower(), language="auto", stream=True, streaming_interval=STREAM_INTERVAL_S
        )
    else:
        results = state.generate(text=text, voice=speaker, lang_code=speaker[0], speed=speed)
    for result in results:
        yield result.audio


def _pcm16(chunks: list[Any], rate: int) -> bytes:
    """Float chunks at ``rate`` as PCM16 LE mono at OUT_RATE."""
    import numpy as np

    audio = np.concatenate([np.asarray(chunk, dtype=np.float32).reshape(-1) for chunk in chunks]) if chunks else np.zeros(0, np.float32)
    if rate != OUT_RATE and audio.size:
        # ponytail: linear resampling; both models speak at 24 kHz today, so this does not run
        count = round(audio.size * OUT_RATE / rate)
        audio = np.interp(np.linspace(0, audio.size - 1, count), np.arange(audio.size), audio).astype(np.float32)
    return (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()


class MlxAudioSpeech:
    """A ``qwen3-tts:<speaker>`` or ``kokoro:<voice>`` voice: one model load, one sentence at a time."""

    out_rate = OUT_RATE
    load_timeout_s = LOAD_TIMEOUT_S

    def __init__(self, voice: str, rate: int = 0, repo: str = "") -> None:
        parts = split_voice(voice)
        if parts is None:
            raise ValueError(f"{voice!r} is not an mlx-audio voice")
        self.engine, self.speaker = parts
        self.voice = voice
        self.rate = rate
        self.repo = repo or REPOS[self.engine]
        self.speed = rate / SAY_WORDS_PER_MINUTE if rate else 1.0  # Kokoro only; Qwen3-TTS has no speed
        self._load = SharedLoad(self._load_in_thread)
        self._lock = threading.Lock()  # the model serves one thread at a time
        self._state: Any = None
        self._model_rate = OUT_RATE
        self._fixed: dict[str, tuple[bytes, ...]] = {}

    async def load(self) -> None:
        await self._load()

    async def _load_in_thread(self) -> None:
        await asyncio.to_thread(self._load_sync)

    def _load_sync(self) -> None:
        started = time.monotonic()
        folder = model_folder(self.repo)
        if folder is None:
            raise SpeechError(missing_model(self.repo))
        turn_downloads_off()
        _import_package("mlx-audio")
        check_downloads_off(self.engine)
        with self._lock:
            try:
                state = _open(self.engine, folder)
                if self.engine == QWEN3_TTS and self.speaker.lower() not in state.get_supported_speakers():
                    raise SpeechError(f"{self.engine} has no speaker {self.speaker}")
                list(_chunks(self.engine, state, WARM_UP_TEXT, self.speaker, self.speed))  # the first call builds the text front end
            except SpeechError:
                raise
            except Exception as exc:
                raise SpeechError(f"{self.engine} could not load the model in {folder} ({type(exc).__name__})") from None
            self._state = state
            self._model_rate = int(getattr(state, "sample_rate", OUT_RATE))
        log.info("text-to-speech: %s model %s loaded in %.1f s", self.engine, folder, time.monotonic() - started)

    def _synthesize_sync(self, text: str, stop: threading.Event) -> bytes:
        chunks: list[Any] = []
        with self._lock:
            try:
                for chunk in _chunks(self.engine, self._state, text, self.speaker, self.speed):
                    if stop.is_set():
                        return b""
                    chunks.append(chunk)
            except Exception as exc:
                raise SpeechError(f"{self.engine} could not speak the sentence ({type(exc).__name__})") from None
        return _pcm16(chunks, self._model_rate)

    async def synthesize(self, text: str) -> bytes:
        """PCM16 LE mono at 24 kHz for one sentence. Cancelling stops the model at its next chunk."""
        await self.load()
        stop = threading.Event()
        try:
            return await asyncio.to_thread(self._synthesize_sync, text, stop)
        finally:
            stop.set()

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        """PCM16 LE mono at 24 kHz for one sentence, chunk by chunk. Closing it stops the model at its next chunk."""
        await self.load()
        cache = self._fixed
        if cached := cache.get(text):
            for part in cached:
                yield part
            return
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes | SpeechError | None] = asyncio.Queue()
        stop = threading.Event()

        def put(item: bytes | SpeechError | None) -> None:
            if not loop.is_closed():
                loop.call_soon_threadsafe(queue.put_nowait, item)

        def run() -> None:
            try:
                with self._lock:
                    if stop.is_set():
                        return
                    # Another stream may have populated the cache while this worker waited.
                    if cached := cache.get(text):
                        for part in cached:
                            put(part)
                        return
                    parts = []
                    for chunk in _chunks(self.engine, self._state, text, self.speaker, self.speed):
                        if stop.is_set():
                            return
                        pcm = _pcm16([chunk], self._model_rate)
                        put(pcm)
                        if text in FIXED_REPLIES:
                            parts.append(pcm)
                    if parts and not stop.is_set() and 0 < sum(map(len, parts)) <= 10 * OUT_RATE:
                        cache[text] = tuple(parts)
            except Exception as exc:
                put(SpeechError(f"{self.engine} could not speak the sentence ({type(exc).__name__})"))
            finally:
                put(None)

        loop.run_in_executor(None, run)  # ponytail: not awaited; the thread ends by itself at the model's next chunk
        try:
            while (item := await queue.get()) is not None:
                if isinstance(item, SpeechError):
                    raise item
                yield item
        finally:
            stop.set()

    async def close(self) -> None:
        """Drop the model, so its memory is freed once a running sentence ends. A later call loads again."""
        self._fixed = {}  # Detach any in-flight worker from the new cache.
        self._state = None
        self._load.reset()
