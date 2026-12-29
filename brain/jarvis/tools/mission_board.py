"""Durable, bounded missions on explicitly approved workspace reads."""
import asyncio
import json
import logging
import os
import secrets
import tempfile
from pathlib import Path

from jarvis.memory import neutral
from jarvis.tools.automation import action, integer, string
from jarvis.tools.briefing import read, workspace_reads
from jarvis.tools.delegation import FIELDS, describe
from jarvis.tools.registry import ToolFailure, ToolOutcome
from jarvis.worker.redact import redact


class MissionBoard:
    def __init__(self, folder, client, approve, ready, notify):
        self.client, self.approve, self.ready, self.notify = client, approve, ready, notify
        self.allowed = workspace_reads(client)
        self.path = folder / "workspace-missions.json"
        self.running = {}
        self.rows = json.loads(self.path.read_text()) if self.path.exists() else {}
        for row in self.rows.values():
            if row["state"] == "running":
                row["state"] = "paused"

    def tools(self):
        if not self.allowed and not self.rows:
            return []
        return [action(self.run, "mission_board",
                       "Manage durable background research. start needs title and steps JSON, e.g. "
                       '[{"tool":"github_repo","value":"owner/repo"},{"tool":"note_read","value":"topic"}]. '
                       "Reads run in order. Failed steps pause, resume retries only unfinished work. "
                       "budget is the max number of step attempts including resumes. Tools: " + ", ".join(sorted(self.allowed)),
                       {"operation": {**string(10), "enum": ["list", "show", "start", "resume", "pause", "cancel", "delete"]},
                        "id": string(12), "title": string(80), "steps": string(2200), "budget": integer(1, 16)},
                       "operation")]

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False) as output:
            try:
                json.dump(self.rows, output)
                output.flush()
                os.fsync(output.fileno())
                os.replace(output.name, self.path)
            finally:
                Path(output.name).unlink(missing_ok=True)

    def validate(self, steps):
        if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
            raise ToolFailure("Use 1 to 8 ordered reads.")
        for step in steps:
            # Accept the voice workflow schema only for the same single literal read.
            if isinstance(step, dict) and isinstance(step.get("tool"), str):
                tool = step["tool"].removeprefix("workspace/").removeprefix("workspace.")
                step["tool"] = tool
                if step.get("server") == "workspace":
                    del step["server"]
                args = step.get("args")
                if (set(step) == {"tool", "args"} and tool in FIELDS and isinstance(args, dict)
                        and set(args) in ({FIELDS[tool]}, {"value"})):
                    step["value"] = next(iter(step.pop("args").values()))
            if (not isinstance(step, dict) or set(step) != {"tool", "value"}
                    or not isinstance(step["tool"], str) or step["tool"] not in self.allowed
                    or not isinstance(step["value"], str) or not 1 <= len(step["value"].strip()) <= 140
                    or not step["value"].isprintable()):
                raise ToolFailure("Each step needs one enabled workspace read and a short literal value.")

    def pause(self):
        for key, task in list(self.running.items()):
            if self.rows[key]["state"] == "running":
                self.rows[key]["state"] = "paused"
            task.cancel()
        if self.running:
            try:
                self.save()
            except OSError:
                # Never interrupt STOP. Persisted running rows load as paused.
                logging.getLogger(__name__).warning("Could not checkpoint paused missions")

    async def close(self):
        self.pause()
        await asyncio.gather(*list(self.running.values()), return_exceptions=True)

    async def execute(self, key):
        row = self.rows[key]
        try:
            for step in row["steps"][len(row["results"]):]:
                if not self.ready() or row["attempts"] >= row["budget"]:
                    row["state"] = "paused"
                    break
                row["attempts"] += 1
                self.save()
                data = await read(self.client, step["tool"], step["value"])
                if row["state"] != "running" or not self.ready() or "error" in data:
                    if row["state"] == "running":
                        row["state"] = "paused"
                    break
                summary = redact(neutral(describe(step["tool"], data)))[:500]
                row["results"].append(summary)
                self.save()
            else:
                row["state"] = "completed"
        except asyncio.CancelledError:
            raise
        except Exception:
            row["state"] = "paused"
        self.save()
        if self.ready():
            await self.notify(f'{key} {row["title"]} {row["state"]}. ' + ". ".join(row["results"])[:1500])

    @staticmethod
    def status(key, row):
        return dict(id=key, title=row["title"], state=row["state"], completed=len(row["results"]),
                    total=len(row["steps"]), attempts=row["attempts"], budget=row["budget"])

    async def run(self, name, args):
        op = args["operation"]
        if not self.ready():
            raise ToolFailure("Mission board unavailable.")
        if op == "list":
            return ToolOutcome({"missions": [self.status(k, v) for k, v in self.rows.items()]}, "Mission dashboard")
        key = args.get("id")
        if op == "start":
            if len(self.rows) >= 30:
                raise ToolFailure("Delete an old mission first.")
            try:
                steps = json.loads(args["steps"])
            except (KeyError, ValueError, RecursionError):
                raise ToolFailure("Provide a JSON array of reads.") from None
            self.validate(steps)
            if not args.get("title") or redact(args["steps"] + " " + args["title"]) != args["steps"] + " " + args["title"]:
                raise ToolFailure("Give a title and omit secrets.")
            key = secrets.token_hex(4)
            row = dict(title=neutral(args["title"]), steps=steps, state="paused", results=[],
                       budget=args.get("budget", min(16, 2 * len(steps))), attempts=0)
        elif key not in self.rows:
            raise ToolFailure("Choose an ID from the mission dashboard.")
        else:
            row = self.rows[key]
        if op == "show":
            return ToolOutcome({"id": key, "untrusted_mission": row}, "Mission details")
        if op in ("pause", "cancel"):
            if row["state"] not in ("running", "paused"):
                raise ToolFailure("Mission already ended.")
            row["state"] = "paused" if op == "pause" else "cancelled"
            if key in self.running:
                self.running[key].cancel()
        elif op == "delete":
            if key in self.running or not await self.approve(name, f"Delete saved mission {key} and its results?"):
                raise ToolFailure("Pause first or confirm deletion.")
            del self.rows[key]
            self.save()
            return ToolOutcome({"deleted": key}, "Mission deleted")
        elif op in ("start", "resume"):
            if row["state"] != "paused" or key in self.running or len(self.running) >= 3:
                raise ToolFailure("Only paused missions can resume. Limit three active missions.")
            self.validate(row["steps"])
            budget = args.get("budget", row["budget"])
            if budget < row["attempts"] + len(row["steps"]) - len(row["results"]):
                raise ToolFailure("Increase the attempt budget to cover remaining reads.")
            detail = json.dumps(dict(title=row["title"], remaining=row["steps"][len(row["results"]):],
                                     total_attempt_budget=budget), ensure_ascii=False)
            if not await self.approve(name, "Run and save these reads and results locally? " + detail) or not self.ready():
                raise ToolFailure("Mission declined or stopped.")
            row.update(state="running", budget=budget)
            self.rows[key] = row
            self.save()
            task = self.running[key] = asyncio.create_task(self.execute(key))
            def finished(done):
                self.running.pop(key, None)
                if not done.cancelled() and done.exception():
                    if row["state"] == "running":
                        row["state"] = "paused"
                    logging.getLogger(__name__).warning("Mission checkpoint or delivery failed for %s", key)

            task.add_done_callback(finished)
            return ToolOutcome(self.status(key, row), "Mission started")
        self.save()
        return ToolOutcome(self.status(key, row), "Mission updated")
