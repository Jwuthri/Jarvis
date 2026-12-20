"""Gemini Live smoke test through the real GeminiLiveBackend. USER'S MACHINE ONLY: it calls the paid Gemini API.

Never run on a machine that must not call model APIs. It needs ``google-genai==3.9.0`` and the
user's own credentials, which the SDK finds by itself (``GEMINI_API_KEY`` or ``GOOGLE_API_KEY`` for
the Developer API; application default credentials with ``GOOGLE_CLOUD_PROJECT`` and
``GOOGLE_CLOUD_LOCATION`` for ``--platform vertex``). This script never reads or prints a key.

Usage, from the repository root:

    PYTHONPATH=brain:. python -m tests.live.gemini_smoke --i-will-pay \
        [--model gemini-live-1] [--platform developer|vertex] [--trials 10] [--seed 0]

Checks, each against an assumption of brain/jarvis/live/gemini_codec.py (A1-A10) or gemini_live.py (A11):

1. latency (D2): tests/live/fixtures/math_16k.wav streamed in real time as 20 ms chunks, then
   silence; end of speech -> first AudioOut. Records whether voiceActivity arrived (A1), the
   transcripts (A2), ResponseDone/Idle order (A3), usage per turn (A5), resumption handles.
2. barge-in (D3): a long answer, the question spoken again over it after a seeded 0.5-1.5 s; speech
   onset -> SpeechStarted and -> Interrupted, then interrupt(played_ms) as the session would, and a
   typed "What was the last thing you told me?" whose answer shows whether the note held (A7).
3. context: a "context" line, then 6 s of silence; passes if no audio starts (A4).
4. tools: a ``get_code`` tool answered "when_idle" (the code should be spoken) and, in a second
   session, "silent" (nothing should be spoken by itself).
5. resumption: a fact typed, the connection closed under the adapter, the fact asked for after the
   reconnect; records whether context_lost or context_rewound was reported, and whether a
   resumable handle followed the turn (handle_stale_before_drop False). Every result also records
   call_turns_expired (A12) and the errors, so a refused setup shows its close code (A13).

Writes tests/live/results/jarvis-gemini-smoke-<variable>-<value>-s<seed>.json (baseline:
jarvis-gemini-smoke-baseline-s<seed>); an existing file is never overwritten.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import json
import random
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jarvis.live import gemini_codec as codec
from jarvis.live.base import (
    AudioOut,
    Closed,
    Error,
    Interrupted,
    LiveEvent,
    Ready,
    ResponseDone,
    ResumeToken,
    SessionConfig,
    SpeechStarted,
    SpeechStopped,
    ToolCall,
    Transcript,
    Usage,
)
from jarvis.live.gemini_live import SDK_REQUIREMENT, BackendClosedError, GeminiLiveBackend

from tests.live.audio import chunks, read_pcm, silence

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "tests" / "live" / "fixtures"
RESULTS = REPO / "tests" / "live" / "results"
RATE = codec.IN_RATE
CHUNK_MS = 20
TURN_TIMEOUT_S = 20.0
VOICE = codec.DEFAULT_VOICE  # the voice the brain's config gives Gemini
TERSE = "You are a terse voice assistant. Answer in one short sentence."
LONG = "You are a voice assistant. Answer in at least six full sentences."
TOOL = {
    "name": "get_code",
    "description": "Returns the current access code. Call it when the user asks for the code.",
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}
CODE = "4729"


def now_us() -> int:
    return time.monotonic_ns() // 1000


class Mic:
    """An open microphone: one 20 ms chunk every 20 ms, silence unless speech is queued."""

    def __init__(self, backend: GeminiLiveBackend) -> None:
        self.backend = backend
        self.queue: list[bytes] = []
        self.speech_started_us: int | None = None
        self.speech_ended_us: int | None = None
        self._first = False
        self._task: asyncio.Task[None] | None = None

    def say(self, pcm: bytes) -> None:
        self.queue.extend(chunks(pcm, RATE, CHUNK_MS))
        self.speech_started_us = self.speech_ended_us = None
        self._first = True

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self) -> None:
        pad = silence(RATE, CHUNK_MS)
        due = time.monotonic()
        while True:
            speech = bool(self.queue)
            try:
                await self.backend.send_audio(self.queue.pop(0) if speech else pad)
            except BackendClosedError:
                return
            if speech:
                sent = now_us()
                if self._first:
                    self.speech_started_us, self._first = sent, False
                if not self.queue:
                    self.speech_ended_us = sent
            due += CHUNK_MS / 1000
            await asyncio.sleep(max(0.0, due - time.monotonic()))


@dataclass
class Collector:
    events: list[LiveEvent] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    async def run(self, backend: GeminiLiveBackend) -> None:
        async for event in backend.events():
            self.events.append(event)
            self.changed.set()

    async def wait(self, kind: type, after: int = 0, timeout: float = TURN_TIMEOUT_S) -> tuple[int, Any]:
        async with asyncio.timeout(timeout):
            while True:
                for i in range(after, len(self.events)):
                    if isinstance(self.events[i], kind):
                        return i, self.events[i]
                    if isinstance(self.events[i], Closed):
                        raise RuntimeError(f"session closed: {self.events[i].reason}")
                self.changed.clear()
                await self.changed.wait()

    def texts(self, role: str, after: int = 0) -> list[str]:
        return [e.text for e in self.events[after:] if isinstance(e, Transcript) and e.role == role and e.final]

    def outline(self, after: int = 0) -> list[str]:
        """Event names in order, consecutive AudioOut collapsed, for the A3 check."""
        names: list[str] = []
        for event in self.events[after:]:
            name = type(event).__name__
            if not (name == "AudioOut" and names and names[-1] == "AudioOut"):
                names.append(name)
        return names


@dataclass
class Live:
    backend: GeminiLiveBackend
    col: Collector
    reader: asyncio.Task[None]
    mic: Mic
    connect_ms: float

    async def end(self) -> dict[str, Any]:
        await self.mic.stop()
        await self.backend.close()
        await asyncio.wait_for(self.reader, 5)
        d = self.backend.decoder
        return {
            "voice_activity_seen": d.voice_activity_seen,
            "call_turns_expired": d.call_turns_expired,  # A12: > 0 means a call-only turn got no turnComplete
            "unknown_fields": dict(d.unknown_fields),
            "ignored_fields": dict(d.ignored_fields),
            "usage": [{"tokens": e.tokens_by_modality, "context": e.context_tokens} for e in self.col.events if isinstance(e, Usage)],
            "resume_tokens": sum(isinstance(e, ResumeToken) for e in self.col.events),
            "errors": [f"{e.code} (fatal={e.fatal}): {e.message}" for e in self.col.events if isinstance(e, Error)],
        }


async def open_live(args: argparse.Namespace, instructions: str, tools: list[dict[str, Any]] | None = None) -> Live:
    backend = GeminiLiveBackend(model=args.model, platform=args.platform)
    cfg = SessionConfig(model=args.model, instructions=instructions, voice=VOICE, language="en-US", tools=tools or [])
    t0 = time.perf_counter()
    await backend.connect(cfg)
    connect_ms = round((time.perf_counter() - t0) * 1000, 1)
    col = Collector()
    reader = asyncio.create_task(col.run(backend))
    await col.wait(Ready)
    mic = Mic(backend)
    mic.start()
    return Live(backend, col, reader, mic, connect_ms)


async def latency_trial(args: argparse.Namespace, pcm: bytes) -> dict[str, Any]:
    live = await open_live(args, TERSE)
    trial: dict[str, Any] = {"connect_ms": live.connect_ms}
    try:
        mark = len(live.col.events)
        live.mic.say(pcm)
        _, audio = await live.col.wait(AudioOut, mark)
        assert live.mic.speech_ended_us is not None, "audio arrived before the question was fully sent"
        trial["first_audio_ms"] = round((audio.recv_t_us - live.mic.speech_ended_us) / 1000, 1)
        stops = [e for e in live.col.events[mark:] if isinstance(e, SpeechStopped)]
        trial["vad_stop_ms"] = round((stops[0].recv_t_us - live.mic.speech_ended_us) / 1000, 1) if stops else None
        await live.col.wait(ResponseDone, mark)
        await asyncio.sleep(2.0)  # trailing transcripts, usage and handles
        trial["outline"] = live.col.outline(mark)
        trial["user_text"] = live.col.texts("user", mark)
        trial["model_text"] = live.col.texts("model", mark)
    except (TimeoutError, RuntimeError, AssertionError) as exc:
        trial["failure"] = f"{type(exc).__name__}: {exc}"
    trial.update(await live.end())
    return trial


async def barge_trial(args: argparse.Namespace, pcm: bytes, delay_s: float) -> dict[str, Any]:
    live = await open_live(args, LONG)
    trial: dict[str, Any] = {"delay_s": delay_s}
    try:
        live.mic.say(pcm)
        _, first = await live.col.wait(AudioOut, len(live.col.events))
        first_us = first.recv_t_us
        await asyncio.sleep(delay_s)
        mark = len(live.col.events)
        trial["finished_before_barge"] = any(isinstance(e, ResponseDone) and e.response == first.response for e in live.col.events)
        live.mic.say(pcm)
        _, started = await live.col.wait(SpeechStarted, mark)
        assert live.mic.speech_started_us is not None
        trial["speech_started_ms"] = round((started.recv_t_us - live.mic.speech_started_us) / 1000, 1)
        interrupted = [e for e in live.col.events[mark:] if isinstance(e, Interrupted)]
        trial["interrupted_ms"] = round((interrupted[0].recv_t_us - live.mic.speech_started_us) / 1000, 1) if interrupted else None
        played_ms = (started.recv_t_us - first_us) // 1000  # real-time playback assumed, as the session's estimate
        await live.backend.interrupt(played_ms, response=first.response)
        cut = [e.text for e in live.col.events if isinstance(e, Transcript) and e.cut]
        trial["heard_words"] = cut[0] if cut else None
        trial["full_text_so_far"] = " ".join(e.text for e in live.col.events if isinstance(e, Transcript) and e.role == "model" and e.response == first.response)[-400:]
        await asyncio.sleep(6.0)  # the answer to the barged-in question
        mark = len(live.col.events)
        await live.backend.send_text("What was the last thing you told me, word for word?", "user")
        await live.col.wait(ResponseDone, mark)
        await asyncio.sleep(2.0)
        trial["recall_answer"] = live.col.texts("model", mark)
    except (TimeoutError, RuntimeError, AssertionError) as exc:
        trial["failure"] = f"{type(exc).__name__}: {exc}"
    trial.update(await live.end())
    return trial


async def context_check(args: argparse.Namespace) -> dict[str, Any]:
    live = await open_live(args, TERSE)
    await asyncio.sleep(1.0)
    mark = len(live.col.events)
    await live.backend.send_text("[brain note] The user has started sharing a window. Do not answer this note.", "context")
    await asyncio.sleep(6.0)
    result = {"audio_started": any(isinstance(e, AudioOut) for e in live.col.events[mark:]), "outline": live.col.outline(mark)}
    result.update(await live.end())
    return result


async def tool_check(args: argparse.Namespace, scheduling: str) -> dict[str, Any]:
    live = await open_live(args, TERSE + " Use your tools when asked.", [TOOL])
    result: dict[str, Any] = {"scheduling": scheduling}
    try:
        mark = len(live.col.events)
        await live.backend.send_text("What is the access code?", "user")
        _, call = await live.col.wait(ToolCall, mark)
        await asyncio.sleep(1.0)
        after = len(live.col.events)
        accepted = await live.backend.send_tool_result(call.call_id, call.name, {"code": CODE}, scheduling)  # type: ignore[arg-type]
        await asyncio.sleep(8.0)
        spoken = " ".join(live.col.texts("model", after))
        result.update({"accepted": accepted, "spoken_after_result": spoken, "code_spoken": CODE in spoken.replace(" ", "").replace("-", "")})
    except (TimeoutError, RuntimeError) as exc:
        result["failure"] = f"{type(exc).__name__}: {exc}"
    result.update(await live.end())
    return result


async def resumption_check(args: argparse.Namespace) -> dict[str, Any]:
    live = await open_live(args, TERSE)
    result: dict[str, Any] = {}
    try:
        mark = len(live.col.events)
        await live.backend.send_text("Remember this: my locker number is 318. Just say okay.", "user")
        await live.col.wait(ResponseDone, mark)
        await asyncio.sleep(3.0)  # a resumable handle after the turn
        result["handle_before_drop"] = live.backend.decoder.resume_handle is not None
        result["handle_stale_before_drop"] = live.backend.decoder.handle_stale  # True: a resumable update did not follow the turn
        mark = len(live.col.events)
        transport = live.backend._transport  # the drop is simulated by closing the adapter's own connection
        assert transport is not None
        dropped_us = now_us()
        await transport.close()
        _, ready = await live.col.wait(Ready, mark, timeout=30)
        result["reconnect_ms"] = round((ready.recv_t_us - dropped_us) / 1000, 1)  # includes the first 0.5 s retry delay
        result["context_lost"] = any(isinstance(e, Error) and e.code == "context_lost" for e in live.col.events[mark:])
        result["context_rewound"] = any(isinstance(e, Error) and e.code == "context_rewound" for e in live.col.events[mark:])
        mark = len(live.col.events)
        await live.backend.send_text("What is my locker number?", "user")
        await live.col.wait(ResponseDone, mark)
        await asyncio.sleep(2.0)
        answer = " ".join(live.col.texts("model", mark))
        result.update({"answer": answer, "recalled": "318" in answer.replace(" ", "")})
    except (TimeoutError, RuntimeError, AssertionError) as exc:
        result["failure"] = f"{type(exc).__name__}: {exc}"
    result.update(await live.end())
    return result


def summary(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    return {
        "n": len(values),
        "p50": round(statistics.median(ordered), 1),
        "p95": round(ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))], 1),
        "min": ordered[0],
        "max": ordered[-1],
    }


def slug(args: argparse.Namespace) -> str:
    changed = [(name, value) for name, value in (("model", args.model), ("platform", args.platform)) if value != DEFAULTS[name]]
    if len(changed) > 1:
        raise SystemExit("change at most one setting per run, so the slug names it")
    base = "baseline" if not changed else f"{changed[0][0]}-{changed[0][1]}".replace(".", "-")
    return f"jarvis-gemini-smoke-{base}-s{args.seed}"


DEFAULTS = {"model": codec.DEFAULT_MODEL, "platform": "developer"}


async def main(args: argparse.Namespace) -> None:
    installed = importlib.metadata.version("google-genai")
    if f"google-genai=={installed}" != SDK_REQUIREMENT:
        raise SystemExit(f"google-genai {installed} is installed; this adapter was written for {SDK_REQUIREMENT}")
    name = slug(args)
    path = RESULTS / f"{name}.json"
    if path.exists():
        raise SystemExit(f"{path} exists; results are never overwritten")
    rng = random.Random(args.seed)
    math_pcm, rate = read_pcm(FIXTURES / "math_16k.wav")
    question_pcm, question_rate = read_pcm(FIXTURES / "question_16k.wav")
    assert rate == question_rate == RATE, "fixtures must be 16 kHz"
    latency = [await latency_trial(args, math_pcm) for _ in range(args.trials)]
    barge = [await barge_trial(args, question_pcm, round(rng.uniform(0.5, 1.5), 2)) for _ in range(args.trials)]
    report = {
        "slug": name,
        "model": args.model,
        "platform": args.platform,
        "seed": args.seed,
        "trials": args.trials,
        "sdk": installed,
        "python": sys.version.split()[0],
        "latency": {"first_audio_ms": summary([t["first_audio_ms"] for t in latency if "first_audio_ms" in t]), "trials": latency},
        "barge_in": {
            "speech_started_ms": summary([t["speech_started_ms"] for t in barge if "speech_started_ms" in t]),
            "interrupted_ms": summary([t["interrupted_ms"] for t in barge if t.get("interrupted_ms") is not None]),
            "trials": barge,
        },
        "context": await context_check(args),
        "tool_when_idle": await tool_check(args, "when_idle"),
        "tool_silent": await tool_check(args, "silent"),
        "resumption": await resumption_check(args),
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1) + "\n")
    print(f"wrote {path}")


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--i-will-pay", action="store_true", required=True, help="confirms this run calls the paid Gemini API")
    parser.add_argument("--model", default=DEFAULTS["model"], choices=sorted(codec.MODELS))
    parser.add_argument("--platform", default=DEFAULTS["platform"], choices=("developer", "vertex"))
    parser.add_argument("--trials", type=int, default=10)
    parser.add_argument("--seed", type=int, default=0)
    return parser.parse_args(argv)


if __name__ == "__main__":
    asyncio.run(main(parse(sys.argv[1:])))
