"""The speech engines of the local voice: which can run, and one cached instance of each for the process.

The speech-to-text engine and the ``say`` engine are cached for the whole process, so a wake (a new
backend for each wake) never reloads a model or restarts the speech helper. A change of voice or rate
makes a new ``say`` engine and keeps the speech-to-text engine. ``retain`` closes the engines that the
current settings no longer use.
"""

from __future__ import annotations

import importlib.util
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass

from jarvis.live.local_voice import tts_say
from jarvis.live.local_voice.base import SpeechToText, TextToSpeech
from jarvis.live.local_voice.stt_helper import HelperSpeech, helper_problem
from jarvis.live.local_voice.stt_mlx import PACKAGES, MlxWhisperSpeech, ParakeetSpeech, missing_model, model_folder
from jarvis.live.local_voice.stt_server import ServerSpeech
from jarvis.net_guard import check_local_url

log = logging.getLogger(__name__)

SPEECH_ENGINES = ("whisper-server", "mlx-whisper", "parakeet-mlx", "apple-speech")
DEFAULT_STT_URL = "http://127.0.0.1:8178/v1/audio/transcriptions"
MLX_DEFAULT_MODELS = {"mlx-whisper": "mlx-community/whisper-turbo", "parakeet-mlx": "mlx-community/parakeet-tdt-0.6b-v3"}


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


def _stt_problem(engine: str, setup: SpeechSetup, stt_model: str) -> str | None:
    if engine == "whisper-server":
        try:
            check_local_url(setup.stt_url, resolve=False)
        except ValueError as exc:
            return str(exc)
        return None
    if engine in MLX_DEFAULT_MODELS:
        module, pin = PACKAGES[engine]
        if not _installed(module):
            return f"the {engine} package is not installed: pip install {pin}"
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
    if setup.engine == "mlx-whisper":
        return MlxWhisperSpeech(_mlx_model(setup.engine, setup.stt_model))
    if setup.engine == "parakeet-mlx":
        return ParakeetSpeech(_mlx_model(setup.engine, setup.stt_model))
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
        tts = _tts_cache[tts_key] = tts_say.SaySpeech(setup.voice, setup.rate, program=tts_say.SAY_PROGRAM)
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
