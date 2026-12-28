"""Export comparable voice runs without account data, transcripts or device settings."""
import argparse
import csv
import json
import math
import re
import statistics
import sys

from scripts.report_integrations_voice import OUT, score as integration
from tests.live.workspace_voice import score as workspace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tags", nargs="+")
    hashes = {}
    writer = None
    for tag in parser.parse_args().tags:
        if not re.fullmatch("[a-z0-9-]+", tag):
            parser.error("Invalid tag")
        rows = []
        for i in range(1, 51):
            r = json.loads((OUT / f"{tag}-{i}.json").read_text())
            if i != r["id"] or hashes.setdefault(i, r["sha256"]) != r["sha256"]:
                parser.error(f"Inconsistent case or audio for {tag} {i}")
            ends = [c["end"] for c in r["calls"] if c.get("end") is not None]
            last = max(ends, default=None)
            answer = r.get("answer_ms") if r["calls"] else r.get("first_audio_ms")
            passed = integration(r) if i <= 11 else workspace(r)
            item = dict(run=tag, id=i, command=r["spoken"], passed=passed, calls=len(r["calls"]),
                        cards=r.get("cards", len(r["approvals"])), last_result_ms=last,
                        answer_ms=answer if i != 46 else None,
                        stop_ms=last-r["stop_end"] if i == 46 and last and r.get("stop_end") else None,
                        sha256=r["sha256"])
            if writer is None:
                writer = csv.DictWriter(sys.stdout, fieldnames=item, lineterminator="\n")
                writer.writeheader()
            writer.writerow(item)
            rows.append(item)
        times = sorted(x["answer_ms"] for x in rows if x["answer_ms"] is not None)
        failed = [x["id"] for x in rows if not x["passed"]]
        print(tag, 50-len(failed), "passed, failures", failed, "answers", len(times),
              "median", statistics.median(times), "p95", times[math.ceil(.95*len(times))-1],
              "stop", rows[45]["stop_ms"], file=sys.stderr)


if __name__ == "__main__":
    main()
