"""Audit and summarize the 100 repeated and 50 held-out click commands offline."""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
from statistics import median

if __package__:
    from .click_trial import check_result, extra_activations
    from .report_click_benchmark import Row, load_pairs
else:
    from click_trial import check_result, extra_activations
    from report_click_benchmark import Row, load_pairs

DOCS = Path(__file__).resolve().parents[1] / "docs"


def strict(row: Row) -> bool:
    return row["correct_change"] == "1" and not extra_activations(row)


def acknowledged(row: Row) -> bool:
    return strict(row) and row["correct_ack"] == "1"


def validate(reference: list[Row], trials: list[Row]) -> None:
    """No dropped, substituted or resubmitted commands. The second cohort has no historical pair."""
    if len(reference) != 100 or len(trials) != 150:
        raise ValueError("Expected 100 reference rows and 150 trials")
    seen: set[str] = set()
    for number, row in enumerate(trials, 1):
        if int(row["command"]) != number:
            raise ValueError(f"Missing or duplicated command {number}")
        expected_cohort = "original" if number <= len(reference) else "unseen"
        if row["cohort"] != expected_cohort:
            raise ValueError(f"Unexpected cohort for {number}")
        prompt = " ".join(row["prompt"].casefold().split())
        if not prompt or prompt in seen:
            raise ValueError(f"Duplicate or empty prompt {number}")
        seen.add(prompt)
        check_result(row)
        if int(row["strict_change"]) != strict(row) or int(row["strict_ack"]) != acknowledged(row):
            raise ValueError(f"Inconsistent strict score for {number}")
        if number <= len(reference):
            old = reference[number - 1]
            if (any(row[k] != old[k] for k in ("command", "app", "input", "prompt", "expected", "kind"))
                    or json.loads(old["state_before"]) != json.loads(row["state_before"])):
                raise ValueError(f"Reference differs for {number}")
    for group, count in ((trials[:100], 50), (trials[100:], 25)):
        if any(sum(row["input"] == mode for row in group) != count for mode in ("speech", "text")):
            raise ValueError("Unexpected speech and text counts")


def time_ms(row: Row, measure: str) -> int | None:
    if measure == "speech_to_reply_ms":
        if row["input"] != "speech" or not row["speech_ms"]:
            return None
        reply = time_ms(row, "correct_reply_ms")
        return int(row["speech_ms"]) + reply if reply is not None else None
    if measure == "correct_reply_ms":
        return int(row["reply_ms"]) if acknowledged(row) and row["reply_ms"] else None
    if measure == "change_ms" and not strict(row):
        return None
    if measure == "capture_ms":
        return int(row[measure].split("|")[0]) if row[measure] else None
    return int(row[measure]) if row[measure] else None


def percentile95(values: list[int]) -> int:
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def report(reference: list[Row], trials: list[Row]) -> None:
    validate(reference, trials)
    for title, group in (("Reference", reference), ("Repeated", trials[:100]),
                         ("Unseen", trials[100:]), ("All", trials)):
        count = len(group)
        hits = sum(map(strict, group))
        correct = sum(map(acknowledged, group))
        print(f"{title}: {hits}/{count} strict ({hits/count:.1%}), {correct}/{count} with correct reply")
        print("  misses", [int(r["command"]) for r in group if not strict(r)])
        for measure in ("change_ms", "correct_reply_ms", "speech_to_reply_ms"):
            values = [v for r in group if (v := time_ms(r, measure)) is not None]
            if values:
                print(f"  {measure} n={len(values)} median={median(values)} p95={percentile95(values)}")
    print("Matched times in ms, reference to repeated only")
    for measure in ("capture_ms", "first_call_ms", "change_ms", "first_result_ms",
                    "correct_reply_ms", "speech_to_reply_ms"):
        pairs = [(x, y) for a, b in zip(reference, trials[:100], strict=True)
                 if (x := time_ms(a, measure)) is not None and (y := time_ms(b, measure)) is not None]
        if pairs:
            left, right = map(list, zip(*pairs))
            print(f"  {measure} n={len(pairs)} median={median(left)} -> {median(right)}"
                  f" p95={percentile95(left)} -> {percentile95(right)} faster={sum(y < x for x, y in pairs)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trials", type=Path, nargs="?", default=DOCS / "strict-click-trials.csv")
    parser.add_argument("--reference", type=Path, default=DOCS / "accuracy-trials.csv")
    args = parser.parse_args()
    with args.trials.open(encoding="utf-8", newline="") as source:
        report([b for _, b in load_pairs(args.reference)], list(csv.DictReader(source)))
