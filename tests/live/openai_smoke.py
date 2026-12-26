"""OpenAI Realtime smoke test through the real OpenAIRealtimeBackend. It calls the paid OpenAI API.

Usage, from the repository root (the interpreter must have the openai package, which finds its own
credentials; this script never reads or prints a key):

    PYTHONPATH=brain:. python -m tests.live.openai_smoke \
        [--model gpt-realtime-2.1] [--trials 20] [--barge-trials 20 | --skip-barge] [--seed 0] \
        [--turn-detection server_vad|semantic_vad] [--vad-silence-ms N] [--vad-eagerness low|medium|high|auto] \
        [--transcription-model gpt-live-transcribe]

Latency trials: a fresh connect per trial; tests/live/fixtures/math_24k.wav (trailing silence
trimmed by tests/live/audio.read_pcm) streamed in real time as 20 ms chunks like the web client,
then silence, so server VAD decides when the turn ended. Measured: end of speech (last speech chunk
sent) -> first AudioOut at the brain.

Barge-in trials: the model is told to answer in at least six sentences; once its audio starts,
the brain waits a seeded random 0.3-1.0 s and streams the question again over it. Measured: speech
onset -> SpeechStarted, and speech onset -> Interrupted (the server's own cancel). Then
backend.interrupt(played_ms, response=<that response>) runs as the session's flush path would, with played_ms = wall time
since the first AudioOut (real-time playback assumed).

Writes tests/live/results/<slug>.json. The slug names the one setting that differs from the default:
jarvis-openai-smoke-<variable>-<value>-s<seed>, for example jarvis-openai-smoke-vad-silence-ms-300-s0 or
jarvis-openai-smoke-turn-detection-semantic-vad-s0, and jarvis-openai-smoke-baseline-s<seed> when none
does. At most one setting may differ per run. A run with a non-default trial count or --skip-barge
adds that to the slug before -s<seed> (for example jarvis-openai-smoke-baseline-skip-barge-s0). An
existing result file is never overwritten: the run exits before its first trial. Each trial set also
stores the summed Usage token counts.
"""

from __future__ import annotations

import argparse
import array
import asyncio
import hashlib
import importlib.metadata
import json
import math
import platform
import random
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jarvis.live.base import (
    AudioOut,
    Closed,
    Error,
    Idle,
    Interrupted,
    LiveEvent,
    Ready,
    ResponseDone,
    SessionConfig,
    SpeechStarted,
    SpeechStopped,
    Transcript,
    Usage,
)
from jarvis.config import turn_detection_from_flags
from jarvis.live.openai_codec import DEFAULT_TRANSCRIPTION_MODEL, EAGERNESS_LEVELS, TURN_DETECTION_TYPES, TurnDetection
from jarvis.live.openai_realtime import BackendClosedError, OpenAIRealtimeBackend

from tests.live.audio import chunks, read_pcm, silence

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "tests" / "live" / "fixtures" / "math_24k.wav"
RESULTS = REPO / "tests" / "live" / "results"
ADAPTER_FILES = ("brain/jarvis/live/openai_codec.py", "brain/jarvis/live/openai_realtime.py")
RATE = 24000
CHUNK_MS = 20
SPEECH_THRESHOLD = 500  # same amplitude threshold read_pcm uses for trimming
TURN_TIMEOUT_S = 20.0
LATENCY_INSTRUCTIONS = "You are a terse voice assistant. Answer in one short sentence."
BARGE_INSTRUCTIONS = "You are a voice assistant. Answer in at least six full sentences."
VOICE = "marin"
DEFAULT_MODEL = "gpt-realtime-2.1"
# Targets, in ms: end of speech -> first audio, and speech onset -> interrupted.
LATENCY_P50, LATENCY_P95 = 1300, 2000
BARGE_IN_P50, BARGE_IN_P95 = 600, 900
DEFAULT_TRIALS = 20


def now_us() -> int:
    return time.monotonic_ns() // 1000


class Mic:
    """An open microphone: one 20 ms chunk every 20 ms on an absolute schedule, silence unless speech is queued."""

    def __init__(self, backend: OpenAIRealtimeBackend) -> None:
        self.backend = backend
        self.queue: list[bytes] = []
        self.speech_started_us: int | None = None  # when the first chunk of the queued speech was sent
        self.speech_ended_us: int | None = None  # when the last chunk of the queued speech was sent
        self._first_pending = False
        self._task: asyncio.Task[None] | None = None

    def say(self, pcm: bytes) -> None:
        self.queue.extend(chunks(pcm, RATE, CHUNK_MS))
        self.speech_started_us = self.speech_ended_us = None
        self._first_pending = True

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        pad = silence(RATE, CHUNK_MS)
        due = time.monotonic()
        while True:
            speech = bool(self.queue)
            try:
                await self.backend.send_audio(self.queue.pop(0) if speech else pad)
            except BackendClosedError:
                return  # the session ended; the collector holds the Closed event and its reason
            if speech:
                sent = now_us()
                if self._first_pending:
                    self.speech_started_us, self._first_pending = sent, False
                if not self.queue:
                    self.speech_ended_us = sent
            due += CHUNK_MS / 1000
            await asyncio.sleep(max(0.0, due - time.monotonic()))


@dataclass
class Collector:
    """Every event of one session, with helpers to wait for the next one of a type."""

    events: list[LiveEvent] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    async def run(self, backend: OpenAIRealtimeBackend) -> None:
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

    def errors(self) -> list[str]:
        return [f"{e.code} (fatal={e.fatal}): {e.message}" for e in self.events if isinstance(e, Error)]

    def final_text(self, role: str) -> str:
        return " ".join(e.text for e in self.events if isinstance(e, Transcript) and e.role == role and e.final)

    def usage(self) -> list[Usage]:
        return [e for e in self.events if isinstance(e, Usage)]


@dataclass(frozen=True)
class Setup:
    """What every trial's backend is configured with."""

    model: str
    turn_detection: TurnDetection
    transcription_model: str


def add_usage(totals: dict[str, Any], events: list[Usage]) -> None:
    """Sum Usage events into {"usage_events": n, "tokens_by_modality": {...}}."""
    totals["usage_events"] += len(events)
    for event in events:
        merge_counts(totals["tokens_by_modality"], event.tokens_by_modality)


def new_usage() -> dict[str, Any]:
    return {"usage_events": 0, "tokens_by_modality": {}}


async def open_session(
    setup: Setup, instructions: str
) -> tuple[OpenAIRealtimeBackend, Collector, asyncio.Task[None], float]:
    backend = OpenAIRealtimeBackend(turn_detection=setup.turn_detection, transcription_model=setup.transcription_model)
    cfg = SessionConfig(model=setup.model, instructions=instructions, voice=VOICE, language="en-US")
    t0 = time.perf_counter()
    await backend.connect(cfg)
    connect_ms = round((time.perf_counter() - t0) * 1000, 1)  # includes minting the client secret
    collector = Collector()
    reader = asyncio.create_task(collector.run(backend))
    await collector.wait(Ready)
    return backend, collector, reader, connect_ms


async def end_session(backend: OpenAIRealtimeBackend, mic: Mic, reader: asyncio.Task[None]) -> None:
    await mic.stop()
    await backend.close()
    await asyncio.wait_for(reader, 5)


def merge_counts(into: dict[str, int], counts: dict[str, int]) -> None:
    for key, value in counts.items():
        into[key] = into.get(key, 0) + value


async def latency_trial(setup: Setup, pcm: bytes, totals: dict[str, Any], usage: dict[str, Any]) -> dict[str, Any]:
    backend, col, reader, connect_ms = await open_session(setup, LATENCY_INSTRUCTIONS)
    mic = Mic(backend)
    trial: dict[str, Any] = {"connect_ms": connect_ms, "first_audio_ms": None, "vad_stop_ms": None}
    try:
        mic.say(pcm)
        mic.start()
        mark = len(col.events)
        _, audio = await col.wait(AudioOut, mark)
        if mic.speech_ended_us is None:
            raise RuntimeError("audio arrived before the question was fully sent")
        trial["first_audio_ms"] = round((audio.recv_t_us - mic.speech_ended_us) / 1000, 1)
        stops = [e for e in col.events[mark:] if isinstance(e, SpeechStopped)]
        if stops:
            trial["vad_stop_ms"] = round((stops[0].recv_t_us - mic.speech_ended_us) / 1000, 1)
        await col.wait(Idle, mark)
    except (TimeoutError, RuntimeError) as exc:
        trial["failure"] = f"{type(exc).__name__}: {exc}"
    finally:
        await end_session(backend, mic, reader)
    trial["user_text"] = col.final_text("user")
    trial["model_text"] = col.final_text("model")
    trial["errors"] = col.errors()
    add_usage(usage, col.usage())
    merge_counts(totals["unknown_types"], backend.decoder.unknown_types)
    merge_counts(totals["ignored_errors"], backend.decoder.ignored_errors)
    return trial


async def barge_trial(
    setup: Setup, pcm: bytes, lead_ms: float, delay_s: float, totals: dict[str, Any], usage: dict[str, Any]
) -> dict[str, Any]:
    backend, col, reader, connect_ms = await open_session(setup, BARGE_INSTRUCTIONS)
    mic = Mic(backend)
    trial: dict[str, Any] = {"connect_ms": connect_ms, "barge_delay_s": delay_s}
    try:
        mic.say(pcm)
        mic.start()
        _, first = await col.wait(AudioOut, len(col.events))
        await asyncio.sleep(delay_s)
        mark = len(col.events)
        finished_before = any(isinstance(e, ResponseDone) and e.response == first.response for e in col.events)
        trial["finished_before_barge"] = finished_before
        mic.say(pcm)
        _, started = await col.wait(SpeechStarted, mark)
        if mic.speech_started_us is None:
            raise RuntimeError("SpeechStarted arrived before the barge-in speech was sent")
        onset_us = mic.speech_started_us + int(lead_ms * 1000)
        trial["speech_started_ms"] = round((started.recv_t_us - onset_us) / 1000, 1)
        if not finished_before:
            _, interrupted = await col.wait(Interrupted, mark, timeout=5)
            trial["interrupted_ms"] = round((interrupted.recv_t_us - onset_us) / 1000, 1)
        played_ms = (now_us() - first.recv_t_us) // 1000
        trial["played_ms"] = played_ms
        await backend.interrupt(played_ms, response=first.response)
        await col.wait(Idle, mark)
    except (TimeoutError, RuntimeError) as exc:
        trial["failure"] = f"{type(exc).__name__}: {exc}"
    finally:
        await end_session(backend, mic, reader)
    trial["errors"] = col.errors()
    add_usage(usage, col.usage())
    merge_counts(totals["unknown_types"], backend.decoder.unknown_types)
    merge_counts(totals["ignored_errors"], backend.decoder.ignored_errors)
    return trial


def summary(values: list[float]) -> dict[str, Any]:
    """p50 and two p95s: interpolated (statistics.quantiles, inclusive) and nearest-rank.

    With n=20 they differ by how the worst two trials are weighed (2041.8 vs 1905.2 ms).
    """
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    interpolated = statistics.quantiles(ordered, n=20, method="inclusive")[18] if len(ordered) > 1 else ordered[0]
    nearest_rank = ordered[math.ceil(0.95 * len(ordered)) - 1]
    return {
        "n": len(ordered),
        "p50": round(statistics.median(ordered), 1),
        "p95_interpolated": round(interpolated, 1),
        "p95_nearest_rank": round(nearest_rank, 1),
        "min": round(ordered[0], 1),
        "max": round(ordered[-1], 1),
    }


def by_first_audio(trials: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Latency trials ranked by first-audio time, slowest last; failed trials (no first audio) at the end."""
    ranked = sorted(
        range(len(trials)),
        key=lambda i: (trials[i]["first_audio_ms"] is None, trials[i]["first_audio_ms"] or 0.0),
    )
    keys = ("first_audio_ms", "vad_stop_ms", "connect_ms")
    return [{"trial": i, **{k: trials[i].get(k) for k in keys}} for i in ranked]


def run_slug(
    seed: int, *, model: str, turn_detection: str | None, vad_silence_ms: int | None, vad_eagerness: str | None,
    transcription_model: str | None, trials: int = DEFAULT_TRIALS, barge_trials: int = DEFAULT_TRIALS,
) -> str:
    """jarvis-openai-smoke-<variable>-<value>[<scope>]-s<seed>, or -baseline- when every setting is the default.

    --vad-eagerness implies --turn-detection semantic_vad, so the pair counts as one variable.
    Raises ValueError when more than one setting differs from the default. A run with fewer or more
    trials than the default, or without barge-in, names that in <scope> (-trials-N, -barge-trials-N,
    -skip-barge), so it never shares a file name with a full run of the same setting.
    """
    scope = "" if trials == DEFAULT_TRIALS else f"-trials-{trials}"
    if barge_trials == 0:
        scope += "-skip-barge"
    elif barge_trials != DEFAULT_TRIALS:
        scope += f"-barge-trials-{barge_trials}"
    variables = [
        ("model", model if model != DEFAULT_MODEL else None),
        ("transcription-model", transcription_model if transcription_model != DEFAULT_TRANSCRIPTION_MODEL else None),
        ("turn-detection", turn_detection if vad_eagerness is None and turn_detection != "server_vad" else None),
        ("vad-silence-ms", vad_silence_ms),
        ("vad-eagerness", vad_eagerness),
    ]
    changed = [(name, str(value)) for name, value in variables if value is not None]
    if len(changed) > 1:
        raise ValueError(f"one setting per run, got {', '.join(name for name, _ in changed)}")
    if not changed:
        return f"jarvis-openai-smoke-baseline{scope}-s{seed}"
    name, value = changed[0]
    return f"jarvis-openai-smoke-{name}-{value.lower().replace('_', '-')}{scope}-s{seed}"


def new_result_path(slug: str, results: Path = RESULTS) -> Path:
    """Where the run's result goes. Exits before any trial runs if a result of that name exists."""
    path = results / f"{slug}.json"
    if path.exists():
        raise SystemExit(f"{path} already exists; results are never overwritten. Move it away or change --seed.")
    return path


def values(trials: list[dict[str, Any]], key: str) -> list[float]:
    return [t[key] for t in trials if t.get(key) is not None]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def speech_lead_ms(pcm: bytes) -> float:
    samples = array.array("h", pcm)
    first = next(i for i, x in enumerate(samples) if abs(x) > SPEECH_THRESHOLD)
    return round(first * 1000 / RATE, 2)


def verdict(name: str, stats: dict[str, Any], p50_max: float, p95_max: float) -> str:
    if not stats.get("n"):
        return f"{name}: no data"
    p95 = stats["p95_interpolated"]
    ok = stats["p50"] <= p50_max and p95 <= p95_max
    return (
        f"{name}: p50 {stats['p50']} ms (max {p50_max}), p95 interpolated {p95} ms (max {p95_max}; "
        f"nearest-rank {stats['p95_nearest_rank']} ms), min {stats['min']}, max {stats['max']}, "
        f"n={stats['n']} -> {'PASS' if ok else 'FAIL'} (judged on the interpolated p95)"
    )


def parse_args(argv: list[str] | None = None) -> tuple[argparse.Namespace, Setup, str]:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--trials", type=int, default=DEFAULT_TRIALS)
    parser.add_argument("--barge-trials", type=int, default=DEFAULT_TRIALS)
    parser.add_argument("--skip-barge", action="store_true", help="run no barge-in trials")
    parser.add_argument("--seed", type=int, default=0, help="seeds the barge-in delays")
    # Keep the recorded baseline comparable when the app's turn-taking default changes.
    parser.add_argument("--turn-detection", choices=TURN_DETECTION_TYPES, default="server_vad", help="default server_vad")
    parser.add_argument("--vad-silence-ms", type=int, help="server_vad silence that ends a turn (default: the provider's)")
    parser.add_argument("--vad-eagerness", choices=EAGERNESS_LEVELS, help="semantic_vad eagerness (default: the provider's)")
    parser.add_argument("--transcription-model", help=f"default {DEFAULT_TRANSCRIPTION_MODEL}")
    args = parser.parse_args(argv)
    if args.skip_barge:
        args.barge_trials = 0
    try:
        turn_detection = turn_detection_from_flags(args.turn_detection, args.vad_silence_ms, args.vad_eagerness)
        slug = run_slug(
            args.seed, model=args.model, turn_detection=args.turn_detection, vad_silence_ms=args.vad_silence_ms,
            vad_eagerness=args.vad_eagerness, transcription_model=args.transcription_model,
            trials=args.trials, barge_trials=args.barge_trials,
        )
    except ValueError as exc:
        parser.error(str(exc))
    setup = Setup(args.model, turn_detection, args.transcription_model or DEFAULT_TRANSCRIPTION_MODEL)
    return args, setup, slug


async def main() -> None:
    args, setup, slug = parse_args()
    path = new_result_path(slug)
    rng = random.Random(args.seed)
    pcm, rate = read_pcm(FIXTURE)
    if rate != RATE:
        raise SystemExit(f"{FIXTURE} is {rate} Hz, expected {RATE}")
    lead_ms = speech_lead_ms(pcm)
    totals: dict[str, Any] = {"unknown_types": {}, "ignored_errors": {}}
    latency_usage, barge_usage = new_usage(), new_usage()
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")

    latency = []
    for i in range(args.trials):
        trial = await latency_trial(setup, pcm, totals, latency_usage)
        latency.append(trial)
        print(
            f"latency {i}: connect {trial['connect_ms']} ms, first audio {trial['first_audio_ms']} ms, "
            f"vad stop {trial['vad_stop_ms']} ms, errors {trial['errors']} {trial.get('failure', '')}"
        )
        await asyncio.sleep(1)

    barge = []
    for i in range(args.barge_trials):
        trial = await barge_trial(setup, pcm, lead_ms, round(rng.uniform(0.3, 1.0), 3), totals, barge_usage)
        barge.append(trial)
        print(
            f"barge {i}: speech_started {trial.get('speech_started_ms')} ms, "
            f"interrupted {trial.get('interrupted_ms')} ms, "
            f"finished before {trial.get('finished_before_barge')}, errors {trial['errors']} {trial.get('failure', '')}"
        )
        await asyncio.sleep(1)

    ranked = by_first_audio(latency)
    result = {
        "slug": slug,
        "started": started,
        "finished": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "config": {
            "model": setup.model,
            "trials": args.trials,
            "barge_trials": args.barge_trials,
            "skip_barge": args.skip_barge,
            "seed": args.seed,
            "chunk_ms": CHUNK_MS,
            "fixture": str(FIXTURE.relative_to(REPO)),
            "fixture_sha256": sha256(FIXTURE),
            "speech_lead_ms": lead_ms,
            "voice": VOICE,
            "turn_detection": setup.turn_detection.to_json(),
            "transcription_model": setup.transcription_model,
            "latency_instructions": LATENCY_INSTRUCTIONS,
            "barge_instructions": BARGE_INSTRUCTIONS,
        },
        "versions": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "openai": importlib.metadata.version("openai"),
            "adapter_sha256": {name: sha256(REPO / name) for name in ADAPTER_FILES},
        },
        "latency": {
            "first_audio_ms": summary(values(latency, "first_audio_ms")),
            "vad_stop_ms": summary(values(latency, "vad_stop_ms")),
            "connect_ms": summary(values(latency, "connect_ms")),
            "usage": latency_usage,
            "trials_by_first_audio": ranked,
            "trials": latency,
        },
        "barge_in": {
            "speech_started_ms": summary(values(barge, "speech_started_ms")),
            "interrupted_ms": summary(values(barge, "interrupted_ms")),
            "finished_before_barge": sum(bool(t.get("finished_before_barge")) for t in barge),
            "usage": barge_usage,
            "trials": barge,
        },
        "unknown_types": totals["unknown_types"],
        "ignored_errors": totals["ignored_errors"],
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    text = json.dumps(result, indent=2) + "\n"
    try:
        with path.open("x") as f:
            f.write(text)
    except FileExistsError:
        print(text)
        raise SystemExit(f"{path} appeared while the trials ran; it was kept and the result above was not saved")

    print("latency trials by first audio (trial: first audio / vad stop ms):")
    for row in ranked:
        print(f"  {row['trial']}: {row['first_audio_ms']} / {row['vad_stop_ms']}")
    print(verdict("end of speech -> first audio", result["latency"]["first_audio_ms"], LATENCY_P50, LATENCY_P95))
    print(verdict("speech onset -> Interrupted", result["barge_in"]["interrupted_ms"], BARGE_IN_P50, BARGE_IN_P95))
    print(f"speech onset -> SpeechStarted: {result['barge_in']['speech_started_ms']}")
    print(f"usage: latency {latency_usage}; barge-in {barge_usage}")
    print(f"unknown event types: {totals['unknown_types']}; ignored errors: {totals['ignored_errors']}")
    print(f"saved {path}")


if __name__ == "__main__":
    asyncio.run(main())
