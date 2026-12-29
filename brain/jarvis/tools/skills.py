"""Learn successful read-only workspace routines without retaining their results."""

import hashlib
import json
import re

from jarvis.tools.automation import action, string
from jarvis.tools.registry import ToolFailure, ToolOutcome
from jarvis.worker.redact import redact

FIELDS = {
    "note_read": "name",
    "gmail_search": "query",
    "drive_find": "query",
    "calendar_agenda": "query",
    "notion_search": "query",
}


def command(text):
    match = re.fullmatch(
        r"(?:please )?(?:(save) (?:the |my )?(?:suggested|proposed) skill as|"
        r"(run|delete|show) (?:my |the )?(?:saved )?skill(?: called| named)?) ([\w-]{1,32})[.!?]*",
        text.strip(),
        re.IGNORECASE,
    )
    if match:
        return {"operation": (match[1] or match[2]).lower(), "name": match[3].lower()}
    if re.fullmatch(r"(?:please )?list (?:my )?(?:saved )?skills[.!?]*", text.strip(), re.IGNORECASE):
        return {"operation": "list"}
    return None


class Skills:
    def __init__(self, store, workflow, ready):
        self.store, self.workflow, self.ready = store, workflow, ready
        self.pending = None
        self.last = None
        for key in ("skills", "repetitions"):
            if not isinstance(store.data.setdefault(key, {}), dict):
                store.invalid = True

    def has_name(self, name: str) -> bool:
        return not self.store.invalid and name in self.store.data["skills"]

    def tools(self):
        return [
            action(
                self.run,
                "voice_skill",
                "For explicit requests only. Save a suggested repeated workflow as a name, list, show, run or delete a skill.",
                {"operation": string(10), "name": string(32)},
                "operation",
            )
        ]

    def plan(self, steps):
        if not 2 <= len(steps) <= 3:
            return
        result = []
        for step in steps:
            key = FIELDS.get(step.tool)
            if (
                not key
                or step.when
                or not step.server
                or step.server.name != "workspace"
                or not step.server.workspace
                or step.tool not in step.server.read_only
                or set(step.args) != {key}
            ):
                return
            value = step.args[key]
            if not isinstance(value, str) or not re.fullmatch(r"[\w -]{1,48}", value) or redact(value) != value:
                return
            item = {"server": "workspace", "tool": step.tool, "args": {key: value}}
            if item in result:
                return
            result.append(item)
        return json.dumps(result, sort_keys=True)

    def observe(self, steps, results):
        if not self.ready() or self.store.invalid:
            return False
        plan = self.plan(steps)
        if (
            not plan
            or len(results) != len(steps)
            or any(
                not r["ok"]
                or r.get("reused_read")
                or (r["tool"] == "note_read" and r["data"].get("found") is not True)
                for r in results
            )
        ):
            return False
        key = hashlib.sha256(plan.encode()).hexdigest()
        turn = self.workflow.client.turn()
        if self.last == turn or plan in self.store.data["skills"].values():
            return False
        self.last = turn
        counts = self.store.data["repetitions"]
        if key not in counts and len(counts) >= 128:
            return False
        count = counts.get(key, 0)
        if type(count) is not int or count >= 3:
            return False
        self.store.put("repetitions", key, count + 1)
        if count == 2:
            self.pending = plan
            return True
        return False

    async def run(self, name, args):
        client = self.workflow.client
        turn = client.turn()
        if (
            not self.ready()
            or self.store.invalid
            or command(await client.transcript()) != args
            or turn != client.turn()
        ):
            raise ToolFailure("Request a skill explicitly by name in a regular chat.")
        saved = self.store.data["skills"]
        op = args["operation"]
        if op == "list":
            return ToolOutcome({"skills": list(saved)}, "Saved skills")
        key = args["name"]
        raw = self.pending if op == "save" else saved.get(key)
        if not raw or not isinstance(raw, str):
            raise ToolFailure("No such suggestion or saved skill.")
        if op == "delete":
            detail = f"Delete skill {key}?"
        else:
            steps = self.workflow.parse(raw)
            if self.plan(steps) != raw:
                raise ToolFailure("Skill no longer matches the enabled read-only tools.")
            if op == "show":
                return ToolOutcome({"steps": json.loads(raw)}, "Skill details")
            if op == "save" and (key in saved or len(saved) >= 32):
                raise ToolFailure("Choose a new name or remove a saved skill first.")
            detail = f"{op.title()} skill {key}? " + ", ".join(
                f"{s.tool} ({s.args[FIELDS[s.tool]]})" for s in steps
            )
        if not await self.store.approve(name, detail) or turn != client.turn() or not self.ready():
            raise ToolFailure("Skill cancelled.")
        if op == "run":
            outcome = await self.workflow.run("run_workflow", {"steps": raw}, learn=False)
            for step, result in zip(steps, outcome.result.get("steps", [])):
                if step.tool == "note_read":
                    result["note_name"] = step.args["name"]
            return outcome
        if op == "save" and (key in saved or self.pending != raw):
            raise ToolFailure("Skill suggestion changed.")
        self.store.put("skills", key, raw if op == "save" else None)
        if op == "save":
            self.pending = None
        return ToolOutcome({"skill": key, "status": "saved" if op == "save" else "deleted"}, "Skill updated")
