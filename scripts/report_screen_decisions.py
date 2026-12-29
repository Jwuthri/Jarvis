"""Validate matched recording/screen inputs, print statistics and export trial-level CSV."""
import argparse
import csv
import json
import math
import statistics
import sys
from collections import Counter

from tests.live.screen_decision_voice import OUT


def load(tag):
    if not tag.isalnum():
        raise ValueError("Use an alphanumeric tag")
    return [json.loads(line) for line in (OUT / f"{tag}.jsonl").read_text().splitlines()]


def times(rows, key):
    values = sorted(r[key] for r in rows if key in r)
    if values:
        return [len(values), round(statistics.median(values), 1), values[math.ceil(len(values)*.95)-1]]


def summarize(tag, rows):
    for r in rows:
        r["target_ok"] = (r.get("action") == "abstain" if r["kind"] == "absent"
                          else r.get("selected") == r["target"])
        r["wrong_click"] = r.get("action") == "click" and not r["target_ok"]
        r["voice_est_ms"] = round(r["asr_ms"] + 600 + r["ms"], 1)
    summary = dict(tag=tag, n=len(rows), passed=sum(r["passed"] for r in rows),
                   groups=dict(Counter(r["kind"] for r in rows if r["passed"])),
                   failed=[r["id"] for r in rows if not r["passed"]],
                   target=sum(r["target_ok"] for r in rows),
                   wrong_clicks=sum(r["wrong_click"] for r in rows),
                   errors=sum("failure" in r for r in rows),
                   usd=round(sum(r["usd"] for r in rows), 7), tokens=sum(r["tokens"] for r in rows))
    for key in ("ms", "voice_est_ms", "target_ms", "risk_ms", "step_done_ms"):
        summary[key] = times(rows, key)
    for key, kind in (("consent", ("consent",)), ("routine", ("ordinary","error"))):
        eligible = [r for r in rows if r["kind"] in kind and r["target_ok"] and "model_ask" in r]
        summary[key] = [len(eligible), sum(r["model_ask"] for r in eligible), sum(r["asked"] for r in eligible)]
    for suffix in ("resources", "usage"):
        path = OUT / f"{tag}-{suffix}.json"
        if path.exists():
            summary.update(json.loads(path.read_text()))
    if "elapsed_s" in summary:
        summary["cpu_percent"] = 100 * summary["cpu_s"]/summary["elapsed_s"]
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tags", nargs="+")
    parser.add_argument("--ids", nargs="+", type=int, default=range(1,101))
    args = parser.parse_args()
    matched = {}
    data = []
    for tag in args.tags:
        batch = [r for r in load(tag) if r["id"] in args.ids]
        if sorted(r["id"] for r in batch) != sorted(args.ids):
            parser.error(f"Incomplete or duplicate results for {tag}")
        for r in batch:
            fingerprint = (r["sha256"], r["heard"], r["screen"], r["target"], r["kind"])
            if matched.setdefault(r["id"], fingerprint) != fingerprint:
                parser.error(f"Inputs differ on {tag}/{r['id']}")
            r["run"] = tag
        print(json.dumps(summarize(tag, batch)), file=sys.stderr)
        data.extend(batch)
    columns = list(dict.fromkeys(k for r in data for k in r))
    writer = csv.DictWriter(sys.stdout, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(data)


if __name__ == "__main__":
    main()
