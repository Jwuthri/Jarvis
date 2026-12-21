"""The speech engines of the local voice: which can run, and one cached instance of each for the process.

The speech-to-text engine and the ``say`` engine are cached for the whole process, so a wake (a new
backend for each wake) never reloads a model or restarts the speech helper. A change of voice or rate
makes a new text-to-speech engine and keeps the speech-to-text engine. ``retain`` closes the engines that
the current settings no longer use.

Speech-to-text ids: the four model ids first (``qwen3-asr-0.6b`` is the default), then the engine ids of
older settings files, which keep working as before (``mlx-whisper`` and ``parakeet-mlx`` run the same
packages with their old default models). Voices: ``qwen3-tts:<speaker>``, ``kokoro:<voice>``, or a ``say``
voice. ``SPEECH_MODELS`` and ``TTS_MODELS`` describe the downloadable models for Settings.
"""

from __future__ import annotations

import importlib.util
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass

from jarvis.live.local_voice import tts_mlx, tts_say
from jarvis.live.local_voice.base import SpeechToText, TextToSpeech
from jarvis.live.local_voice.stt_helper import HelperSpeech, helper_problem
from jarvis.live.local_voice.stt_mlx import (
    PACKAGES,
    MlxWhisperSpeech,
    ParakeetSpeech,
    Qwen3AsrSpeech,
    missing_model,
    model_folder,
)
from jarvis.live.local_voice.stt_server import ServerSpeech
from jarvis.net_guard import check_local_url

log = logging.getLogger(__name__)

SPEECH_ENGINES = (
    "qwen3-asr-0.6b",
    "parakeet-tdt-0.6b-v3",
    "whisper-small",
    "whisper-large-v3-turbo",
    "whisper-server",
    "mlx-whisper",
    "parakeet-mlx",
    "apple-speech",
)
DEFAULT_STT_URL = "http://127.0.0.1:8178/v1/audio/transcriptions"
_MLX_STT = {  # id -> (package, default model, engine class)
    "qwen3-asr-0.6b": ("mlx-audio", "mlx-community/Qwen3-ASR-0.6B-8bit", Qwen3AsrSpeech),
    "parakeet-tdt-0.6b-v3": ("parakeet-mlx", "mlx-community/parakeet-tdt-0.6b-v3", ParakeetSpeech),
    "whisper-small": ("mlx-whisper", "mlx-community/whisper-small-mlx", MlxWhisperSpeech),
    "whisper-large-v3-turbo": ("mlx-whisper", "mlx-community/whisper-large-v3-turbo", MlxWhisperSpeech),
    "mlx-whisper": ("mlx-whisper", "mlx-community/whisper-turbo", MlxWhisperSpeech),
    "parakeet-mlx": ("parakeet-mlx", "mlx-community/parakeet-tdt-0.6b-v3", ParakeetSpeech),
}
MLX_DEFAULT_MODELS = {engine: model for engine, (_, model, _) in _MLX_STT.items()}


@dataclass(frozen=True, slots=True)
class SpeechModel:
    """A model Settings can offer: ``installed`` is read from this Mac at each access (no import)."""

    id: str  # a SPEECH_ENGINES id, or a voice prefix ("qwen3-tts", "kokoro", "say")
    label: str
    repo: str  # "" = nothing to download
    size_mb: int  # the download, approximate
    languages: str
    package: str  # a key of stt_mlx.PACKAGES; "" = built in

    @property
    def installed(self) -> bool:
        if self.package and not _installed(PACKAGES[self.package][0]):
            return False
        return not self.repo or model_folder(self.repo) is not None


SPEECH_MODELS = (
    SpeechModel("qwen3-asr-0.6b", "Qwen3-ASR 0.6B", "mlx-community/Qwen3-ASR-0.6B-8bit", 1010, "30 languages and 22 Chinese dialects", "mlx-audio"),
    SpeechModel("parakeet-tdt-0.6b-v3", "Parakeet TDT 0.6B v3", "mlx-community/parakeet-tdt-0.6b-v3", 2510, "25 European languages", "parakeet-mlx"),
    SpeechModel("whisper-small", "Whisper small", "mlx-community/whisper-small-mlx", 481, "99 languages", "mlx-whisper"),
    SpeechModel("whisper-large-v3-turbo", "Whisper large-v3-turbo", "mlx-community/whisper-large-v3-turbo", 1610, "99 languages", "mlx-whisper"),
)
TTS_MODELS = (
    SpeechModel(tts_mlx.QWEN3_TTS, "Qwen3-TTS 0.6B", tts_mlx.REPOS[tts_mlx.QWEN3_TTS], 1973, "10 languages", "mlx-audio"),
    SpeechModel(tts_mlx.KOKORO, "Kokoro-82M", tts_mlx.REPOS[tts_mlx.KOKORO], 389, "8 languages", "mlx-audio"),
    SpeechModel("say", "macOS voices", "", 0, "every system voice", ""),
)
DEFAULT_VOICE = tts_mlx.DEFAULT_VOICES[tts_mlx.QWEN3_TTS]


@dataclass(frozen=True, slots=True)
class SpeechSetup:
    engine: str  # one of SPEECH_ENGINES
    stt_url: str
    stt_model: str  # "" = the engine's default
    helper: str  # "" = none
    language: str  # BCP-47
    voice: str  # "default" or a say voice
    rate: int  # 0 or 90..360


SttKey = tuple[str, str, str, str, str]
TtsKey = tuple[str, int]
_stt_cache: dict[SttKey, SpeechToText] = {}
_tts_cache: dict[TtsKey, TextToSpeech] = {}


def _stt_key(setup: SpeechSetup) -> SttKey:
    return (setup.engine, setup.stt_url, setup.stt_model, setup.helper, setup.language)


def _tts_key(setup: SpeechSetup) -> TtsKey:
    return (setup.voice, setup.rate)


def _installed(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ModuleNotFoundError, ValueError):  # a dotted name without its parent, or a module without a spec
        return False


def _mlx_model(engine: str, stt_model: str) -> str:
    return stt_model or MLX_DEFAULT_MODELS[engine]


def _package_problem(package: str) -> str | None:
    module, pin = PACKAGES[package]
    return None if _installed(module) else f"the {package} package is not installed: pip install {pin}"


def _stt_problem(engine: str, setup: SpeechSetup, stt_model: str) -> str | None:
    if engine == "whisper-server":
        try:
            check_local_url(setup.stt_url, resolve=False)
        except ValueError as exc:
            return str(exc)
        return None
    if engine in _MLX_STT:
        problem = _package_problem(_MLX_STT[engine][0])
        if problem is not None:
            return problem
        model = _mlx_model(engine, stt_model)
        return missing_model(model) if model_folder(model) is None else None
    if engine == "apple-speech":
        return helper_problem(setup.helper)
    return f"the speech engine {engine} is not one of {', '.join(SPEECH_ENGINES)}"


def readiness(setup: SpeechSetup, *, say_voices: Sequence[str]) -> str | None:
    """The first reason the local voice cannot run with ``setup``, or None. Cheap: no optional package
    is imported and nothing is sent anywhere."""
    problem = _stt_problem(setup.engine, setup, setup.stt_model)
    if problem is not None:
        return problem
    mlx_voice = tts_mlx.split_voice(setup.voice)
    if mlx_voice is not None:
        problem = _package_problem("mlx-audio")
        repo = tts_mlx.REPOS[mlx_voice[0]]
        return problem or (missing_model(repo) if model_folder(repo) is None else None)
    program = tts_say.SAY_PROGRAM
    if not (os.path.isfile(program) and os.access(program, os.X_OK)):
        return "the say program is not on this computer (it comes with macOS)"
    if say_voices and setup.voice != tts_say.DEFAULT_VOICE and setup.voice not in say_voices:
        return (
            f"the voice {setup.voice} is not installed on this Mac: "
            "add it in System Settings > Accessibility > Spoken Content"
        )
    return None


def engine_readiness(setup: SpeechSetup) -> tuple[tuple[str, str | None], ...]:
    """(engine, reason or None) for every speech-to-text engine, for the catalogue. The setup's model
    applies to its own engine only; the others are checked with their default model."""
    return tuple(
        (engine, _stt_problem(engine, setup, setup.stt_model if engine == setup.engine else ""))
        for engine in SPEECH_ENGINES
    )


def _new_stt(setup: SpeechSetup) -> SpeechToText:
    if setup.engine == "whisper-server":
        return ServerSpeech(setup.stt_url, setup.stt_model)
    if setup.engine in _MLX_STT:
        return _MLX_STT[setup.engine][2](_mlx_model(setup.engine, setup.stt_model), setup.engine)
    if setup.engine == "apple-speech":
        return HelperSpeech(setup.helper, setup.language)
    raise ValueError(f"unknown speech engine {setup.engine!r}")


def speech_engines(setup: SpeechSetup) -> tuple[SpeechToText, TextToSpeech]:
    """The cached engines for ``setup``, made on first use. Nothing is loaded here: the backend loads at connect."""
    stt_key, tts_key = _stt_key(setup), _tts_key(setup)
    stt = _stt_cache.get(stt_key)
    if stt is None:
        stt = _stt_cache[stt_key] = _new_stt(setup)
    tts = _tts_cache.get(tts_key)
    if tts is None:
        tts = _tts_cache[tts_key] = (
            tts_mlx.MlxAudioSpeech(setup.voice, setup.rate)
            if tts_mlx.split_voice(setup.voice) is not None
            else tts_say.SaySpeech(setup.voice, setup.rate, program=tts_say.SAY_PROGRAM)
        )
    return stt, tts


async def retain(setup: SpeechSetup | None) -> None:
    """Close every cached engine that ``setup`` does not use (every engine when it is None)."""
    stt_keep = None if setup is None else _stt_key(setup)
    tts_keep = None if setup is None else _tts_key(setup)
    closing: list[SpeechToText | TextToSpeech] = []
    for key in [key for key in _stt_cache if key != stt_keep]:
        closing.append(_stt_cache.pop(key))
    for key in [key for key in _tts_cache if key != tts_keep]:
        closing.append(_tts_cache.pop(key))
    for engine in closing:
        try:
            await engine.close()
        except Exception as exc:
            log.warning("closing the speech engine %s failed (%s)", engine.engine, type(exc).__name__)
