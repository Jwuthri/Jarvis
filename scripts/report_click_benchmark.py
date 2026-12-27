"""Summarize the paired live click results without contacting providers or opening apps."""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
from statistics import median

if __package__:
    from .click_trial import check_result, extra_activations
else:
    from click_trial import check_result, extra_activations

DEFAULT = Path(__file__).resolve().parents[1] / "docs" / "100-command-trials.csv"
Row = dict[str, str]


def load_pairs(path: Path) -> list[tuple[Row, Row]]:
    trials: dict[int, dict[str, Row]] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            number, build = int(row["command"]), row["build"]
            pair = trials.setdefault(number, {})
            if build not in {"before", "after"} or build in pair:
                raise ValueError(f"Unexpected or duplicate build for command {number}")
            pair[build] = row
    pairs = []
    for number, pair in sorted(trials.items()):
        if len(pair) != 2:
            raise ValueError(f"Missing trial for command {number}")
        a, b = pair["before"], pair["after"]
        if any(a[k] != b[k] for k in ("app", "input", "prompt", "expected")):
            raise ValueError(f"Mismatched command {number}")
        if "settled" in a:
            if json.loads(a["state_before"]) != json.loads(b["state_before"]):
                raise ValueError(f"Different initial states for command {number}")
            for row in (a, b):
                check_result(row)
        pairs.append((a, b))
    return pairs


def report(pairs: list[tuple[Row, Row]]) -> None:
    print(f"{len(pairs)} pairs, before -> after")
    for field in ("correct_change", "correct_ack", "clean", "repeat_request", "route_calls",
                  "decision_calls", "vision"):
        known = [(a, b) for a, b in pairs if a[field] and b[field]]
        if known:
            before, after = (sum(int(row[field]) for row in group) for group in zip(*known))
            print(f"{field:20} {before:4} -> {after:4}  n={len(known)}")
    if pairs and "settled" in pairs[0][0]:
        for name, group in zip(("before", "after"), zip(*pairs)):
            hits = [r for r in group if r["correct_change"] == "1"]
            flagged = {r["command"]: extra_activations(r) for r in hits if extra_activations(r)}
            print(f"{name:6} actions without extra activations {len(hits) - len(flagged)}/{len(group)}"
                  f"  additional toggles on successful trials {flagged}")
    # Compare the same control requests, including the time spent on a failed native
    # attempt before a successful fallback. Do not overweight retries or long sequences.
    captures = [(a, b) for a, b in pairs if a.get("capture_ms") and b.get("capture_ms")]
    if captures:
        for build, group in zip(("before", "after"), zip(*captures)):
            first = [int(row["capture_ms"].split("|")[0]) for row in group]
            slow = sum(max(map(int, row["capture_ms"].split("|"))) >= 2000 for row in group)
            print(f"{build:6} n={len(first)}  median first capture {median(first):.1f} ms"
                  f"  commands with a capture >= 2 s {slow}")
            if all(row.get("capture_attempts") for row in group):
                attempts = sum(int(row["capture_attempts"]) for row in group)
                fallbacks = sum(int(row["fallback_attempts"]) for row in group)
                print(f"       system tool fallback on {fallbacks}/{attempts} capture attempts")
    fields = ["first_call_ms", "change_ms", "first_result_ms", "first_audio_after_result_ms", "reply_ms", "correct_reply_ms"]
    if pairs and "settled" in pairs[0][0]:
        fields.extend(["no_extra_change_ms", "no_extra_correct_reply_ms"])
    for field in fields:
        if field.startswith("no_extra_"):
            outcome, timing = ("correct_ack", "reply_ms") if field.endswith("reply_ms") else ("correct_change", "change_ms")
            times = [(int(a[timing]), int(b[timing])) for a, b in pairs
                     if a[outcome] == b[outcome] == "1" and a[timing] and b[timing]
                     and not extra_activations(a) and not extra_activations(b)]
        elif field == "correct_reply_ms":
            times = [(int(a["reply_ms"]), int(b["reply_ms"])) for a, b in pairs
                     if a["correct_ack"] == b["correct_ack"] == "1"]
        else:
            times = [(int(a[field]), int(b[field])) for a, b in pairs if a[field] and b[field]]
        if not times:
            continue
        n = len(times)
        before, after = (sorted(group) for group in zip(*times))
        p95 = math.ceil(n * 0.95) - 1
        print(f"{field:28} n={n:3}  median {median(before):7.1f} -> {median(after):7.1f}"
              f"  p95 {before[p95]:5} -> {after[p95]:5}  faster in {sum(b < a for a, b in times)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, nargs="?", default=DEFAULT)
    parser.add_argument("--strict", action="store_true", help="Require all 100 original commands and recorded reset checks")
    parser.add_argument("--app")
    parser.add_argument("--input", choices=("speech", "text"))
    parser.add_argument("--kind", help="Limit results to one type of command, e.g. ambiguous or sequence")
    args = parser.parse_args()
    pairs = load_pairs(args.csv)
    if args.strict:
        keys = ("command", "app", "input", "kind", "prompt", "expected")

        def commands(data: list[tuple[Row, Row]]) -> list[tuple[str, ...]]:
            return [tuple(a[k] for k in keys) for a, _ in data]

        if len(pairs) != 100 or "settled" not in pairs[0][0] or commands(pairs) != commands(load_pairs(DEFAULT)):
            parser.error("Expected the original 100 commands and settled-state checks")
    selected = [(a, b) for a, b in pairs
                if (not args.app or a["app"] == args.app) and (not args.input or a["input"] == args.input)
                and (not args.kind or a["kind"] == args.kind)]
    if not selected:
        parser.error("No matching pairs")
    report(selected)
