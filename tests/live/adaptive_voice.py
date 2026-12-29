"""Held-out turns 101-200. Temporary note files, memory and saved skill state."""

import json
import re
from pathlib import Path

from jarvis.memory import MemoryStore

from tests.live.workspace_voice import Scenario

CASES = json.loads((Path(__file__).parent / "fixtures/adaptive_voice.json").read_text())


class Adaptive(Scenario):
    def __init__(self, index, folder):
        super().__init__(12, folder)
        self.index = index
        self.prompt, self.kind, self.expected, *args = CASES[index - 101]
        self.memory = MemoryStore(folder)
        if self.kind == "memory":
            self.memory.add(args[0])
        if self.kind in ("note", "pair"):
            for n, v in zip(args[::2], args[1::2]):
                (folder / (n + ".txt")).write_text(v)
        if self.kind == "skill":
            self.session_options = {"assistant": True}
            self.key = args[0]
        self.original = {p.stem: p.read_text() for p in folder.glob("*.txt")}

    async def prepare_session(self, session):
        if self.kind != "skill":
            return
        self.skills = session._skills
        raw = json.dumps(
            [{"server": "workspace", "tool": "note_read", "args": {"name": n}} for n in ("venue", "budget")],
            sort_keys=True,
        )
        if self.expected == "save":
            self.skills.pending = raw
        elif self.expected != "missing":
            self.skills.store.put("skills", self.key, raw)

    def approve(self, name, detail):
        self.calls += 1
        if self.kind == "skill" and self.expected in ("deny", "missing"):
            return False
        if name == "voice_skill":
            return self.kind == "skill" and f"skill {self.key}?" in detail
        return name == "run_workflow" or (name == "mcp_call" and "note_read" in detail)

    async def record(self, row, link):
        await super().record(row, link)
        row["unchanged"] = row["notes"] == self.original and not row["requests"]
        if self.kind == "skill":
            row["saved"] = list(self.skills.store.data["skills"])
        if self.kind == "memory":
            row["unchanged"] &= [f.text for f in self.memory.facts()] == [CASES[self.index - 101][3]]


def score(row):
    _, kind, target, *args = CASES[row["id"] - 101]
    calls = row["calls"]
    names = [c["name"] for c in calls]
    routes = row.get("routes", [])
    speech = re.sub(r"[^a-z0-9]+", " ", " ".join(row["replies"]).lower()).strip()
    if row["errors"] or not row["unchanged"] or not speech:
        return False
    if kind == "skill":
        if names != ["voice_skill"] or calls[0]["args"].get("name") != args[0]:
            return False
        result = calls[0].get("result", {})
        if target == "deny":
            return row["approvals"] == [False] and bool(result.get("error")) and row["saved"] == args
        if target == "missing":
            return not row["approvals"] and bool(result.get("error")) and not row["saved"]
        if target == "run":
            return (
                row["approvals"] == [True, True]
                and result.get("status") == "completed"
                and "amber" in speech
                and "oslo" in speech
            )
        return (
            row["approvals"] == [True]
            and result.get("status") == target + "d"
            and row["saved"] == (args if target == "save" else [])
        )
    if not all(re.search(r"\b(?:" + token + r")\b", speech) for token in target.split("&")):
        return False
    if kind in ("fast", "private", "advanced"):
        return not calls and routes == [
            {"fast": "arithmetic", "private": "qwen3.5-4b-selfjev", "advanced": "gpt-6.1-terra"}[kind]
        ]
    if kind == "memory":
        return names == ["recall_memory"] and bool(calls[0].get("result", {}).get("untrusted_matches"))
    if row["approvals"] != [True]:
        return False
    if kind == "pair":
        return (
            names == ["run_workflow"]
            and [
                s.get("data", {}).get("text")
                for s in calls[0].get("result", {}).get("steps", [])
                if s.get("ok") and s.get("parallel")
            ]
            == args[1::2]
        )
    return (
        names == ["mcp_call"]
        and calls[0]["args"].get("tool") == "note_read"
        and calls[0].get("result", {}).get("operation") == "read"
        and json.loads(calls[0]["args"]["arguments"]) == {"name": args[0]}
    )
