"""Score integration tool traces. Review spoken answers separately against the underlying observations."""
import argparse
import csv
import json
import re
import statistics
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "tests/live/results/integrations"
TASKS = ("List tools", "Store and verify", "Read empty key", "Volume", "Mute state", "Calculator focus",
         "Check box", "Fill and recheck", "Rejected fill", "Read previous write", "Rejected checkbox")


def score(row):
    index = row["id"]
    calls = row["calls"]

    def results(name):
        return [c.get("result", {}) for c in calls if c["name"] == name]

    if row["errors"] or not calls:
        return False
    if index == 1:
        return any({t["name"] for t in result.get("untrusted_tools", [])} == {"put", "get"}
                   for result in results("mcp_discover"))
    if index in (2, 3, 10):
        requests = [c for c in calls if c["name"] == "mcp_call"]
        if len(requests) != 1 or row["approvals"] != [True]:
            return False
        args = requests[0]["args"]
        result = requests[0].get("result", {})
        data = json.loads(args.get("arguments", "{}"))
        if index == 2:
            return (args.get("tool") == "put" and data == {"key": "color", "value": "blue"}
                    and result.get("verified") is True)
        return (args.get("tool") == "get" and data == {"key": "city" if index == 3 else "color"}
                and json.loads(result.get("untrusted_data", "{}")) == {"value": "" if index == 3 else "blue"})
    if index in (4, 5):
        key = "volume" if index == 4 else "muted"
        return any(key in r and r[key] == row.get("actual", {}).get(key) for r in results("mac_status"))
    if index == 6:
        return bool(row.get("focused") and any(r.get("verified") for r in results("mac_open_app")))
    dom = row.get("dom", {})
    checkbox = index in (7, 11)
    action = results("browser_click" if checkbox else "browser_fill")
    if dom.get("edits") != 1 or len(action) != 1:
        return False
    proof = action[0].get("verification", {})
    if proof.get("status") != ("verified" if index in (7, 8) else "mismatch"):
        return False
    if checkbox:
        return dom["checked"] == (index == 7) and "checkbox" in proof["check"].lower()
    if index == 8:
        return dom["city"] == "Paris" and any(r.get("verified") for r in results("verify_action"))
    return dom["city"] == "Rejected"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tags", nargs="+")
    args = parser.parse_args()
    hashes = {}
    writer = None
    for tag in args.tags:
        if not re.fullmatch("[a-z0-9-]+", tag):
            parser.error("Invalid tag")
        batch = []
        for i, task in enumerate(TASKS, 1):
            row = json.loads((OUT / f"{tag}-{i}.json").read_text())
            if i != row["id"] or hashes.setdefault(i, row["sha256"]) != row["sha256"]:
                parser.error(f"Inconsistent audio or case for {tag} {i}")
            calls = row["calls"]
            first = row.get("first_audio_ms")
            last_result = max((c.get("end") or 0 for c in calls), default=None)
            item = dict(run=tag, id=i, task=task, tool_pass=score(row),
                        early_audio=(first < last_result if first is not None and last_result else None),
                        suppressed_preambles=row.get("suppressed_preambles"),
                        first_tool_ms=calls[0]["at"] if calls else None,
                        result_ms=last_result,
                        answer_ms=row.get("answer_ms"), first_audio_ms=row.get("first_audio_ms"),
                        usd=row["usd"], calls=" ".join(c["name"] for c in calls), sha256=row["sha256"])
            if writer is None:
                writer = csv.DictWriter(sys.stdout, fieldnames=item)
                writer.writeheader()
            writer.writerow(item)
            batch.append(item)
        print(tag, sum(r["tool_pass"] for r in batch), "/", len(batch),
              "early audio", sum(r["early_audio"] is True for r in batch),
              "USD", round(sum(r["usd"] for r in batch), 4), file=sys.stderr)
        for metric in ("first_tool_ms", "result_ms", "answer_ms", "first_audio_ms"):
            values = [r[metric] for r in batch if r[metric] is not None]
            if values:
                print(metric, "median", statistics.median(values), "n", len(values), file=sys.stderr)


if __name__ == "__main__":
    main()
