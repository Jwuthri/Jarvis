"""Validate paired voice replays and write case metrics, plus batch totals on stderr."""
import argparse
import csv
import json
import math
import re
import statistics
import sys

from scripts.report_speech_voice import OUT, metrics

GROUPS = (11, 33, 50, 70, 80, 90, 100, 120, 135, 145, 160, 170, 180, 200, 220, 240, 260, 280, 300)


def timing(rows, field):
    values = sorted(row[field] for row in rows if row[field] is not None)
    if not values:
        return None
    return [len(values), statistics.median(values), values[math.ceil(.95 * len(values)) - 1]]


def summarize(tag, rows):
    def load(kind):
        return json.loads((OUT / f"{kind}-{tag}.json").read_text())

    usage = load("usage")
    resources = load("resources")
    resources.pop("rss_mib")
    failed = [row["id"] for row in rows if not row["passed"]]
    return dict(
        run=tag, passed=len(rows) - len(failed), n=len(rows), failed=failed,
        groups=[sum(bool(r["passed"]) for r in rows if start < r["id"] <= end)
                for start, end in zip((0, *GROUPS[:-1]), GROUPS)],
        answers=timing(rows, "answer_ms"), quiet=timing(rows, "quiet_ms"),
        reply_done=timing(rows, "reply_done_ms"),
        successful_answers=timing([r for r in rows if r["passed"]], "answer_ms"),
        first_call=timing(rows, "first_call_ms"), stop=timing(rows, "stop_ms"),
        notices=timing(rows, "last_notice_ms"), calls=sum(r["calls"] for r in rows),
        extra=sum(r["above_budget"] for r in rows),
        cpu_percent=round(100 * usage["cpu_s"] / resources["elapsed_s"], 1), **usage, **resources,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tags", nargs="+")
    parser.add_argument("--recognition", action="store_true",
                        help="Include transcripts and word errors for recordings with complete segments")
    parser.add_argument("--ids", nargs="+", type=int, default=list(range(1, 101)))
    args = parser.parse_args()
    if len(set(args.ids)) != len(args.ids) or not set(args.ids) <= set(range(1, 301)):
        parser.error("Use unique IDs from 1 to 300.")
    hashes = {}
    writer = None
    for tag in args.tags:
        if not re.fullmatch("[a-z0-9-]+", tag):
            parser.error("Invalid tag.")
        batch = []
        for i in args.ids:
            row = json.loads((OUT / f"{tag}-{i}.json").read_text())
            if row["id"] != i or hashes.setdefault(i, row["sha256"]) != row["sha256"]:
                parser.error(f"Audio or case mismatch in {tag} {i}")
            item = metrics(tag, row)
            # Older logs only retained the last segment. Recognition error rates are not comparable.
            if args.recognition:
                if not isinstance(row.get("segments"), list):
                    parser.error(f"Missing complete segments in {tag} {i}")
                item["heard"] = row.get("heard", "")
            else:
                for key in ("word_errors", "reference_words"):
                    item.pop(key)
            item["quiet_ms"] = row.get("quiet_ms")
            item.update(errors=" ".join(row["errors"]), profile=row.get("profile", "cloud"), model=row["model"])
            item.update(routes=" ".join(row.get("routes", [])), preview_hits=row.get("previews"))
            done = row.get("reply_ms")
            # Last completed generation may include a background notice. Exclude cancelled or
            # errored trials and response-done events that precede the actual answer.
            item.update(asr=row.get("asr"), tts=row.get("tts"),
                        reply_done_ms=done if not row["errors"] and done is not None
                        and item["answer_ms"] is not None and done >= item["answer_ms"] else None)
            batch.append(item)
            if writer is None:
                writer = csv.DictWriter(sys.stdout, fieldnames=item, lineterminator="\n")
                writer.writeheader()
            writer.writerow(item)
        files = {int(p.stem.split("-")[-1]) for p in OUT.glob(f"{tag}-*.json")
                 if p.stem[len(tag)+1:].isdigit()}
        if set(args.ids) == files:
            print(json.dumps(summarize(tag, batch)), file=sys.stderr)
        else:
            print(tag, "Subset only, batch costs excluded", file=sys.stderr)


if __name__ == "__main__":
    main()
