"""look_closely vision smoke test through the real ClaudeVision. It calls the paid Anthropic API.

Usage, from the repository root (the interpreter must have the anthropic package, which finds its
own credentials; this script never reads or prints a key):

    PYTHONPATH=brain:. python -m tests.live.look_smoke IMAGE "QUESTION" [--model claude-haiku-5-5] [--n 5]

IMAGE is a PNG or JPEG file, sent as it is: the web client scales snapshots to a long edge of at most
3072 px and switches to JPEG 0.9 above 4 MB, so give it an image already in that form to measure what
the brain would send. Each of the --n trials makes one Messages call with the same prompt, token cap
and timeout as the brain, and prints the answer, the latency (call start to answer, wall clock) and
the token usage. A last line gives the latency p50 and max and the summed usage as JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

from jarvis.tools.look import DEFAULT_LOOK_MODEL, ClaudeVision, VisionError, cap_answer
from jarvis.tools.snapshot import media_type_of


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="look_smoke", description="Ask the look_closely vision model about one image.")
    parser.add_argument("image", type=Path, help="PNG or JPEG file")
    parser.add_argument("question", help="what to read or check, as the voice model would ask")
    parser.add_argument("--model", default=DEFAULT_LOOK_MODEL, help=f"Claude model (default {DEFAULT_LOOK_MODEL})")
    parser.add_argument("--n", type=int, default=1, help="number of calls (default 1)")
    args = parser.parse_args(argv)
    if args.n < 1:
        parser.error("--n must be at least 1")
    if not args.image.is_file():
        parser.error(f"{args.image} is not a file")
    return args


async def run(args: argparse.Namespace) -> int:
    data = args.image.read_bytes()
    media_type = media_type_of(data)
    if media_type is None:
        print(f"{args.image} is neither PNG nor JPEG", file=sys.stderr)
        return 2
    print(f"image {args.image.name}: {len(data)} bytes, {media_type}; model {args.model}; {args.n} call(s)")
    vision = ClaudeVision(args.model)
    latencies: list[float] = []
    totals: dict[str, int] = {}
    failures = 0
    for trial in range(1, args.n + 1):
        start = time.perf_counter()
        try:
            reply = await vision.reply(data, media_type, args.question)
        except VisionError as exc:
            failures += 1
            print(f"[{trial}] error after {time.perf_counter() - start:.2f} s: {exc}")
            continue
        latency = time.perf_counter() - start
        latencies.append(latency)
        for key, value in reply.usage.items():
            totals[key] = totals.get(key, 0) + value
        answer = cap_answer(reply.text)
        cut = " (cut to 1200 characters)" if answer != reply.text else ""
        print(f"[{trial}] {latency:.2f} s, stop {reply.stop_reason}, usage {json.dumps(reply.usage)}{cut}")
        print(f"    {answer}")
    summary = {
        "model": args.model,
        "calls": args.n,
        "failures": failures,
        "latency_s_p50": round(statistics.median(latencies), 3) if latencies else None,
        "latency_s_max": round(max(latencies), 3) if latencies else None,
        "usage_total": totals,
    }
    print(json.dumps(summary))
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(parse_args(sys.argv[1:] if argv is None else argv)))


if __name__ == "__main__":
    sys.exit(main())
