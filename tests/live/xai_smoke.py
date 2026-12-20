"""xAI realtime smoke test through the real XaiRealtimeBackend. IT CALLS THE PAID xAI API.

Run it only on the machine that holds the xAI account, by hand; never in CI and never on a machine
that must not call model APIs. Usage, from the repository root:

    PYTHONPATH=brain:. python -m tests.live.xai_smoke --secret-source my_secrets:mint_xai_secret \
        [--model grok-voice-3.0] [--voice eve] [--seed 0]

``--secret-source`` names an async function of yours, ``module:function``, that returns a fresh
xAI realtime client secret (``POST https://api.grok.com/v1/realtime/client_secrets``). This script
and the adapter never read an API key.

Cost: about 2 to 3 minutes of session; at the documented $0.08 per minute (2026-12-19) under $0.30.

Each step answers assumptions listed in brain/jarvis/live/xai_codec.py:

1. connect: the session.update is accepted (flat function tools, ``transcription.model``
   ``grok-transcribe``, ``language_hint``).
2. typed turn: audio, a final model transcript and ResponseDone arrive; the keys of response.done
   are recorded (is there a ``usage``?).
3. tool call: the model calls ``get_secret_number``; the result goes out ``when_idle`` with a
   client-chosen id and the reply is spoken; whether conversation.item.added echoes the
   function_call_output is recorded.
4. cut: a long answer is cut at 1000 ms played; Transcript(cut=True) must arrive and no Error;
   then the model is asked what it last said, for a manual check that the unheard words are gone.
5. halt: interrupt(0, response=None) while an answer runs; no Error may follow.

Writes tests/live/results/jarvis-xai-smoke-baseline-s<seed>.json (or -model-<id>- / -voice-<id>-
when one differs from the default) and never overwrites an existing file.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import platform
import sys
import time
from pathlib import Path
from typing import Any

from jarvis.live import xai_codec as xc
from jarvis.live import xai_realtime as xr
from jarvis.live.base import (
    AudioOut,
    Error,
    Idle,
    LiveEvent,
    Ready,
    ResponseDone,
    SessionConfig,
    ToolCall,
    Transcript,
)

RESULTS = Path(__file__).parent / "results"
STEP_TIMEOUT_S = 30.0
TOOL = {
    "name": "get_secret_number",
    "description": "Returns today's secret number. Call it whenever the user asks for the secret number.",
    "parameters": {"type": "object", "properties": {}, "required": []},
}
SECRET_NUMBER = 4817


class TeeTransport:
    """Records the type of every event (and a few fields that answer assumptions), never audio or text."""

    def __init__(self, inner: xr.XaiRealtimeTransport, log: list[dict[str, Any]]) -> None:
        self._inner = inner
        self._log = log

    async def send(self, event: dict[str, Any]) -> None:
        self._log.append({"dir": "client", "type": event["type"]})
        await self._inner.send(event)

    async def recv(self) -> dict[str, Any]:
        event = await self._inner.recv()
        entry: dict[str, Any] = {"dir": "server", "type": event.get("type")}
        if event.get("type") == "response.done":
            entry["response_keys"] = sorted(event.get("response", {}))
            entry["status"] = event.get("response", {}).get("status")
        elif event.get("type") == "conversation.item.added":
            entry["item_type"] = (event.get("item") or {}).get("type")
        elif event.get("type") == "error":
            err = event.get("error") or {}
            entry["error"] = {k: xc.redact(str(v)) for k, v in err.items()}
        self._log.append(entry)
        return event

    async def close(self) -> None:
        await self._inner.close()


class Run:
    def __init__(self, backend: xr.XaiRealtimeBackend) -> None:
        self.backend = backend
        self.events: list[LiveEvent] = []
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        async for event in self.backend.events():
            self.events.append(event)

    async def until(self, predicate, start: int) -> None:
        async with asyncio.timeout(STEP_TIMEOUT_S):
            while not any(predicate(e) for e in self.events[start:]):
                await asyncio.sleep(0.01)

    def since(self, start: int, kind: type) -> list[Any]:
        return [e for e in self.events[start:] if isinstance(e, kind)]


def _load_secret_source(spec: str) -> xr.SecretSource:
    module_name, _, name = spec.partition(":")
    if not module_name or not name:
        raise SystemExit("--secret-source must be module:function")
    return getattr(importlib.import_module(module_name), name)


def _slug(args: argparse.Namespace) -> str:
    if args.model != xc.DEFAULT_MODEL:
        return f"jarvis-xai-smoke-model-{args.model}-s{args.seed}"
    if args.voice != xc.DEFAULT_VOICE:
        return f"jarvis-xai-smoke-voice-{args.voice}-s{args.seed}"
    return f"jarvis-xai-smoke-baseline-s{args.seed}"


async def main(args: argparse.Namespace) -> dict[str, Any]:
    raw: list[dict[str, Any]] = []
    source = _load_secret_source(args.secret_source)

    async def factory(model: str) -> TeeTransport:
        return TeeTransport(await xr.XaiRealtimeTransport.connect(model, source), raw)

    backend = xr.XaiRealtimeBackend(factory)
    cfg = SessionConfig(
        model=args.model,
        instructions="You are a terse voice assistant. Use the tool when asked for the secret number.",
        voice=args.voice,
        language="en-US",
        vocabulary=["Jarvis"],
        tools=[TOOL],
    )
    steps: dict[str, Any] = {}
    t0 = time.monotonic()
    await backend.connect(cfg)
    run = Run(backend)
    try:
        await run.until(lambda e: isinstance(e, Ready), 0)
        steps["connect_s"] = round(time.monotonic() - t0, 3)

        mark, sent = len(run.events), time.monotonic_ns() // 1000
        await backend.send_text("Say: the smoke test works.", "user")
        await run.until(lambda e: isinstance(e, ResponseDone), mark)
        first_audio = run.since(mark, AudioOut)[0]
        steps["typed_turn"] = {
            "first_audio_ms": round((first_audio.recv_t_us - sent) / 1000, 1),
            "final_model_transcripts": [t.text for t in run.since(mark, Transcript) if t.role == "model" and t.final],
        }

        await run.until(lambda e: isinstance(e, Idle), mark)
        mark = len(run.events)
        await backend.send_text("What is the secret number?", "user")
        await run.until(lambda e: isinstance(e, ToolCall), mark)
        call = run.since(mark, ToolCall)[0]
        await run.until(lambda e: isinstance(e, Idle), mark)
        # The calling response may have spoken a preamble; the reply to the result comes after this mark.
        mark = len(run.events)
        accepted = await backend.send_tool_result(call.call_id, call.name, {"secret_number": SECRET_NUMBER}, "when_idle")
        await run.until(lambda e: isinstance(e, ResponseDone), mark)
        steps["tool_call"] = {
            "name": call.name,
            "accepted": accepted,
            "reply": [t.text for t in run.since(mark, Transcript) if t.role == "model" and t.final],
        }

        await run.until(lambda e: isinstance(e, Idle), mark)
        mark = len(run.events)
        await backend.send_text("Count slowly from one to thirty, one number per sentence.", "user")
        await run.until(lambda e: isinstance(e, AudioOut), mark)
        number = run.since(mark, AudioOut)[0].response
        await asyncio.sleep(1.0)
        await backend.interrupt(1000, response=number)
        await run.until(lambda e: isinstance(e, Transcript) and e.cut, mark)
        await run.until(lambda e: isinstance(e, Idle), mark)
        cut = next(t for t in run.since(mark, Transcript) if t.cut)
        recall_mark = len(run.events)
        await backend.send_text("Repeat exactly the last words you said to me.", "user")
        await run.until(lambda e: isinstance(e, ResponseDone), recall_mark)
        steps["cut"] = {
            "kept_words": cut.text,
            "errors": [(e.code, e.message) for e in run.since(mark, Error)],
            "recall": [t.text for t in run.since(recall_mark, Transcript) if t.role == "model" and t.final],
        }

        await run.until(lambda e: isinstance(e, Idle), recall_mark)
        mark = len(run.events)
        await backend.send_text("Tell me a long story about a lighthouse.", "user")
        await run.until(lambda e: isinstance(e, AudioOut), mark)
        await backend.interrupt(0, response=None)
        await asyncio.sleep(3.0)
        steps["halt"] = {"errors": [(e.code, e.message) for e in run.since(mark, Error)]}
    finally:
        await backend.close()
        await asyncio.wait_for(run._reader, 5)

    return {
        "steps": steps,
        "unknown_types": dict(backend.decoder.unknown_types),
        "ignored_errors": dict(backend.decoder.ignored_errors),
        "errors": [(e.code, e.fatal, e.message) for e in run.events if isinstance(e, Error)],
        "output_echoed": any(e.get("item_type") == "function_call_output" for e in raw),
        "response_done_keys": sorted({k for e in raw if e["type"] == "response.done" for k in e["response_keys"]}),
        "server_event_types": sorted({e["type"] for e in raw if e["dir"] == "server"}),
        "raw_errors": [e["error"] for e in raw if e["type"] == "error"],
    }


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--secret-source", required=True, help="module:function of yours returning a client secret")
    parser.add_argument("--model", default=xc.DEFAULT_MODEL)
    parser.add_argument("--voice", default=xc.DEFAULT_VOICE)
    parser.add_argument("--seed", type=int, default=0, help="run label only: the provider takes no seed")
    args = parser.parse_args(argv)
    if args.model != xc.DEFAULT_MODEL and args.voice != xc.DEFAULT_VOICE:
        parser.error("change at most one of --model and --voice per run")
    return args


if __name__ == "__main__":
    arguments = _parse(sys.argv[1:])
    out = RESULTS / f"{_slug(arguments)}.json"
    if out.exists():
        raise SystemExit(f"{out} exists; results are never overwritten")
    result = asyncio.run(main(arguments))
    result["provenance"] = {"command": sys.argv, "python": platform.python_version(), "slug": _slug(arguments)}
    RESULTS.mkdir(exist_ok=True)
    out.write_text(json.dumps(result, indent=1) + "\n")
    print(f"wrote {out}")
