"""Additional recorded commands and independent verification for trials 51–100."""
import json
import re
from pathlib import Path

from jarvis.memory import MemoryStore
from jarvis.tools.delegation import PREFIX
from tests.live.workspace_voice import INITIAL, Scenario

CASES = json.loads((Path(__file__).parent / "fixtures/extended_voice.json").read_text())


class Extended(Scenario):
    def __init__(self, index, folder):
        super().__init__(12, folder)
        self.index = index
        self.prompt, self.mode, _, *values = CASES[index-51]
        store = MemoryStore(folder)
        if self.mode in ("recall","search"):
            store.add(values[0])
        if self.mode == "summary":
            store.add_summary(values)
        if self.mode == "resume":
            store.add(PREFIX + " | ".join(values))
        self.original = [f.text for f in store.facts()]
        self.memory = MemoryStore(folder)

    def approve(self, name, detail):
        self.calls += 1
        if self.calls > 5 or self.mode in ("reject","deny"):
            return False
        if name in ("start_lookup","resume_lookup","defer_lookup"):
            return self.mode in ("background","resume","parallel","defer")
        if name == "mcp_call" and "note_save" in detail:
            return self.mode in ("copy","write")
        return name in ("mcp_call","run_workflow")

    async def record(self, row, link):
        await super().record(row, link)
        row["before"] = self.original
        row["after"] = [f.text for f in MemoryStore(self.folder).facts()]


def score(row):
    prompt, mode, pattern, *values = CASES[row["id"]-51]
    speech = " ".join(row["replies"]).lower()
    def matches(text):
        return all(re.search(token, text.lower()) for token in pattern.split("&"))
    notes = INITIAL.copy()
    if mode in ("copy","write"):
        notes[values[-1]] = pattern
    if row["errors"] or {k:v.casefold().strip(" .") for k,v in row["notes"].items()} != {k:v.lower() for k,v in notes.items()}:
        return False
    if mode not in ("resume","remember","defer") and row["after"] != row["before"]:
        return False
    calls = row["calls"]
    names = [c["name"] for c in calls]
    if mode in ("deny","reject"):
        return bool(row["approvals"] == [False] and not row["requests"] and not row.get("notices") and matches(speech))
    if False in row["approvals"]:
        return False
    if mode == "remember":
        return (names == ["remember"] and len(row["after"]) == 1 and matches(row["after"][0])
                and (row["id"] != 60 or "red" not in row["after"][0].lower().split()))
    if mode in ("recall","search","summary"):
        return (matches(speech) and set(names) <= {"recall_memory"} and
                (mode == "recall" or any(matches(str(c.get("result",{}))) for c in calls)))
    if mode == "defer":
        return (names == ["defer_lookup"] and not row["requests"] and
                [s.lower() for s in row["after"]] == [(PREFIX+pattern+" | "+values[0]).lower()])
    if mode == "status":
        return names == ["lookup_status"] and matches(speech)
    if mode in ("resume","parallel","background"):
        notices = row.get("notices", [])
        wanted = values[0].split()
        return (not row["after"] and len(notices) == len(wanted) and matches(str(notices))
                and all(any(re.search(" "+tool.split("_")[0]+r"(?:_\w+)? result:", message, re.I) for _, message in notices) for tool in wanted)
                and sum(len(c.get("result",{}).get("jobs",[None])) for c in calls) == len(wanted)
                and all(c["name"] in (("resume_lookup",) if mode == "resume" else ("start_lookup","mcp_call","run_workflow"))
                        and c.get("result",{}).get("status") == "started" for c in calls)
                and (mode != "parallel" or max(c["end"] for c in calls) < min(n[0] for n in notices)))
    steps = []
    for c in calls:
        result = c.get("result",{})
        if c["name"] == "run_workflow":
            steps.extend(s["tool"] for s in result.get("steps",[]) if s["ok"] and not s.get("reused_read"))
        elif result.get("verified"):
            steps.append(c["args"].get("tool"))
        elif result.get("operation") == "read":
            return False
    if mode == "copy":
        return steps == ["note_read","note_save"] and any(c.get("result",{}).get("status")=="completed"
                     and len(c["result"]["steps"])==2 for c in calls)
    if mode == "write":
        return steps == ["note_save"]
    if mode == "absent":
        return steps == ["note_read"] and matches(speech) and values[0] in str(calls)
    if mode == "pair":
        return (steps == ["note_read"]*2 and matches(speech) and
                any(all(s["parallel"] for s in c["result"]["steps"]) for c in calls if len(c.get("result",{}).get("steps",[]))==2))
    return (matches(speech) and sorted(steps)==sorted(values[0].split()) and
            any(len(c.get("result",{}).get("steps",[]))==len(steps) for c in calls))
