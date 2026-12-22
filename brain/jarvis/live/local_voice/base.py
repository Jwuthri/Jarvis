"""Interfaces of the local voice: speech to text, text to speech, and the talk model."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from jarvis.claude_prices import Usage

IN_RATE = 16000  # Hz of the PCM16 mono mic audio the local voice takes; every speech-to-text engine gets this rate
OUT_RATE = 24000  # Hz of the PCM16 mono audio it speaks; heard_words (openai_codec) counts samples at 24 kHz


class SpeechError(Exception):
    """A speech engine failed; ``reason`` is one plain sentence, safe to show."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TalkError(Exception):
    """The talk model failed; ``reason`` is one plain sentence, safe to show.

    ``too_long`` is True when the server refused the prompt as longer than the model's context.
    """

    def __init__(self, reason: str, *, too_long: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.too_long = too_long


class LocalVoiceError(Exception):
    """The local voice cannot start; the message is the whole reason, in plain words."""


class SpeechToText(Protocol):
    engine: str  # one of engines.SPEECH_ENGINES
    load_timeout_s: float  # how long the first load may take

    async def load(self) -> None:
        """Make the engine ready (load a model, start a helper, check a server). Raises SpeechError.

        Idempotent and safe to call at the same time from two places: one load runs; a caller that is
        cancelled leaves it running, and the next call awaits the same load.
        """

    async def transcribe(self, pcm: bytes, *, language: str, vocabulary: Sequence[str]) -> str:
        """Text of one utterance of PCM16 LE mono at IN_RATE ("" when nothing was said). Cancellable. Raises SpeechError."""

    async def close(self) -> None: ...


class TextToSpeech(Protocol):
    engine: str  # "say"
    out_rate: int  # OUT_RATE

    async def load(self) -> None:
        """Check the engine can run. Idempotent. Raises SpeechError."""

    async def synthesize(self, text: str) -> bytes:
        """PCM16 LE mono at out_rate for one sentence. Cancelling it stops the work at once. Raises SpeechError."""

    async def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class TalkCall:
    name: str
    args: dict[str, Any]


@dataclass(frozen=True, slots=True)
class TalkReply:
    text: str  # the answer to speak, <think> blocks removed, stripped; "" when the model only calls tools
    calls: tuple[TalkCall, ...]
    finish: str  # "end_turn", "tool_use", "max_tokens" or "refusal"
    usage: Usage
    cost_usd: float | None  # 0.0 on this Mac; None when the model has no price


OnText = Callable[[str], None]


class TalkModel(Protocol):
    provider: str
    model: str

    async def check(self) -> None:
        """Fail fast when the model cannot be used (no server, no package, no key). Raises TalkError."""

    async def reply(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], on_text: OnText | None = None
    ) -> TalkReply:
        """One Chat Completions call. ``messages`` start with the system message; ``tools`` are
        {"type": "function", "function": {...}} entries. ``on_text`` gets the answer piece by piece while the
        model writes it, as it wrote it (<think> and <tool_call> blocks included). Cancellable. Raises TalkError."""
