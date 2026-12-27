"""Check all six live runs against the 150-command manifest and reproduce the paired comparison offline."""

from __future__ import annotations

import argparse
import csv
import json
import random
from collections import Counter
from pathlib import Path
from statistics import median, quantiles

if __package__:
    from .click_trial import check_result, extra_activations, reached
    from .report_strict_clicks import DOCS, Row, acknowledged, percentile95, strict, time_ms
else:
    from click_trial import check_result, extra_activations, reached
    from report_strict_clicks import DOCS, Row, acknowledged, percentile95, strict, time_ms

BUILDS = ("baseline", "candidate")
RUNS = (1, 2, 3)
Pair = tuple[Row, Row]


def load(path: Path) -> list[Row]:
    with path.open(encoding="utf-8", newline="") as source:
        return list(csv.DictReader(source))


def correct_end(row: Row) -> bool:
    """The observed outcome alone. This cannot promote a repair or extra press to a strict pass."""
    return (row["settled"] == "1" and row["interrupted"] == "0" and not extra_activations(row)
            and reached(row["expected"].split("|"), json.loads(row["state_before"]), json.loads(row["state_after"])))


def pairs(reference: list[Row], trials: list[Row], *, partial: bool = False) -> list[Pair]:
    if len(reference) != 150 or not trials or (not partial and len(trials) != 900):
        raise ValueError("Expected a 150-command manifest and 900 submissions")
    index: dict[tuple[int, int, str], Row] = {}
    for row in trials:
        number, run, build = int(row["command"]), int(row["run"]), row["build"]
        key = (run, number, build)
        if key in index or run not in RUNS or not 1 <= number <= len(reference) or build not in BUILDS:
            raise ValueError(f"Unexpected or duplicate trial {key}")
        original = reference[number - 1]
        if (any(row[k] != original[k] for k in ("command", "app", "input", "prompt", "expected", "kind", "cohort"))
                or json.loads(row["state_before"]) != json.loads(original["state_before"])):
            raise ValueError(f"Changed request or fixture {key}")
        check_result(row)
        if (int(row["strict_change"]) != strict(row) or int(row["strict_ack"]) != acknowledged(row)
                or int(row["correct_end"]) != correct_end(row)):
            raise ValueError(f"Inconsistent result for {key}")
        index[key] = row
    matched = [(index[run, i, BUILDS[0]], index[run, i, BUILDS[1]]) for run in RUNS for i in range(1, 151)
               if all((run, i, build) in index for build in BUILDS)]
    if len(matched) * 2 != len(index):
        raise ValueError("Incomplete baseline/candidate pair")
    return matched


def timings(data: list[Pair], measure: str) -> list[tuple[int, int]]:
    return [(x, y) for a, b in data if (x := time_ms(a, measure)) is not None
            and (y := time_ms(b, measure)) is not None]


def intervals(data: list[Pair], *, draws: int = 2000) -> dict[str, tuple[float, float]]:
    """Resample command IDs, preserving all available pairs and the association between builds."""
    rng = random.Random(1729)
    groups: dict[str, list[Pair]] = {}
    for a, b in data:
        groups.setdefault(a["command"], []).append((a, b))
    clusters = list(groups.values())
    effects = [
        (sum(int(strict(b)) - int(strict(a)) for a, b in group),
         sum(int(acknowledged(b)) - int(acknowledged(a)) for a, b in group),
         timings(group, "change_ms"), timings(group, "correct_reply_ms"), len(group))
        for group in clusters
    ]
    measures: dict[str, list[float]] = {name: [] for name in ("strict_pp", "reply_pp", "state_pct", "reply_pct")}
    for _ in range(draws):
        sample = rng.choices(effects, k=len(effects))
        n = sum(item[4] for item in sample)
        measures["strict_pp"].append(100 * sum(item[0] for item in sample) / n)
        measures["reply_pp"].append(100 * sum(item[1] for item in sample) / n)
        for col, key in ((2, "state_pct"), (3, "reply_pct")):
            times = [pair for item in sample for pair in item[col]]
            if times:
                before, after = zip(*times)
                if median(before):
                    measures[key].append(100 * (median(after) / median(before) - 1))
    result = {}
    for name, values in measures.items():
        if len(values) >= 2:
            cutoffs = quantiles(values, n=40, method="inclusive")
            result[name] = (cutoffs[0], cutoffs[-1])
    return result


def report(data: list[Pair]) -> None:
    if len(data) < 450:
        print(f"Partial comparison, {len(data)} of 450 matched pairs")
    for build, group in zip(BUILDS, zip(*data), strict=True):
        for run in (*RUNS, None):
            sample = [row for row in group if run is None or int(row["run"]) == run]
            n = len(sample)
            if not n:
                continue
            passed = sum(map(strict, sample))
            print(f"{build} {run or 'pooled'} strict={passed}/{n} ({passed/n:.2%}) "
                  f"with_reply={sum(map(acknowledged, sample))} correct_end={sum(map(correct_end, sample))}")
        print("  misses", sorted(Counter(int(row["command"]) for row in group if not strict(row)).items()))
        print("  actual presses", sum(len(row["activated"].split("|")) for row in group if row["activated"]))
    print("Matched outcomes", Counter((strict(a), strict(b)) for a, b in data))
    for app in sorted({a["app"] for a, _ in data}):
        subset = [(a, b) for a, b in data if a["app"] == app]
        print(app, len(subset), *(sum(map(strict, rows)) for rows in zip(*subset)))
    for measure in ("capture_ms", "first_call_ms", "change_ms", "first_result_ms", "correct_reply_ms",
                    "speech_to_reply_ms"):
        times = timings(data, measure)
        if times:
            left, right = map(list, zip(*times))
            print(f"{measure} n={len(times)} medians={median(left)} -> {median(right)} "
                  f"p95={percentile95(left)} -> {percentile95(right)} faster={sum(b < a for a, b in times)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trials", type=Path, nargs="?", default=DOCS / "repeated-click-trials.csv")
    parser.add_argument("--reference", type=Path, default=DOCS / "strict-click-trials.csv")
    parser.add_argument("--partial", action="store_true", help="Allow a partial run with complete matched pairs only")
    parser.add_argument("--intervals", action="store_true", help="Resample 150 command IDs for paired 95%% intervals")
    args = parser.parse_args()
    comparison = pairs(load(args.reference), load(args.trials), partial=args.partial)
    report(comparison)
    if args.intervals:
        for name, (low, high) in intervals(comparison).items():
            print(f"{name} 95% interval [{low:.2f}, {high:.2f}]")
