"""Fakes of the local voice's engines and talk model, a fake clock, and generated mic audio, for tests."""

from __future__ import annotations

import asyncio
import math
import random
import struct
from collections.abc import Sequence
from typing import Any

from jarvis.claude_prices import Usage
from jarvis.live.local_voice.base import IN_RATE, OUT_RATE, OnText, SpeechError, TalkCall, TalkError, TalkReply

TONE_HZ = 300.0


class FakeSpeechToText:
    """SpeechToText that returns queued texts in order ("" when none is queued) and records pcm lengths.

    ``fail_with`` makes the next transcription raise SpeechError with that reason, once. ``load_error``
    makes every load raise SpeechError with that reason.
    """

    engine = "fake"

    def __init__(
        self,
        texts: Sequence[str] = (),
        *,
        delay_s: float = 0.0,
        fail_with: str | None = None,
        load_delay_s: float = 0.0,
        load_timeout_s: float = 15.0,
        load_error: str | None = None,
    ) -> None:
        self.texts = list(texts)
        self.calls: list[int] = []
        self.delay_s = delay_s
        self.fail_with = fail_with
        self.load_delay_s = load_delay_s
        self.load_timeout_s = load_timeout_s
        self.load_error = load_error
        self.loads = 0
        self.languages: list[str] = []
        self.closed = False

    async def load(self) -> None:
        self.loads += 1
        await asyncio.sleep(self.load_delay_s)
        if self.load_error is not None:
            raise SpeechError(self.load_error)

    async def transcribe(self, pcm: bytes, *, language: str, vocabulary: Sequence[str]) -> str:
        self.calls.append(len(pcm))
        self.languages.append(language)
        await asyncio.sleep(self.delay_s)
        if self.fail_with is not None:
            reason, self.fail_with = self.fail_with, None
            raise SpeechError(reason)
        return self.texts.pop(0) if self.texts else ""

    async def close(self) -> None:
        self.closed = True


class FakeTextToSpeech:
    """TextToSpeech that returns 40 ms of tone per character (at least 200 ms) and records each sentence.

    ``fail_on`` makes the synthesis with that 0-based call number raise SpeechError. ``cancelled``
    counts syntheses that were cancelled.
    """

    engine = "say"
    out_rate = OUT_RATE

    def __init__(self, *, delay_s: float = 0.0, fail_on: int | None = None) -> None:
        self.texts: list[str] = []
        self.delay_s = delay_s
        self.cancelled = 0
        self.fail_on = fail_on
        self.loads = 0
        self.closed = False

    async def load(self) -> None:
        self.loads += 1

    async def synthesize(self, text: str) -> bytes:
        number = len(self.texts)
        self.texts.append(text)
        try:
            await asyncio.sleep(self.delay_s)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        if number == self.fail_on:
            raise SpeechError("say failed: the fake voice broke")
        return tone(OUT_RATE, max(200, 40 * len(text)), dbfs=-20.0)

    async def close(self) -> None:
        self.closed = True


class StreamingTextToSpeech(FakeTextToSpeech):
    """FakeTextToSpeech with ``stream``: each sentence in three parts, ``delay_s`` apart.

    ``made`` lists the sentences whose stream ended; ``cancelled`` counts streams stopped part way.
    """

    def __init__(self, *, delay_s: float = 0.0) -> None:
        super().__init__(delay_s=delay_s)
        self.made: list[str] = []

    async def stream(self, text: str) -> Any:
        self.texts.append(text)
        pcm = tone(OUT_RATE, max(200, 40 * len(text)), dbfs=-20.0)
        third = len(pcm) // 6 * 2
        try:
            for start in (0, third, 2 * third):
                yield pcm[start : start + third if start < 2 * third else len(pcm)]
                await asyncio.sleep(self.delay_s)
        except (asyncio.CancelledError, GeneratorExit):
            self.cancelled += 1
            raise
        self.made.append(text)


def samples_of(text: str) -> int:
    """The number of samples FakeTextToSpeech returns for ``text``."""
    return OUT_RATE * max(200, 40 * len(text)) // 1000


class FakeTalk:
    """TalkModel that returns queued TalkReply objects or raises queued TalkErrors, in order.

    With nothing queued it answers "I heard you.". ``requests`` holds each call's messages and tools.
    ``gate``, when set, holds every call until it is set; ``delay_s`` delays every call.
    """

    provider = "local"
    model = "fake-talk"

    def __init__(self, replies: Sequence[TalkReply | TalkError] = (), *, delay_s: float = 0.0) -> None:
        self.replies: list[TalkReply | TalkError] = list(replies)
        self.requests: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
        self.delay_s = delay_s
        self.gate: asyncio.Event | None = None
        self.check_error: str | None = None
        self.checks = 0
        self.cancelled = 0
        self.written: list[str] = []  # handed to on_text one by one before the next answer
        self.finish: asyncio.Event | None = None  # when set, holds that answer after the last piece

    async def check(self) -> None:
        self.checks += 1
        if self.check_error is not None:
            raise TalkError(self.check_error)

    async def reply(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], on_text: OnText | None = None
    ) -> TalkReply:
        self.requests.append((messages, tools))
        try:
            if self.gate is not None:
                await self.gate.wait()
            await asyncio.sleep(self.delay_s)
            written, self.written = self.written, []
            for piece in written:
                assert on_text is not None
                on_text(piece)
                await asyncio.sleep(0)
            if written and self.finish is not None:
                await self.finish.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        answer = self.replies.pop(0) if self.replies else talk_reply("I heard you.")
        if isinstance(answer, TalkError):
            raise answer
        return answer


class FakeClock:
    """A clock that moves only when told to: ``clock()`` reads it and ``sleep`` waits until it has moved enough."""

    def __init__(self, now: float = 0.0) -> None:
        self.now = now
        self._sleepers: list[tuple[float, asyncio.Future[None]]] = []

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds
        waiting = []
        for deadline, future in self._sleepers:
            if deadline <= self.now + 1e-9:
                if not future.done():
                    future.set_result(None)
            else:
                waiting.append((deadline, future))
        self._sleepers = waiting

    async def sleep(self, seconds: float) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._sleepers.append((self.now + seconds, future))
        await future

    def sleepers(self) -> int:
        return sum(1 for _, future in self._sleepers if not future.done())


def _amplitude(dbfs: float) -> float:
    return 32768.0 * 10 ** (dbfs / 20.0)


def tone(rate: int, ms: int, *, dbfs: float = -20.0, hz: float = TONE_HZ) -> bytes:
    """A sine tone of PCM16 LE mono whose level is ``dbfs``."""
    n = rate * ms // 1000
    peak = _amplitude(dbfs) * math.sqrt(2.0)
    step = 2 * math.pi * hz / rate
    return struct.pack(f"<{n}h", *(round(peak * math.sin(step * i)) for i in range(n)))


def speech(ms: int, rate: int = IN_RATE, dbfs: float = -20.0) -> bytes:
    """A 300 Hz tone at ``dbfs``: what the detector takes for a voice."""
    return tone(rate, ms, dbfs=dbfs)


def noise(ms: int, dbfs: float, rate: int = IN_RATE, seed: int = 0) -> bytes:
    """White noise whose level is ``dbfs``."""
    generator = random.Random(seed)
    n = rate * ms // 1000
    raw = [generator.gauss(0.0, 1.0) for _ in range(n)]
    scale = _amplitude(dbfs) / math.sqrt(sum(x * x for x in raw) / n) if n else 0.0
    return struct.pack(f"<{n}h", *(max(-32768, min(32767, round(x * scale))) for x in raw))


def silence(ms: int, rate: int = IN_RATE) -> bytes:
    return bytes(2 * (rate * ms // 1000))


def talk_reply(
    text: str = "", calls: Sequence[tuple[str, dict[str, Any]]] = (), *, finish: str = "end_turn", cost_usd: float | None = 0.0
) -> TalkReply:
    return TalkReply(
        text=text,
        calls=tuple(TalkCall(name, dict(args)) for name, args in calls),
        finish=finish,
        usage=Usage(input_tokens=10, output_tokens=5),
        cost_usd=cost_usd,
    )
