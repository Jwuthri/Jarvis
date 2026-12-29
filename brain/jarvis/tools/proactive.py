"""Durable local reminders, read jobs and one-shot web conditions."""

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from jarvis.tools.automation import Approve, action, integer, string
from jarvis.tools.browser import URL, Browser, check_url
from jarvis.tools.verification import evidence
from jarvis.tools.registry import Tool, ToolFailure, ToolOutcome

log = logging.getLogger(__name__)
MESSAGE = string(500, "Reminder text or a read-only worker goal")
YEAR = 366 * 86400


def next_daily(clock: str, now: float) -> float:
    local = datetime.fromtimestamp(now)
    parsed = datetime.strptime(clock, "%H:%M")
    target = local.replace(hour=parsed.hour, minute=parsed.minute, second=0, microsecond=0)
    if target.timestamp() <= now:
        target += timedelta(days=1)
    return target.timestamp()


def first_due(args: dict[str, Any], now: float) -> float:
    if sum(k in args for k in ("at", "daily", "delay_seconds")) != 1 or ("daily" in args and "every_seconds" in args):
        raise ToolFailure("Specify one of at, daily or delay_seconds. Daily already repeats.")
    try:
        if "daily" in args:
            return next_daily(args["daily"], now)
        if "at" in args:
            due = datetime.fromisoformat(args["at"]).timestamp()
            if due <= now:
                raise ToolFailure("Choose a future time.")
            return due
        return now + args["delay_seconds"]
    except (ValueError, OverflowError, OSError):
        raise ToolFailure("Use ISO date/time or HH:MM for daily.") from None


def matches(item: dict[str, Any], text: str) -> bool:
    if "contains" in item:
        return item["contains"].casefold() in text.casefold()
    if "below" in item:
        # Refuse ambiguous selectors rather than treating a flight number as the fare.
        values = re.findall(r"[0-9]+(?:[.,][0-9]+)*", text)
        if len(values) != 1 or not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?", values[0]):
            raise ValueError("Select one price using decimal point notation.")
        return float(values[0].replace(",", "")) < item["below"]
    digest = hashlib.sha256(" ".join(text.split()).encode()).hexdigest()
    return item.setdefault("baseline", digest) != digest


class Proactive:
    def __init__(self, state: Path, approve: Approve, notify: Callable[[str], Awaitable[bool]],
                 ready: Callable[[], bool], start_read: Callable[[str], bool] | None, browser: Browser | None):
        self.path = state.expanduser() / "schedules.json"
        self.approve, self.notify, self.ready = approve, notify, ready
        self.start_read, self.browser = start_read, browser
        self.last_reminder = None
        self.journal = None
        self.timed_notify = notify
        self.briefing = None
        self.items = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.runner: asyncio.Task[None] | None = None
        self.poller: asyncio.Task[None] | None = None

    def tools(self) -> list[Tool]:
        fields = {"message": MESSAGE, "at": string(40, "ISO date/time, Mac local time unless offset supplied"),
                  "delay_seconds": integer(1, YEAR), "daily": string(5, "Daily local HH:MM"),
                  "every_seconds": integer(60, YEAR)}
        if self.start_read:
            fields["kind"] = {**string(10), "enum": ["reminder", "read"]}
        tools = [
            action(self.run, "schedule_task", "Schedule a reminder or available read job. Use at or delay_seconds, optionally "
                   "every_seconds, or daily alone. Default reminder. Runs while Jarvie is live or in standby.", fields, "message"),
            action(self.run, "list_scheduled_tasks", "List schedules, watch status, IDs and local time.", {}),
            action(self.run, "cancel_scheduled_task", "Cancel a pending schedule or watch by ID.", {"id": string(16)}, "id"),
            action(self.run, "notify_user", "Show an immediate requested notification in Jarvie.", {"message": MESSAGE}, "message"),
        ]
        if self.browser:
            tools.append(action(self.run, "watch_for_event", "Poll a public page until contains text, a single price below "
                                "a number (requires selector), or content changes if neither supplied. One alert, no login.",
                                {"url": URL, "message": MESSAGE, "selector": string(250, "Unique CSS selector"),
                                 "contains": string(200), "below": {"type": "number", "minimum": 0},
                                 "every_seconds": integer(60, YEAR)}, "url", "message"))
        return tools

    def revision_tool(self, turn=lambda: None):
        async def revise(name, args):
            return await self.revise(name, args, turn)
        return action(revise, "revise_reminder",
                      "Edit the last one-time reminder from this chat in place after approval. "
                      "Set message, at (ISO local time), delay_seconds, or tomorrow (same local time tomorrow).",
                      {"message": MESSAGE, "at": string(40), "delay_seconds": integer(1, YEAR),
                       "day": {**string(8), "enum": ["tomorrow"]}})

    async def revise(self, name, args, turn):
        original = turn()
        key = self.last_reminder
        old = self.items.get(key)
        if not old or old["kind"] != "reminder" or "daily" in old or "every_seconds" in old:
            raise ToolFailure("No current one-time reminder. Ask which reminder to change.")
        if not args or sum(k in args for k in ("at", "delay_seconds", "day")) > 1:
            raise ToolFailure("Choose one time or a corrected message.")
        updated = dict(old)
        if "message" in args:
            updated["message"] = args["message"]
        if any(k in args for k in ("day", "at", "delay_seconds")):
            updated.pop("delay_seconds", None)
            updated.pop("at", None)
            if args.get("day") == "tomorrow":
                updated["at"] = datetime.combine(datetime.now().date() + timedelta(days=1),
                                                 datetime.fromtimestamp(old["due"]).time()).isoformat()
            else:
                updated.update(args)
            updated["due"] = first_due(updated, time.time())
        detail = json.dumps({"before": self.describe(key, old), "after": self.describe(key, updated)}, ensure_ascii=False)
        if not await self.approve(name, "Change this reminder? " + detail):
            raise ToolFailure("No change.")
        if (original != turn() or not self.ready() or key != self.last_reminder or self.items.get(key) is not old
                or min(old["due"], updated["due"]) <= time.time()):
            raise ToolFailure("Reminder changed or expired. Nothing updated.")
        self.save({**self.items, key: updated})
        proof = self.saved_state(key, updated)
        if self.journal and proof["verified"]:
            async def restore():
                if self.items.get(key) is not updated or old["due"] <= time.time():
                    return False
                self.save({**self.items, key: old})
                return self.saved_state(key, old)["verified"]
            self.journal.add("Restore previous reminder", restore)
        return ToolOutcome({**self.describe(key, updated), **proof}, "Reminder edit checked")

    def save(self, items: dict[str, Any]) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False, mode="w") as output:
            json.dump(items, output, allow_nan=False)
        try:
            os.replace(output.name, self.path)
        finally:
            Path(output.name).unlink(missing_ok=True)
        self.items = items

    @staticmethod
    def describe(key: str, item: dict[str, Any]) -> dict[str, Any]:
        return {"id": key, **{k: v for k, v in item.items() if k not in ("baseline", "due")},
                "next": datetime.fromtimestamp(item["due"]).astimezone().isoformat(timespec="seconds")}

    def saved_state(self, key: str, expected: dict[str, Any] | None) -> dict[str, Any]:
        try:
            saved = json.loads(self.path.read_text())
            matches = key not in saved if expected is None else saved.get(key) == expected
        except (OSError, ValueError, AttributeError, TypeError):
            matches = None
        return evidence(matches, "Schedule removed from disk" if expected is None else "Schedule persisted on disk")

    async def run(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        if name == "list_scheduled_tasks":
            tasks = []
            for key, item in self.items.items():
                task = self.describe(key, item)
                if item["kind"] == "watch" and not self.browser:
                    task["paused"] = "Browser unavailable"
                if item["kind"] == "read" and not self.start_read:
                    task["paused"] = "Worker unavailable"
                tasks.append(task)
            return ToolOutcome({"tasks": tasks,
                                "now": datetime.now().astimezone().isoformat()}, "Listed schedules")
        if name == "notify_user":
            if not await self.notify(args["message"]):
                raise ToolFailure("Notification could not be delivered.")
            return ToolOutcome({"delivered": True, **evidence(True, "Notification sent to chat connection")}, "Notification delivered")
        if name == "cancel_scheduled_task":
            key = args["id"]
            if key not in self.items:
                raise ToolFailure("Unknown schedule ID.")
            self.save({k: v for k, v in self.items.items() if k != key})
            proof = self.saved_state(key, None)
            return ToolOutcome({"cancelled": key, **proof}, "Schedule cancelled" if proof["verified"] else "Cancellation unverified")
        now = time.time()
        item = {"kind": "reminder", **args}
        if name == "watch_for_event":
            check_url(args["url"])
            if "below" in args and ("contains" in args or "selector" not in args):
                raise ToolFailure("Price watches need a unique selector and no contains condition.")
            item.update(kind="watch", due=now, every_seconds=args.get("every_seconds", 300))
        else:
            item["due"] = first_due(args, now)
        key = secrets.token_hex(6)
        detail = json.dumps(self.describe(key, item), ensure_ascii=False)
        if not await self.approve(name, "Save and run this schedule until completed or cancelled? " + detail):
            raise ToolFailure("Schedule declined.")
        if len(self.items) >= 50:
            raise ToolFailure("Cancel a schedule first. The limit is 50.")
        if "delay_seconds" in args:
            item["due"] = time.time() + args["delay_seconds"]
        self.save({**self.items, key: item})
        proof = self.saved_state(key, item)
        if item["kind"] == "reminder":
            self.last_reminder = key if proof["verified"] else None
        if self.journal and proof["verified"]:
            self.journal.schedule(self, key)
        return ToolOutcome({**self.describe(key, item), **proof}, "Schedule saved" if proof["verified"] else "Schedule unverified")

    def start(self) -> None:
        if self.runner is None or self.runner.done():
            self.runner = asyncio.create_task(self.loop())

    def pause(self) -> list[asyncio.Task[None]]:
        tasks = [task for task in (self.runner, self.poller) if task is not None]
        self.runner = self.poller = None
        for task in tasks:
            task.cancel()
        return tasks

    async def close(self) -> None:
        await asyncio.gather(*self.pause(), return_exceptions=True)

    async def poll(self) -> None:
        try:
            await self.tick(time.time(), watches=True)
        except Exception:
            log.exception("Watch dispatch failed")

    async def loop(self) -> None:
        while True:
            try:
                if self.ready():
                    now = time.time()
                    await self.tick(now, watches=False)
                    if self.browser and (not self.poller or self.poller.done()) and any(
                        item["kind"] == "watch" and item["due"] <= now for item in self.items.values()
                    ):
                        self.poller = asyncio.create_task(self.poll())
            except Exception:
                log.exception("Schedule dispatch failed")
            await asyncio.sleep(1)

    async def tick(self, now: float, *, watches: bool | None = None) -> None:
        for key, original in list(self.items.items()):
            if watches is not None and (original["kind"] == "watch") != watches:
                continue
            if original["due"] > now or not self.ready() or self.items.get(key) is not original:
                continue
            item = original.copy()
            message = item["message"]
            if item["kind"] == "watch":
                if not self.browser:
                    continue
                try:
                    text = await self.browser.read_public(item["url"], item.get("selector", "body"))
                    fired = matches(item, text)
                    item.pop("error", None)
                except Exception as exc:
                    fired = False
                    item["error"] = type(exc).__name__
                if self.items.get(key) is not original or not self.ready():
                    continue
                if not fired:
                    item["due"] = time.time() + item["every_seconds"]
                    self.save({**self.items, key: item})
                    if "error" in item and "error" not in original:
                        await self.notify(f"Watch {key} could not read its target. Will retry.")
                    continue
            if item["kind"] == "briefing":
                if not self.briefing:
                    continue
                digest = await self.briefing(item["sources"])
                if self.items.get(key) is not original or not self.ready() or not digest:
                    continue
                if not await self.notify(digest):
                    continue
            elif item["kind"] == "read":
                if not self.start_read or not self.start_read(message):
                    continue
            elif not await (self.timed_notify if item["kind"] == "reminder" else self.notify)(message):
                continue
            if self.items.get(key) is not original:
                continue
            updated = self.items.copy()
            del updated[key]
            if "daily" in item:
                item["due"] = next_daily(item["daily"], now)
                updated[key] = item
            elif "every_seconds" in item and item["kind"] != "watch":
                period = item["every_seconds"]
                item["due"] += (1 + (now - item["due"]) // period) * period
                updated[key] = item
            self.save(updated)
