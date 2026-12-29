"""Compare recognition, tool proposals, outcomes and latency for complete matched trials."""
import argparse
import csv
import json
import math
import re
import statistics
import sys
import unicodedata

from scripts.report_integrations_voice import OUT, score as integration
from tests.live.workspace_voice import score as workspace
from tests.live.extended_voice import score as extended


def words(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    # A spoken acronym can be rendered as either "M C P" or "MCP".
    text = re.sub(r"\b(?:[a-z]\s+){2,}[a-z]\b", lambda m: "".join(m[0].split()), text)
    return re.findall(r"\w+", text)


def distance(reference, actual):
    previous = list(range(len(actual) + 1))
    for i, token in enumerate(reference, 1):
        current = [i]
        for j, other in enumerate(actual, 1):
            current.append(min(previous[j]+1, current[-1]+1, previous[j-1]+(token != other)))
        previous = current
    return previous[-1]


def metrics(tag, row):
    index = row["id"]
    from tests.live.adaptive_voice import score as adaptive
    scorer = integration if index <= 11 else workspace if index <= 50 else extended if index <= 100 else adaptive
    if index > 200:
        from tests.live.insight_suite import score as scorer
    calls = row["calls"]
    # STOP overwrites the first transcript in the original harness. Exclude it from WER.
    reference = words(row["spoken"]) if index != 46 else []
    errors = distance(reference, words(row.get("heard", ""))) if reference else None
    answer = row.get("answer_ms") if calls else row.get("first_audio_ms")
    last = max((c.get("end") or 0 for c in calls), default=None)
    notices = row.get("notices", [])
    # One top-level plan can include independent reads and conditional writes.
    # Case 8 explicitly requires a second, independent verification.
    budget = 0 if index in (44,45) or 241 <= index <= 248 else 2 if index == 8 else 1
    return dict(run=tag, id=index, passed=scorer(row), reference_words=len(reference),
                word_errors=errors, calls=len(calls), above_budget=max(0,len(calls)-budget),
                proposals=" ".join(c["name"] for c in calls),
                suppressed=sum(c.get("result",{}).get("duplicate") is True for c in calls),
                first_call_ms=calls[0]["at"] if calls else None, last_result_ms=last,
                answer_ms=answer if index != 46 else None,
                stop_ms=last-row["stop_end"] if last and index==46 and row.get("stop_end") else None,
                notices=len(notices), last_notice_ms=max((t for t,_ in notices), default=None),
                command=row["spoken"], sha256=row["sha256"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tags", nargs="+")
    writer = None
    hashes = {}
    for tag in parser.parse_args().tags:
        if not re.fullmatch("[a-z0-9-]+",tag):
            parser.error("Invalid tag.")
        batch = []
        for i in range(1,101):
            row = json.loads((OUT/f"{tag}-{i}.json").read_text())
            if row["id"] != i or hashes.setdefault(i,row["sha256"]) != row["sha256"]:
                parser.error(f"Audio or case mismatch in {tag} {i}")
            item = metrics(tag, row)
            batch.append(item)
            if writer is None:
                writer = csv.DictWriter(sys.stdout, fieldnames=item, lineterminator="\n")
                writer.writeheader()
            writer.writerow(item)
        def total(field):
            return sum(r[field] or 0 for r in batch)
        times = sorted(r["answer_ms"] for r in batch if r["answer_ms"] is not None)
        print(tag, "passed", total("passed"), "failed", [r["id"] for r in batch if not r["passed"]],
              "word errors",total("word_errors"),"/",total("reference_words"),
              "exact",sum(r["word_errors"]==0 for r in batch),
              "calls",total("calls"),"above budget",total("above_budget"),
              "answers",len(times),"median",statistics.median(times),
              "p95",times[math.ceil(len(times)*.95)-1],"stop",batch[45]["stop_ms"],file=sys.stderr)


if __name__ == "__main__":
    main()
