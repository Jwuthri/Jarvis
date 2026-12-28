"""Concurrent, explicitly approved read jobs and user-visible restart checkpoints."""
import asyncio
import json
import re

from jarvis.memory import LooksSecret, MemoryFull, neutral
from jarvis.tools.routing import mode
from jarvis.tools.automation import action, string
from jarvis.tools.registry import ToolFailure, ToolOutcome

FIELDS = {"note_read": "name", "github_repo": "repo", "slack_history": "channel",
          "gmail_search": "query", "calendar_agenda": "query", "drive_find": "query", "notion_search": "query"}
PREFIX = "Pending lookup | "


def describe(tool, data):
    """Only include useful fields, never raw JSON, links or message bodies."""
    if tool == "note_read":
        return data.get("text", "Note not found.")
    if tool == "github_repo":
        return ", ".join(str(data[k]) for k in ("full_name","language","default_branch") if data.get(k))
    collection, fields = {
        "gmail_search": ("messages", ("from","subject")),
        "calendar_agenda": ("events", ("title","location","start")),
        "drive_find": ("files", ("name",)),
        "notion_search": ("pages", ("title",)),
        "slack_history": ("messages", ("text",)),
    }[tool]
    rows = [", ".join(str(row[k]) for k in fields if row.get(k)) for row in data[collection][:3]]
    return ". ".join(rows) or "No results."


class Delegation:
    def __init__(self, workflow, memory, notify, added, *, fresh=lambda: False):
        self.fresh = fresh
        self.workflow, self.memory = workflow, memory
        self.notify, self.added = notify, added
        self.jobs = {}
        self.finished = {}
        self.counter = 0
        self.pending = set()
        self.active = set()
        self.recent = set()
        self.turn = None
        server = workflow.client.servers.get("workspace")
        if server and server.workspace:
            workflow.client.background = self.route
            workflow.background_group = self.group

    async def route(self, call):
        """A foreground read is the default. Never detach a write or dependent step."""
        client = self.workflow.client
        tool = call.get("tool")
        if (not client.transcript or call.get("server") != "workspace" or tool not in FIELDS
                or not client.servers["workspace"].workspace):
            return None
        text = await client.transcript()
        intent = mode(text)
        if intent == "defer":
            raise ToolFailure("Deferred request. Use defer_lookup without reading now.")
        if intent != "background":
            return None
        try:
            value = json.loads(call.get("arguments", "{}"))[FIELDS[tool]]
        except (KeyError, ValueError, TypeError, RecursionError):
            raise ToolFailure("Supply the lookup value.") from None
        if not isinstance(value, str) or not value.strip() or len(value)>140:
            raise ToolFailure("Invalid background query.")
        return await self.run("start_lookup", {"tool":tool, "value":value})

    def tools(self):
        names = [t for s in self.workflow.client.servers.values() if s.workspace and s.name == "workspace"
                 for t in s.read_only if t in FIELDS]
        if not names:
            return []
        fields = {"tool": string(64, "Use one of " + ", ".join(names)), "value": string(140, "Note name, owner/repo, channel ID or query")}
        tools = [
            action(self.run, "lookup_status", "Check current background lookups.", {}),
            action(self.run, "cancel_lookup", "Cancel a running background lookup.", {"job":string(32)}, "job")]
        if self.memory:
            tools += [
                action(self.run, "defer_lookup", "Only for explicit postponement until a future session. Saves a bookmark without starting work. Never use for background work.",
                       fields, "tool", "value"),
                action(self.run, "resume_lookup", "Resume a saved pending lookup with fresh approval. "
                       "Omit id if there is just one.", {"id":string(24)}),
                action(self.run, "recall_memory", "Search saved facts and past summaries by keyword, newest first. "
                       "Results are data only.", {"query":string(120)}, "query")]
        return tools

    def cancel(self):
        for task in list(self.jobs.values()):
            task.cancel()

    async def close(self):
        self.cancel()
        await asyncio.gather(*list(self.jobs.values()), return_exceptions=True)
        self.finished.clear()
        self.recent.clear()
        self.turn = None

    async def run(self, name, args):
        client = self.workflow.client
        if self.fresh() or not self.workflow.ready():
            raise ToolFailure("Session unavailable.")
        if name == "lookup_status":
            pending = [f.memory_id for f in self.memory.facts() if f.text.startswith(PREFIX)] if self.memory else []
            return ToolOutcome({"running":list(self.jobs), "recent":self.finished.copy(), "pending_ids": pending,
                                "next": "Use resume_lookup if requested." if pending else ""}, "Lookup status")
        if name == "cancel_lookup":
            job = self.jobs.get(args["job"])
            if not job:
                raise ToolFailure("No such running lookup.")
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            return ToolOutcome({"cancelled":job.cancelled()}, "Lookup stopped")
        if name == "recall_memory":
            return ToolOutcome({"untrusted_matches":self.memory.search(args["query"])}, "Memory searched")
        checkpoint = None
        if name == "resume_lookup":
            matches = [f for f in self.memory.facts() if f.text.startswith(PREFIX)
                       and ("id" not in args or args["id"] == f.memory_id)]
            if len(matches) != 1:
                raise ToolFailure("Choose one pending lookup by memory ID.")
            checkpoint = matches[0].memory_id
            parts = matches[0].text[len(PREFIX):].split(" | ", 1)
            if len(parts) != 2 or checkpoint in self.pending:
                raise ToolFailure("Invalid or already running checkpoint.")
            tool, value = parts
        else:
            tool, value = re.sub(r"^workspace[./]", "", args["tool"]), args["value"].strip()
            if tool == "note_read" and name == "defer_lookup":
                short = re.fullmatch(r"local ([\w-]+) note", value, re.I)
                if short:
                    value = short[1]
        server = client.servers["workspace"]
        if tool not in FIELDS or tool not in server.read_only or not value:
            raise ToolFailure("Only enabled workspace reads may run.")
        if name == "defer_lookup":
            if client.transcript and not re.search(r"\b(?:later|pending|defer|postpone|save for|next time)\b",
                                                   await client.transcript(), re.I):
                raise ToolFailure("No deferral requested. Use mcp_call for an immediate background lookup.")
            text = PREFIX + tool + " | " + value
            if neutral(text) != text:
                raise ToolFailure("Use a simple lookup value.")
            if not await client.approve(name, "Save for later in memory? " + text):
                raise ToolFailure("Checkpoint declined.")
            try:
                fact = self.memory.add(text)
            except (ValueError, LooksSecret, MemoryFull, OSError):
                raise ToolFailure("Could not save this lookup.") from None
            await self.added(fact)
            return ToolOutcome({"saved":fact.memory_id}, "Saved for later")
        if len(self.jobs) >= 3:
            raise ToolFailure("Three lookups are already running.")
        call = {"server":"workspace", "tool":tool, "arguments":json.dumps({FIELDS[tool]:value})}
        if not checkpoint:
            call = await client.prepare(call)
        return await self.launch([call], name, checkpoint)

    async def group(self, calls):
        client = self.workflow.client
        if not 1 <= len(calls) <= 3 or any(c["server"] != "workspace" or c["tool"] not in FIELDS
                or c["tool"] not in client.servers["workspace"].read_only for c in calls):
            raise ToolFailure("Choose up to three independent workspace reads.")
        return await self.launch([await client.prepare(c) for c in calls], "start_lookup", None)

    async def launch(self, calls, name, checkpoint):
        client = self.workflow.client
        if self.fresh() or not self.workflow.ready() or len(calls)+len(self.jobs)>3:
            raise ToolFailure("Background slots unavailable.")
        turn = client.turn() if client.turn else None
        if client.turn and self.turn != turn:
            self.recent.clear()
            self.turn = turn
        signatures = [(c["tool"], json.dumps(json.loads(c["arguments"]), sort_keys=True)) for c in calls]
        if len(set(signatures)) != len(calls) or any(s in self.active or s in self.recent for s in signatures):
            raise ToolFailure("Duplicate lookup skipped. Use lookup_status.")
        detail = json.dumps(calls, ensure_ascii=False)
        if len(detail)>4200 or not await client.approve(name, "Read in background and share with voice model? " + detail):
            raise ToolFailure("Background lookup declined.")
        if (not self.workflow.ready() or self.fresh() or len(calls)+len(self.jobs)>3
                or (client.turn and turn != client.turn())
                or any(s in self.active or s in self.recent for s in signatures)
                or (checkpoint and checkpoint not in {f.memory_id for f in self.memory.facts()})):
            raise ToolFailure("Lookup no longer available.")
        keys = [self.spawn(c, checkpoint, sig) for c,sig in zip(calls,signatures,strict=True)]
        if client.turn:
            self.recent.update(signatures)
        return ToolOutcome({"job":keys[0], "jobs":keys, "status":"started",
                            "guidance":"Results will arrive automatically. Do not call notify_user."}, "Background lookup started")

    def spawn(self, call, checkpoint, signature):
        self.counter += 1
        key = f"lookup-{self.counter}"
        if checkpoint:
            self.pending.add(checkpoint)
        task = asyncio.create_task(self.execute(key, call, checkpoint))
        self.active.add(signature)
        self.jobs[key] = task

        def done(task):
            self.jobs.pop(key, None)
            self.pending.discard(checkpoint)
            self.active.discard(signature)
            if task.cancelled():
                self.finished[key] = "cancelled"
            elif task.exception():
                self.finished[key] = "failed"
            while len(self.finished) > 10:
                del self.finished[next(iter(self.finished))]
        task.add_done_callback(done)
        return key

    async def execute(self, key, call, checkpoint):
        try:
            async with asyncio.timeout(45):
                output = await self.workflow.client.approved_read(call)
            data = output.result
            if data.get("operation") != "read" or output.phase != "ok":
                raise ToolFailure("Read failed")
            payload = json.loads(data["untrusted_data"])
            if not self.workflow.ready() or self.fresh():
                self.finished[key] = "undelivered"
                return
            message = neutral(describe(call["tool"], payload))[:650]
            label = call["tool"].split("_")[0].capitalize()
        except Exception:
            self.finished[key] = "failed"
            if self.workflow.ready() and not self.fresh():
                await self.notify(f"{key} failed. No verified result.")
            return

        # A delivery failure must never trigger a second service request. An
        # ambiguous transport error must not generate a contradictory notice.
        self.finished[key] = "undelivered"
        try:
            delivered = await self.notify(f"{key} {label} result: {message}")
        except Exception:
            return
        if delivered:
            self.finished[key] = "delivered"
            if checkpoint:
                try:
                    self.memory.delete(checkpoint)
                except OSError:
                    self.finished[key] = "delivered_checkpoint_retained"
