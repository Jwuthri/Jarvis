"""Private, opt-in project checkpoints and workflow storage."""
import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from jarvis.memory import neutral
from jarvis.tools.automation import action, string
from jarvis.tools.registry import ToolFailure, ToolOutcome
from jarvis.worker.redact import redact


class ProjectStore:
    def __init__(self, directory, approve):
        self.path = directory / "projects.json"
        self.approve = approve
        self.active = None
        self.bound = {}
        self.data = {"projects":{}, "workflows":{}}
        self.invalid = False
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text())
                if not all(isinstance(data.get(k), dict) for k in self.data):
                    raise ValueError
                self.data = data
            except (OSError, ValueError, AttributeError):
                self.invalid = True

    def put(self, kind, key, value):
        if self.invalid:
            raise ToolFailure("Project storage needs repair. No data was overwritten.")
        updated = self.data[kind].copy()
        if value is None:
            del updated[key]
        else:
            updated[key] = value
        target = {**self.data, kind:updated}
        with tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False) as temp:
            try:
                json.dump(target, temp)
                temp.flush()
                os.fsync(temp.fileno())
                os.replace(temp.name, self.path)
            finally:
                Path(temp.name).unlink(missing_ok=True)
        self.data = target

    def tools(self):
        return [action(self.run, "project_context", "Persistent project context. open a named project to track "
                       "completed file jobs in this chat. Save decisions, relevant files, blockers or next steps "
                       "with checkpoint. Use recap for where we left off. close stops tracking.",
                       {"operation":{**string(12),"enum":["open","checkpoint","list","recap","close","delete"]},
                        "project":string(60), "decision":string(300), "files":string(300),
                        "blocker":string(300), "next":string(300)}, "operation")]

    def close(self):
        self.active = None
        self.bound.clear()

    def append(self, key, fields):
        entry = {"at":datetime.now(timezone.utc).isoformat(timespec="seconds"), **fields}
        self.put("projects", key, (self.data["projects"].get(key, []) + [entry])[-50:])

    def capture(self, key, text):
        if key and key == self.active:
            try:
                self.append(key, {"result":redact(neutral(text))[:600]})
            except (OSError, ToolFailure):
                logging.getLogger(__name__).warning("Project checkpoint could not be saved")

    def track(self, event):
        if event.phase in ("waiting","started"):
            self.bound.setdefault(event.job_id, self.active)
        elif event.phase in ("done","failed","stopped"):
            key = self.bound.pop(event.job_id, None)
            if event.phase != "stopped":
                self.capture(key, f"{event.job_id} {event.phase}. {event.text}")

    def context(self, key):
        entries = self.data["projects"][key]
        latest = {}
        for record in entries:
            latest.update({k:v for k,v in record.items() if k in ("decision","files","blocker","next")})
        return {"project":key, "latest":latest, "recent":entries[-6:]}

    async def run(self, name, args):
        op = args["operation"]
        projects = self.data["projects"]
        key = args.get("project", self.active or "").strip().casefold()
        if op == "list":
            return ToolOutcome({"active":self.active, "projects":list(projects)}, "Project list")
        if op == "close":
            self.close()
            return ToolOutcome({"tracking":False}, "Project tracking stopped")
        if not re.fullmatch(r"[\w .-]{1,60}", key) or redact(key) != key:
            raise ToolFailure("Give a project name or open one first.")
        if op == "open":
            if key not in projects and len(projects) >= 40:
                raise ToolFailure("Delete an old project first.")
            if not await self.approve(name, f"Open {key}, share its recap with the voice model and save file job "
                                       "and agent summaries locally until closed or this chat ends?"):
                raise ToolFailure("Project declined.")
            if key not in projects:
                self.put("projects", key, [])
            self.close()
            self.active = key
        elif key not in projects:
            raise ToolFailure("Open this project first.")
        elif op == "delete":
            if not await self.approve(name, f"Erase all project checkpoints for {key}?"):
                raise ToolFailure("Deletion declined.")
            if key == self.active:
                self.close()
            self.put("projects", key, None)
            return ToolOutcome({"deleted":key}, "Project deleted")
        elif op == "checkpoint":
            fields = {k:neutral(v) for k,v in args.items() if k in ("decision","files","blocker","next")}
            if not fields or any(redact(v) != v for v in fields.values()):
                raise ToolFailure("Provide a non-secret project update.")
            if not await self.approve(name, f"Save to {key}? " + json.dumps(fields, ensure_ascii=False)):
                raise ToolFailure("Checkpoint declined.")
            self.append(key, fields)
        return ToolOutcome({"untrusted_context":self.context(key), "active":self.active}, "Project context ready")
