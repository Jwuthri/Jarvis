"""Bounded, consent-scoped search and daily summaries."""
import asyncio
import glob
import json
import threading
from datetime import datetime
from pathlib import Path

from jarvis.memory import neutral
from jarvis.tools.automation import action, string
from jarvis.tools.delegation import FIELDS
from jarvis.tools.registry import ToolFailure, ToolOutcome
from jarvis.worker.fs_tools import find_files
from jarvis.worker.policy import ReadPolicy
from jarvis.worker.redact import redact


def workspace_reads(client):
    server = client and client.servers.get("workspace")
    return set(server.read_only).intersection(FIELDS) if server and server.workspace else set()


async def read(client, tool, value):
    call = {"server": "workspace", "tool": tool, "arguments": json.dumps({FIELDS[tool]: value})}
    try:
        async with asyncio.timeout(25):
            response = (await client.approved_read(call)).result
        if "error" not in response:
            data = json.loads(response.get("untrusted_data") or response["untrusted_output"])
            if isinstance(data, dict):
                return data
    except (TimeoutError, ToolFailure, KeyError, ValueError, TypeError, OSError):
        pass
    return {"error": "Source unavailable"}


def agenda(events, today):
    lines, intervals = [], []
    for event in events:
        try:
            raw = event["start"]
            start = datetime.fromisoformat(raw).astimezone()
            if start.date() != today:
                continue
            title = neutral(str(event.get("title") or "Untitled"))[:120]
            lines.append(f"{start:%H:%M} {title}" if "T" in raw else f"All day {title}")
            if "T" in raw and event.get("end"):
                end = datetime.fromisoformat(event["end"]).astimezone()
                for a, b, name in intervals:
                    if a < end and start < b:
                        lines.append(f"Conflict between {name} and {title}")
                intervals.append((start, end, title))
        except (ValueError, KeyError, TypeError):
            lines.append("Event time unavailable")
    return lines


class Briefing:
    def __init__(self, client, memory, roots, proactive, approve, ready):
        self.client, self.memory, self.proactive = client, memory, proactive
        self.policy = ReadPolicy(list(roots), Path.home()) if roots else None
        self.approve, self.ready = approve, ready
        self.reads = workspace_reads(client)
        self.daily = sorted(self.reads.intersection({"calendar_agenda", "gmail_search"}))
        if proactive:
            self.daily.append("reminders")
            proactive.briefing = self.digest

    def tools(self):
        tools = []
        sources = self.reads.intersection({"gmail_search", "drive_find", "notion_search", "calendar_agenda"})
        if sources or self.policy or self.memory:
            tools.append(action(self.run, "universal_search",
                                "Find matching local filenames, saved memories and connected workspace items. "
                                "Use a short literal keyword. Optional gmail_query for sender, date or attachment filters.",
                                {"query": string(120), "gmail_query": string(200)}, "query"))
        if self.daily:
            tools.append(action(self.run, "daily_briefing", "Summarize today's upcoming events, conflicts, important unread "
                                "mail and reminders. Omit daily for now. Supply daily HH:MM only to schedule.",
                                {"daily": string(5)} if self.proactive else {}))
        return tools

    async def files(self, query):
        cancel = threading.Event()
        try:
            results = []
            for root in self.policy.roots:
                if not self.ready():
                    raise ToolFailure("Search stopped.")
                try:
                    result = await asyncio.to_thread(find_files, self.policy, "*" + glob.escape(query) + "*",
                                                     str(root), cancel=cancel, max_results=5, budget_s=1)
                    results.append(redact(result)[:800])
                except Exception:
                    results.append("Folder unavailable")
            return results
        finally:
            cancel.set()

    async def digest(self, sources):
        if not self.ready():
            return None
        queries = {"calendar_agenda": "", "gmail_search": "is:important is:unread newer_than:1d"}
        names = [s for s in sources if s in queries and s in self.daily]
        results = await asyncio.gather(*(read(self.client, s, queries[s]) for s in names))
        if not self.ready():
            return None
        today = datetime.now().date()
        lines = [f"Briefing for {today}"]
        for source in sources:
            if source not in self.daily:
                lines.append(source + " unavailable")
        for name, data in zip(names, results):
            if "error" in data:
                lines.append(name + " unavailable")
            elif name == "calendar_agenda":
                lines.extend(agenda(data.get("events", []), today) or ["No upcoming events found today"])
            else:
                lines.extend([f"Unread from {m.get('from', '?')}: {m.get('subject', '')}"
                              for m in data.get("messages", [])[:3]] or ["No recent important unread mail found"])
        if "reminders" in sources and self.proactive:
            pending = sorted((v["due"], v["message"]) for v in self.proactive.items.values()
                             if v["kind"] == "reminder" and datetime.fromtimestamp(v["due"]).date() == today)
            lines.extend([f"{datetime.fromtimestamp(t):%H:%M} reminder {msg}" for t, msg in pending[:5]]
                         or ["No pending reminders today"])
        return redact(neutral(". ".join(lines)))[:2000]

    async def run(self, name, args):
        if name == "daily_briefing":
            if "daily" in args:
                return await self.proactive.run("schedule_task", dict(args, kind="briefing",
                    message="Daily briefing. Read these sources every day and announce in chat",
                    sources=self.daily))
            if not await self.approve(name, "Read today's briefing from " + ", ".join(self.daily)):
                raise ToolFailure("Briefing declined.")
            digest = await self.digest(self.daily)
            if not digest:
                raise ToolFailure("Briefing stopped.")
            return ToolOutcome({"untrusted_briefing": digest}, "Briefing ready")

        query = args["query"].strip()
        queries = {s: args.get("gmail_query", query) if s == "gmail_search" else query
                   for s in sorted(self.reads.intersection({"gmail_search", "drive_find", "notion_search", "calendar_agenda"}))}
        if "gmail_query" in args and "gmail_search" not in queries:
            raise ToolFailure("Gmail is unavailable.")
        scope = {**queries, **({"memory": query} if self.memory else {}),
                 **({"local filenames": query} if self.policy else {})}
        if not await self.approve(name, json.dumps(scope, ensure_ascii=False)) or not self.ready():
            raise ToolFailure("Search declined or stopped.")
        jobs = {s: read(self.client, s, q) for s, q in queries.items()}
        if self.policy:
            jobs["files"] = self.files(query)
        found = dict(zip(jobs, await asyncio.gather(*jobs.values())))
        if self.memory:
            found["memory"] = self.memory.search(query)
        if not self.ready():
            raise ToolFailure("Search stopped.")
        return ToolOutcome({"untrusted_matches": {k: redact(json.dumps(v, ensure_ascii=False))[:1800]
                                                   for k, v in found.items()}}, "Search complete")
