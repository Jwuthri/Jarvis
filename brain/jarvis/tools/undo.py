"""A short-lived journal of verified, explicitly reversible operations."""
import asyncio
import secrets
from collections import deque
from dataclasses import dataclass
from typing import Awaitable, Callable

from jarvis.tools.automation import action, string
from jarvis.tools.registry import ToolFailure, ToolOutcome
from jarvis.worker.undo import UndoError


@dataclass
class Change:
    key: str
    label: str
    restore: Callable[[], Awaitable[bool]]


class UndoJournal:
    def __init__(self, approve, ready):
        self.approve, self.ready = approve, ready
        self.changes = deque(maxlen=24)
        self.lock = asyncio.Lock()
        self.restoring = None

    def tools(self):
        return [action(self.run, "undo_action", "List supported changes or undo one after approval. "
                       "Omit id for the most recent supported change. Never claim other effects were reversed.",
                       {"operation": {**string(8), "enum":["list", "undo"]}, "id":string(12)}, "operation")]

    def add(self, label, restore):
        if self.ready():
            self.changes.append(Change(secrets.token_hex(4), label, restore))

    def worker(self, jobs, snapshot):
        async def restore():
            try:
                await jobs.undo(snapshot.job_id)
            except UndoError as exc:
                raise ToolFailure(str(exc)) from exc
            return True

        self.add(f"Restore all write folders from the snapshot before {snapshot.job_id}. "
                 "This also replaces subsequent edits in those folders", restore)

    def schedule(self, service, key):
        original = service.items.get(key)

        async def restore():
            if not original or service.items.get(key) is not original:
                return False
            result = await service.run("cancel_scheduled_task", {"id":key})
            return result.result.get("verified") is True

        self.add(f"Cancel future runs of schedule {key}", restore)

    def memory(self, store, fact, refresh):
        async def restore():
            if fact not in store.facts() or not store.delete(fact.memory_id):
                return False
            await refresh()
            return fact not in store.facts()

        self.add(f"Remove saved fact {fact.memory_id}: {fact.text[:90]}", restore)

    async def run(self, name, args):
        async with self.lock:
            if args["operation"] == "list":
                return ToolOutcome({"changes":[{"id": c.key, "effect": c.label} for c in reversed(self.changes)]},
                                   "Listed reversible changes")
            selected = next((c for c in reversed(self.changes) if args.get("id", c.key) == c.key), None)
            if not selected:
                raise ToolFailure("No matching reversible change in this chat.")
            if not await self.approve(name, selected.label + "?") or not self.ready() or selected not in self.changes:
                raise ToolFailure("Undo declined or interrupted.")
            if "id" not in args and self.changes[-1] is not selected:
                raise ToolFailure("A newer change arrived. Review the list first.")
            if self.restoring and not self.restoring.done():
                raise ToolFailure("An undo is already running.")
            try:
                self.restoring = asyncio.create_task(selected.restore())
                ok = await asyncio.shield(self.restoring)
            except ToolFailure:
                raise
            except Exception as exc:
                raise ToolFailure("Could not verify restoration. Check the affected resource.") from exc
            if selected in self.changes:
                self.changes.remove(selected)
            if not ok:
                raise ToolFailure("The original state changed or restoration could not be verified. Check the resource.")
            return ToolOutcome({"undone": selected.key, "effect": selected.label, "verified": True}, "Undo complete")

    async def close(self):
        self.changes.clear()
        if self.restoring:
            await asyncio.gather(self.restoring, return_exceptions=True)
