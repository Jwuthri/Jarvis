"""FakeBackend: a LiveBackend with no network, for tests and for running the brain without a provider.

Parrot mode (default): an energy VAD on the incoming mic audio finds an utterance (speech start, then
``silence_ms`` of silence ends it) and the backend speaks the captured audio back. Typed user text is
answered with a 600 ms 440 Hz tone. Audio is emitted in 20 ms chunks faster than real time, like real
providers. A response starts ``ttfa_ms`` after its input, so an ``interrupt(0, response=None)`` that
comes earlier meets the same race as with a real provider: the response does not exist yet, and the
backend discards it when it starts (``discarded`` counts those).

A response cut by ``interrupt(played_ms, response=n)`` is rewritten the way the OpenAI adapter does it:
the backend emits ``Transcript(cut=True)`` with the share of its words that ``played_ms`` covers ("" at
0 ms), unless the response had ended and was played in full.

In both modes images are accepted like a provider with ``video="images"`` (``max_fps`` 0.5 by
default) and only their sizes are recorded, and texts of every kind are recorded; only typed user
text is answered.

Script mode: a JSON file of timed steps, each emitting one LiveEvent. File format::

    {"steps": [
        {"at_ms": 0, "event": "Ready", "session_id": "fake-1"},
        {"at_ms": 50, "event": "AudioOut", "response": 1, "duration_ms": 200, "tone_hz": 440},
        {"at_ms": 60, "event": "ResponseDone", "response": 1},
        {"at_ms": 70, "event": "Error", "code": "connection_lost", "fatal": false, "message": "socket dropped"},
        {"at_ms": 900, "event": "Ready", "session_id": "fake-2"}
    ]}

``at_ms`` is the time after connect() and must not decrease from one step to the next. The other keys
are the event's fields. ``AudioOut`` takes ``duration_ms`` and an optional ``tone_hz`` (default 440;
0 gives silence) instead of raw PCM. ``ResponseDone.total_samples`` may be omitted, and is then the
number of samples the script emitted for that response. ``ToolCancel.ids`` is a list. A ``Transcript``
step may set ``"cut": true`` to reproduce an adapter's report of a cut reply, and a
``ToolResultRemoved`` step an adapter's removal of an unheard tool result. A ``Closed`` step ends the
event stream. After the last step the backend stays connected and silent until close().
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import struct
import sys
import time
from array import array
from collections import OrderedDict
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import MISSING, dataclass, fields
from pathlib import Path
from typing import Any

from jarvis.live.base import (
    AudioOut,
    BackendClosedError,
    Capabilities,
    Closed,
    Error,
    Idle,
    Interrupted,
    LiveEvent,
    Ready,
    ResponseDone,
    ResumeToken,
    SessionConfig,
    SpeechStarted,
    SpeechStopped,
    TextKind,
    ToolCall,
    ToolCancel,
    ToolResultRemoved,
    ToolScheduling,
    Transcript,
    Usage,
)

log = logging.getLogger(__name__)

CHUNK_MS = 20
TONE_HZ = 440.0
TONE_MS = 600
_TONE_AMPLITUDE = 8000
_SPOKEN_KEPT = 8  # parrot responses kept by number so a late interrupt can still cut one

_EVENT_TYPES: dict[str, type] = {
    cls.__name__: cls
    for cls in (
        Ready, AudioOut, ResponseDone, Transcript, SpeechStarted, SpeechStopped, Interrupted, Idle,
        ToolCall, ToolCancel, ToolResultRemoved, ResumeToken, Usage, Error, Closed,
    )
}


def now_us() -> int:
    return time.monotonic_ns() // 1000


def tone(rate: int, duration_ms: int, hz: float = TONE_HZ, amplitude: int = _TONE_AMPLITUDE) -> bytes:
    """PCM16 LE mono sine tone; hz 0 gives silence."""
    n = rate * duration_ms // 1000
    if hz == 0:
        return bytes(2 * n)
    step = 2 * math.pi * hz / rate
    return struct.pack(f"<{n}h", *(int(amplitude * math.sin(step * i)) for i in range(n)))


def rms(pcm: bytes) -> float:
    """Root mean square of PCM16 LE mono samples (0 for empty input)."""
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if not samples:
        return 0.0
    if sys.byteorder == "big":
        samples.byteswap()
    return math.sqrt(sum(s * s for s in samples) / len(samples))


@dataclass(frozen=True, slots=True)
class ScriptStep:
    at_ms: int
    event: str
    fields: Mapping[str, Any]


def _parse_step(index: int, raw: Any, previous_at_ms: int) -> ScriptStep:
    where = f"step {index}"
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: must be an object")
    at_ms = raw.get("at_ms")
    if isinstance(at_ms, bool) or not isinstance(at_ms, int) or at_ms < 0:
        raise ValueError(f"{where}: at_ms must be a non-negative integer")
    if at_ms < previous_at_ms:
        raise ValueError(f"{where}: at_ms {at_ms} is earlier than the previous step's {previous_at_ms}")
    name = raw.get("event")
    cls = _EVENT_TYPES.get(name) if isinstance(name, str) else None
    if cls is None:
        raise ValueError(f"{where}: event must be one of {sorted(_EVENT_TYPES)}, got {name!r}")
    values = {k: v for k, v in raw.items() if k not in ("at_ms", "event")}
    if cls is AudioOut:
        allowed, required = {"response", "duration_ms", "tone_hz"}, {"response", "duration_ms"}
        duration = values.get("duration_ms")
        if isinstance(duration, bool) or not isinstance(duration, int) or duration <= 0:
            raise ValueError(f"{where}: AudioOut duration_ms must be a positive integer")
        hz = values.get("tone_hz", TONE_HZ)
        if isinstance(hz, bool) or not isinstance(hz, (int, float)) or hz < 0:
            raise ValueError(f"{where}: AudioOut tone_hz must be a non-negative number")
    else:
        event_fields = [f for f in fields(cls) if f.name != "recv_t_us"]
        allowed = {f.name for f in event_fields}
        required = {f.name for f in event_fields if f.default is MISSING and f.default_factory is MISSING}
        if cls is ResponseDone:
            allowed, required = {"response", "total_samples"}, {"response"}
    unknown = set(values) - allowed
    missing = required - set(values)
    if unknown:
        raise ValueError(f"{where}: {name} has unknown fields {sorted(unknown)}")
    if missing:
        raise ValueError(f"{where}: {name} is missing fields {sorted(missing)}")
    if cls is ToolCancel:
        ids = values["ids"]
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ValueError(f"{where}: ToolCancel ids must be a list of strings")
    if cls is Transcript:
        try:
            Transcript(**values, recv_t_us=0)
        except ValueError as exc:
            raise ValueError(f"{where}: {exc}") from None
    return ScriptStep(at_ms=at_ms, event=name, fields=values)


def load_script(path: Path) -> list[ScriptStep]:
    """Read and check a fake-backend script file. Raises ValueError on any malformed step."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"fake script {path} is not valid JSON: {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("steps"), list):
        raise ValueError(f"fake script {path} must be an object with a 'steps' list")
    steps: list[ScriptStep] = []
    previous = 0
    for index, raw in enumerate(document["steps"]):
        step = _parse_step(index, raw, previous)
        steps.append(step)
        previous = step.at_ms
    return steps


class FakeBackend:
    """LiveBackend without a network. Records what the session sends, for tests to inspect."""

    def __init__(
        self,
        *,
        script: Sequence[ScriptStep] | None = None,
        rate: int = 24000,
        ttfa_ms: int = 400,
        pace: float = 4.0,
        speech_rms: float = 500.0,
        silence_ms: int = 500,
        max_fps: float = 0.5,
    ) -> None:
        if pace <= 0:
            raise ValueError(f"pace must be positive, got {pace}")
        if ttfa_ms < 0 or silence_ms <= 0:
            raise ValueError("ttfa_ms must be >= 0 and silence_ms > 0")
        self.caps = Capabilities(
            audio_in_rate=rate, audio_out_rate=rate, video="images", max_fps=max_fps,
            async_tools=False, resumption=False, max_connection_s=None, tested=True,
        )
        self.mode = "parrot" if script is None else "script"
        self._script = list(script) if script is not None else []
        self._ttfa_s = ttfa_ms / 1000
        self._pace = pace
        self._speech_rms = speech_rms
        self._silence_samples = rate * silence_ms // 1000
        self._chunk_samples = rate * CHUNK_MS // 1000

        # What the session sent, for tests.
        self.config: SessionConfig | None = None
        self.audio_in_bytes = 0
        self.texts: list[tuple[str, TextKind]] = []
        self.image_sizes: list[int] = []  # every image received, in order; the bytes are not kept
        self.images_held = 0  # images received since the last clear_images()
        self.image_clears = 0
        self.tool_results: list[tuple[str, str, dict[str, Any], ToolScheduling]] = []
        self.interrupts: list[tuple[int | None, int]] = []  # (response, played_ms) per interrupt() call
        self.discarded = 0  # parrot responses discarded when they started, after interrupt(0, None)

        self._queue: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self._state = "new"  # new -> connected -> closed
        self._closed_emitted = False
        self._last_response = 0
        self._tasks: set[asyncio.Task[None]] = set()
        self._responding: asyncio.Task[None] | None = None  # the newest response task; it awaits the older ones
        self._waiting = 0  # response tasks that have not started emitting yet
        self._discard_next = False
        self._emitting: asyncio.Task[None] | None = None  # the task emitting audio now
        self._emitting_response: int | None = None
        # Parrot responses by number: [transcript text, samples of the whole response, ended, cut].
        self._spoken: OrderedDict[int, list[Any]] = OrderedDict()
        # Parrot VAD state.
        self._in_speech = False
        self._utterance = bytearray()
        self._silent_run = 0

    @property
    def connected(self) -> bool:
        return self._state == "connected"

    @property
    def closed(self) -> bool:
        return self._state == "closed"

    async def connect(self, cfg: SessionConfig) -> None:
        if self._state != "new":
            raise RuntimeError(f"FakeBackend.connect called in state {self._state}; create a new backend instead")
        self.config = cfg
        self._state = "connected"
        if self.mode == "parrot":
            self._emit(Ready("fake-parrot", recv_t_us=now_us()))
        else:
            self._spawn(self._run_script())

    async def send_audio(self, pcm: bytes) -> None:
        self._require_connected("send_audio")
        self.audio_in_bytes += len(pcm)
        if self.mode == "parrot":
            self._vad(pcm)

    async def send_image(self, jpeg: bytes) -> bool:
        self._require_connected("send_image")
        self.image_sizes.append(len(jpeg))
        self.images_held += 1
        return True

    async def clear_images(self) -> None:
        self._require_connected("clear_images")
        self.image_clears += 1
        self.images_held = 0

    async def send_text(self, text: str, kind: TextKind) -> None:
        self._require_connected("send_text")
        self.texts.append((text, kind))
        if self.mode == "parrot" and kind == "user":
            self._discard_next = False  # new user input: the brain wants this response
            self._respond(tone(self.caps.audio_out_rate, TONE_MS), f"[parrot] a {TONE_MS} ms tone for: {text}")

    async def send_tool_result(
        self, call_id: str, name: str, result: dict[str, Any], scheduling: ToolScheduling
    ) -> bool:
        """Records the result; every call counts as open, so it is always taken."""
        self._require_connected("send_tool_result")
        self.tool_results.append((call_id, name, result, scheduling))
        return True

    def withdraw_tool_results(self) -> tuple[str, ...]:
        """Nothing to take back: every result is recorded the moment it arrives."""
        return ()

    async def interrupt(self, played_ms: int, *, response: int | None) -> None:
        """Parrot mode follows the LiveBackend contract; script mode only records the call.

        A number stops that response if it is still emitting and reports its heard words with a cut
        transcript. ``response=None`` stops the emitting response and marks the next response that has
        not started yet to be discarded when it starts.
        An utterance the VAD is still hearing is abandoned the way the OpenAI adapter does it: its
        audio is dropped and its turn ends afterwards with SpeechStopped, and the response the turn
        would start is discarded when it starts.
        """
        self._require_connected("interrupt")
        self.interrupts.append((response, played_ms))
        if self.mode != "parrot":
            return
        if response is None:
            if self._waiting:
                self._discard_next = True
            if self._emitting_response is not None:
                self._stop_emitting()
            if self._in_speech:
                self._end_abandoned_turn()
        else:
            if response == self._emitting_response:
                self._stop_emitting()
            self._cut(response, played_ms)

    def _cut(self, response: int, played_ms: int) -> None:
        spoken = self._spoken.get(response)
        if spoken is None or spoken[3]:
            return
        text, samples, ended, _ = spoken
        played = played_ms * self.caps.audio_out_rate // 1000
        if ended and played >= samples:
            return  # heard in full: nothing to rewrite
        spoken[3] = True
        words = text.split()
        heard = " ".join(words[: len(words) * min(played, samples) // samples])
        self._emit(Transcript("model", heard, True, response, cut=True, recv_t_us=now_us()))

    def _end_abandoned_turn(self) -> None:
        self._in_speech = False
        self._utterance = bytearray()
        self._silent_run = 0
        self._emit(SpeechStopped(recv_t_us=now_us()))
        self._discard_next = True
        self._respond(b"", "[parrot] abandoned turn")

    def _stop_emitting(self) -> None:
        assert self._emitting is not None and self._emitting_response is not None
        self._emitting.cancel()
        self._emit(Interrupted(self._emitting_response, recv_t_us=now_us()))
        self._emitting = None
        self._emitting_response = None
        if not self._waiting:
            self._emit(Idle(recv_t_us=now_us()))

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            event = await self._queue.get()
            yield event
            if isinstance(event, Closed):
                return

    async def close(self) -> None:
        if self._state == "closed":
            return
        was_connected = self._state == "connected"
        self._state = "closed"
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if was_connected and not self._closed_emitted:
            self._emit(Closed("closed by the brain", recv_t_us=now_us()))

    # Internals.

    def _require_connected(self, method: str) -> None:
        if self._state != "connected":
            raise BackendClosedError(f"FakeBackend.{method} called while {self._state}")

    def _emit(self, event: LiveEvent) -> None:
        self._queue.put_nowait(event)

    def _spawn(self, coro: Any) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _vad(self, pcm: bytes) -> None:
        voiced = rms(pcm) >= self._speech_rms
        samples = len(pcm) // 2
        if not self._in_speech:
            if voiced:
                self._in_speech = True
                self._utterance = bytearray(pcm)
                self._silent_run = 0
                self._discard_next = False  # new user input: whatever comes next answers it
                self._emit(SpeechStarted(recv_t_us=now_us()))
            return
        self._utterance += pcm
        self._silent_run = 0 if voiced else self._silent_run + samples
        if self._silent_run < self._silence_samples:
            return
        self._in_speech = False
        speech = bytes(self._utterance[: len(self._utterance) - 2 * self._silent_run])
        self._utterance = bytearray()
        seconds = len(speech) / 2 / self.caps.audio_in_rate
        self._emit(SpeechStopped(recv_t_us=now_us()))
        self._emit(Transcript("user", f"[parrot] {seconds:.2f} s of speech", True, recv_t_us=now_us()))
        self._respond(speech, f"[parrot] repeating {seconds:.2f} s of speech")

    def _respond(self, pcm: bytes, text: str) -> None:
        self._waiting += 1
        self._responding = self._spawn(self._speak(pcm, text, self._responding))

    async def _speak(self, pcm: bytes, text: str, previous: asyncio.Task[None] | None) -> None:
        try:
            if previous is not None and not previous.done():
                await asyncio.gather(previous, return_exceptions=True)
            await asyncio.sleep(self._ttfa_s)
        finally:
            self._waiting -= 1
        if self._discard_next:
            self._discard_next = False
            self.discarded += 1
            log.info("parrot response discarded as it started: interrupt(0, None) came before it")
            self._emit(Idle(recv_t_us=now_us()))
            return
        if not pcm:
            self._emit(Idle(recv_t_us=now_us()))
            return
        # The response number is taken at the first audio, so a response cut before it has no number.
        self._last_response += 1
        response = self._last_response
        self._emitting = asyncio.current_task()
        self._emitting_response = response
        self._spoken[response] = [text, len(pcm) // 2, False, False]
        while len(self._spoken) > _SPOKEN_KEPT:
            self._spoken.popitem(last=False)
        chunk_bytes = 2 * self._chunk_samples
        interval = CHUNK_MS / 1000 / self._pace
        loop = asyncio.get_running_loop()
        start = loop.time()
        total = 0
        for index, offset in enumerate(range(0, len(pcm), chunk_bytes)):
            chunk = pcm[offset : offset + chunk_bytes]
            delay = start + index * interval - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            total += len(chunk) // 2
            self._emit(AudioOut(chunk, response, recv_t_us=now_us()))
        self._emitting = None
        self._emitting_response = None
        self._spoken[response][2] = True
        if total:
            self._emit(Transcript("model", text, True, response, recv_t_us=now_us()))
            self._emit(ResponseDone(response, total, recv_t_us=now_us()))
        self._emit(Idle(recv_t_us=now_us()))

    async def _run_script(self) -> None:
        loop = asyncio.get_running_loop()
        start = loop.time()
        emitted: dict[int, int] = {}
        for step in self._script:
            delay = start + step.at_ms / 1000 - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            event = self._script_event(step, emitted)
            self._emit(event)
            if isinstance(event, Closed):
                self._closed_emitted = True
                # The send methods keep accepting input until close(), as an adapter whose socket
                # just dropped would until the session has seen Closed.
                return

    def _script_event(self, step: ScriptStep, emitted: dict[int, int]) -> LiveEvent:
        values = dict(step.fields)
        t = now_us()
        if step.event == "AudioOut":
            pcm = tone(self.caps.audio_out_rate, values["duration_ms"], values.get("tone_hz", TONE_HZ))
            emitted[values["response"]] = emitted.get(values["response"], 0) + len(pcm) // 2
            return AudioOut(pcm, values["response"], recv_t_us=t)
        if step.event == "ResponseDone":
            total = values.get("total_samples", emitted.get(values["response"], 0))
            return ResponseDone(values["response"], total, recv_t_us=t)
        if step.event == "ToolCancel":
            return ToolCancel(tuple(values["ids"]), recv_t_us=t)
        return _EVENT_TYPES[step.event](**values, recv_t_us=t)
