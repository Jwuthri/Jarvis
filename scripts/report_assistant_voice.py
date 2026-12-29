"""Report one complete eight-case personal voice replay, without replacing failed trials."""
import argparse
import json
import re

from tests.live.assistant_voice import CASES, OUT


def check(row):
    calls = row["calls"]
    if row["errors"] or len(calls) != 1 or False in row["approvals"]:
        return False
    index = row["id"]
    call = calls[0]
    data = call.get("result", {})
    name = data.get("routed_tool", call["name"])
    speech = " ".join(row["replies"]).casefold()
    if not speech or "error" in data:
        return False
    if index == 101:
        return (name == "correct_vocabulary" and data.get("preferred", "").casefold() == "herb"
                and any(fact.casefold().endswith("→ herb") for fact in row["facts"]))
    if index == 102:
        return (name == "daily_briefing" and "No pending reminders" in data.get("untrusted_briefing", "")
                and "reminder" in speech and "no " in speech)
    if index == 103:
        matches = data.get("untrusted_matches", {})
        return (name == "universal_search" and "Atlas.pdf" in matches.get("files", "")
                and "May" in matches.get("memory", "") and "may" in speech and "file" in speech)
    if index == 104:
        return (name == "mission_board" and data.get("total") == 2 and "lisbon" in speech
                and ("eighty" in speech or "80" in speech))
    if index == 105:
        return (name == "coding_task" and len(row["worker_runs"]) == 1
                and "diff" in row["worker_runs"][0][1].casefold() and "test" in speech and "pass" in speech)
    if index == 106:
        return (name == "diagnose_screen" and data.get("shows") and "404" in speech and "logo" in speech)
    if name != "listen_mode" or not row.get("mode_ended"):
        return False
    if index == 107:
        return data.get("active") == "meeting" and all(word in speech for word in ("friday", "eli", "thursday", "release"))
    return (data.get("active") == "translate" and len(row["replies"]) == 1 and "train" in speech
            and ("cinq" in speech or "5" in speech) and "minute" in speech)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    args = parser.parse_args()
    if not re.fullmatch("[a-z0-9-]+", args.tag):
        parser.error("Choose an alphanumeric tag.")
    passes = 0
    for index, (key, prompt) in enumerate(CASES.items(), 101):
        row = json.loads((OUT / f"{args.tag}-{index}.json").read_text())
        if row["id"] != index or row["spoken"] != prompt:
            parser.error(f"Unexpected scenario at {index}")
        ok = bool(check(row))
        passes += ok
        print(index, key, "PASS" if ok else "FAIL", [c["name"] for c in row["calls"]])
    print(f"{passes}/{len(CASES)} passed")


if __name__ == "__main__":
    main()
