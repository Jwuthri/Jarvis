"""Speech to text with an MLX model inside the brain: ``mlx-whisper``, ``parakeet-mlx`` or ``mlx-audio`` (Qwen3-ASR).

The model must already be on this Mac: an absolute folder, or a Hugging Face repo id that is in the
local Hugging Face cache. Jarvis passes the folder to the package, turns the hub's downloads off before
the package is imported, and refuses to run when they stay on. Nothing is ever downloaded.

The optional packages are imported only when an engine loads. Their calls sit behind one function per
package (``_mlx_whisper_call``, ``_parakeet_call``, ``_qwen3_asr_call``), which take PCM16 bytes.
"""

from __future__ import annotations

import abc
import asyncio
import importlib
import importlib.util
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from jarvis.live.local_voice.base import IN_RATE, SpeechError
from jarvis.live.local_voice.stt_server import primary_language

log = logging.getLogger(__name__)

LOAD_TIMEOUT_S = 90.0
WARM_UP_MS = 500
# package -> (module, pip pin); an engine names its package in ``package``
PACKAGES = {
    "mlx-whisper": ("mlx_whisper", "mlx-whisper==0.4.3"),
    "parakeet-mlx": ("parakeet_mlx", "parakeet-mlx==0.8.2"),
    "mlx-audio": ("mlx_audio", "mlx-audio==0.6.12"),
}
_REVISION = re.compile(r"[0-9a-f]{40,64}")


class SharedLoad:
    """Runs one load for every caller: a second caller awaits the load already running.

    A caller that is cancelled leaves the load running (it is awaited through ``asyncio.shield``), so
    the next call awaits the same load. A load that failed runs again at the next call; ``reset`` makes
    the next call load again after a success too.
    """

    def __init__(self, run: Callable[[], Awaitable[None]]) -> None:
        self._run = run
        self._task: asyncio.Task[None] | None = None

    def reset(self) -> None:
        self._task = None

    async def __call__(self) -> None:
        task = self._task
        if task is None or (task.done() and (task.cancelled() or task.exception() is not None)):
            task = asyncio.get_running_loop().create_task(self._run())
            task.add_done_callback(_retrieve)
            self._task = task
        await asyncio.shield(task)


def _retrieve(task: asyncio.Task[None]) -> None:
    """Mark a load's failure as seen: the caller that awaits it raises it, and a later call retries."""
    if not task.cancelled():
        task.exception()


def hub_cache() -> Path:
    """The Hugging Face hub cache folder: HF_HUB_CACHE, else HF_HOME/hub, else ~/.cache/huggingface/hub."""
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"]).expanduser()
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]).expanduser() / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def model_folder(model: str) -> str | None:
    """The folder that holds ``model`` on this Mac, or None when it is not there.

    An absolute path (or one starting with ``~``) must be a folder. A repo id resolves to the snapshot
    that the cache's ``refs/main`` names, in the standard Hugging Face cache layout.
    """
    if model.startswith(("/", "~")):
        path = Path(model).expanduser()
        return str(path) if path.is_dir() else None
    repo = hub_cache() / ("models--" + model.replace("/", "--"))
    try:
        revision = (repo / "refs" / "main").read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if _REVISION.fullmatch(revision) is None:
        return None
    snapshot = repo / "snapshots" / revision
    return str(snapshot) if snapshot.is_dir() else None


def missing_model(model: str) -> str:
    return f"the model {model} is not on this Mac: download it once (see the README, Try it on your Mac)"


def _import_package(package: str) -> Any:
    module_name, pin = PACKAGES[package]
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name == module_name:
            raise SpeechError(f"the {package} package is not installed: pip install {pin}") from None
        raise SpeechError(f"the {package} package could not be loaded: it needs {exc.name}") from None
    except ImportError as exc:
        raise SpeechError(f"the {package} package could not be loaded ({type(exc).__name__})") from None


def turn_downloads_off() -> None:
    """Set the Hugging Face hub's offline switches; call before the package that imports the hub."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"


def check_downloads_off(engine: str) -> None:
    """Refuse when the Hugging Face hub was imported before downloads were turned off."""
    if "huggingface_hub" not in sys.modules and importlib.util.find_spec("huggingface_hub") is None:
        return  # no hub package: nothing in the process can download a model
    constants = importlib.import_module("huggingface_hub.constants")
    if getattr(constants, "HF_HUB_OFFLINE", None) is not True:
        raise SpeechError(f"Jarvis could not turn off downloads for {engine}")


def _audio(pcm: bytes) -> Any:
    """PCM16 LE as a float32 numpy array in [-1, 1)."""
    import numpy as np

    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def _mlx_whisper_open(module: Any, folder: str) -> Any:
    return (module, folder)  # mlx_whisper loads and keeps the model at its first transcribe


def _mlx_whisper_call(state: Any, pcm: bytes, language: str) -> str:
    module, folder = state
    return module.transcribe(_audio(pcm), path_or_hf_repo=folder, language=language)["text"]


def _parakeet_open(module: Any, folder: str) -> Any:
    return module.from_pretrained(folder)


def _parakeet_call(state: Any, pcm: bytes, language: str) -> str:
    import mlx.core as mx
    from parakeet_mlx.audio import get_logmel

    mel = get_logmel(mx.array(_audio(pcm)), state.preprocessor_config)
    return state.generate(mel)[0].text  # the model finds the language itself


def _qwen3_asr_open(module: Any, folder: str) -> Any:
    from mlx_audio.stt import load

    return load(folder)


def _qwen3_asr_call(state: Any, pcm: bytes, language: str, vocabulary: Sequence[str] = ()) -> str:
    result = state.generate(_audio(pcm), language=language or None, hotwords=list(vocabulary) or None)
    return result.text


class _MlxSpeech(abc.ABC):
    """An MLX speech model in the brain process: one load, then one transcription at a time in a thread."""

    engine = ""
    package = ""  # a key of PACKAGES
    load_timeout_s = LOAD_TIMEOUT_S

    def __init__(self, model: str, engine: str = "") -> None:
        self.model = model
        if engine:
            self.engine = engine  # the setting's id, for logs and errors
        self._load = SharedLoad(self._load_in_thread)
        self._lock = threading.Lock()  # the model serves one thread at a time
        self._state: Any = None

    @abc.abstractmethod
    def _open(self, module: Any, folder: str) -> Any:
        """Load the model in ``folder`` with the imported package; the result is what ``_call`` gets."""

    @abc.abstractmethod
    def _call(self, state: Any, pcm: bytes, language: str, vocabulary: Sequence[str] = ()) -> str:
        """The text of ``pcm`` (PCM16 LE mono at IN_RATE); ``vocabulary`` is a hint the engine may ignore."""

    async def load(self) -> None:
        await self._load()

    async def _load_in_thread(self) -> None:
        await asyncio.to_thread(self._load_sync)

    def _load_sync(self) -> None:
        started = time.monotonic()
        folder = model_folder(self.model)
        if folder is None:
            raise SpeechError(missing_model(self.model))
        turn_downloads_off()
        module = _import_package(self.package)
        check_downloads_off(self.engine)
        silence = bytes(2 * IN_RATE * WARM_UP_MS // 1000)
        with self._lock:
            try:
                state = self._open(module, folder)
                self._call(state, silence, "en")
            except Exception as exc:
                raise SpeechError(f"{self.engine} could not load the model in {folder} ({type(exc).__name__})") from None
            self._state = state
        log.info("speech-to-text: %s model %s loaded in %.1f s", self.engine, folder, time.monotonic() - started)

    def _transcribe_sync(self, pcm: bytes, language: str, vocabulary: Sequence[str] = ()) -> str:
        with self._lock:
            try:
                text = self._call(self._state, pcm, language, vocabulary)
            except Exception as exc:
                raise SpeechError(f"{self.engine} could not transcribe the speech ({type(exc).__name__})") from None
        if not isinstance(text, str):
            raise SpeechError(f"{self.engine} gave no text")
        return text

    async def transcribe(self, pcm: bytes, *, language: str, vocabulary: Sequence[str]) -> str:
        """The text of one utterance. Cancelling abandons the result; the thread finishes on its own."""
        await self.load()
        return await asyncio.to_thread(self._transcribe_sync, pcm, primary_language(language), tuple(vocabulary))

    async def close(self) -> None:
        """Drop the model, so its memory is freed once a running transcription ends. A later call loads again."""
        self._state = None
        self._load.reset()


class MlxWhisperSpeech(_MlxSpeech):
    """The ``mlx-whisper`` engine."""

    engine = package = "mlx-whisper"

    def _open(self, module: Any, folder: str) -> Any:
        return _mlx_whisper_open(module, folder)

    def _call(self, state: Any, pcm: bytes, language: str, vocabulary: Sequence[str] = ()) -> str:
        return _mlx_whisper_call(state, pcm, language)


class ParakeetSpeech(_MlxSpeech):
    """The ``parakeet-mlx`` engine."""

    engine = package = "parakeet-mlx"

    def _open(self, module: Any, folder: str) -> Any:
        return _parakeet_open(module, folder)

    def _call(self, state: Any, pcm: bytes, language: str, vocabulary: Sequence[str] = ()) -> str:
        return _parakeet_call(state, pcm, language)


class Qwen3AsrSpeech(_MlxSpeech):
    """Qwen3-ASR through ``mlx-audio``; the vocabulary goes to the model as hotwords."""

    engine = "qwen3-asr-0.6b"
    package = "mlx-audio"

    def _open(self, module: Any, folder: str) -> Any:
        return _qwen3_asr_open(module, folder)

    def _call(self, state: Any, pcm: bytes, language: str, vocabulary: Sequence[str] = ()) -> str:
        return _qwen3_asr_call(state, pcm, language, vocabulary)
