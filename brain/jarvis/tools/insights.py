"""Session-scoped visual context, approved relationship memory and voice-driven panels."""

import asyncio
import hashlib
import json
import math
import re
import time
from collections import deque
from datetime import datetime

from jarvis.tools.ambient import resolve
from jarvis.tools.automation import action, integer, string
from jarvis.tools.briefing import read, workspace_reads
from jarvis.tools.delegation import describe
from jarvis.tools.registry import ToolFailure, ToolOutcome
from jarvis.tools.visual_context import WindowReader
from jarvis.worker.redact import redact


def choices(*values):
    return {**string(32), "enum": list(values)}


def clean(value, maximum=80):
    if (
        not isinstance(value, str)
        or not value.strip()
        or not value.isprintable()
        or len(value) > maximum
        or redact(value) != value
    ):
        raise ToolFailure("Use short, plain labels without secrets.")
    return value.strip()


def evidence(value):
    return redact(" ".join(str(value).split()))[:360]


class WindowChanges:
    """Sample one approved window. Only redacted text deltas survive each sample."""

    def __init__(self, ready, denied):
        self.ready, self.denied = ready, denied
        self.task = None
        self.history = deque(maxlen=20)
        self.status = "off"
        self.previous = None
        self.seen = 0

    def stop(self):
        if self.task:
            self.task.cancel()
        self.task = self.previous = None
        self.history.clear()
        self.seen = 0
        self.status = "off"

    def record(self, lines):
        sample = tuple(dict.fromkeys(evidence(line)[:120] for line in lines[:80] if str(line).strip()))
        if self.previous is not None and sample != self.previous:
            added = [x for x in sample if x not in self.previous][:3]
            removed = [x for x in self.previous if x not in sample][:3]
            if added or removed:
                delta = " · ".join(["+ " + x for x in added] + ["− " + x for x in removed])
                self.seen = min(20, self.seen + 1)
                self.history.append([datetime.now().strftime("%H:%M:%S"), delta[:360]])
        self.previous = sample

    async def monitor(self, reader, minutes):
        end = time.monotonic() + minutes * 60
        try:
            while time.monotonic() < end and self.ready():
                await asyncio.sleep(3)
                if time.monotonic() >= end or not self.ready():
                    break
                lines = await asyncio.to_thread(reader.visible_lines)
                if not self.ready() or self.task is not asyncio.current_task():
                    return
                self.record(lines)
            self.status = "ended"
        except Exception:  # noqa: BLE001 - stop on any native capture or OCR failure
            self.status = "window unavailable"
        finally:
            if self.task is asyncio.current_task():
                self.previous = None
                self.task = None


class Insights:
    def __init__(
        self, store, client, approve, ready, publish, turn, *, mac=False, public=False, denied=frozenset()
    ):
        self.store, self.client, self.approve, self.ready, self.publish, self.turn = (
            store,
            client,
            approve,
            ready,
            publish,
            turn,
        )
        self.resolve = self.reader = None
        self.mac = mac
        self.window = WindowChanges(ready, denied)
        self.allowed = workspace_reads(client)
        if public:
            self.allowed.add("wikipedia")
        self.last = None
        if store:
            store.data.setdefault("relationships", {})

    def reset(self):
        self.window.stop()
        self.last = None

    def tools(self):
        tools = [
            action(
                self.run,
                "show_panel",
                "Display a chart or table in chat. rows is a JSON array of [label,value] pairs. "
                "Use inspect with index (1 based) for follow-ups such as the second one, or repeat to redisplay.",
                {
                    "operation": choices("chart", "table", "repeat", "inspect"),
                    "title": string(80),
                    "rows": string(4000),
                    "index": integer(1, 20),
                },
                "operation",
            )
        ]
        if self.store:
            tools.append(
                action(
                    self.run,
                    "knowledge_graph",
                    "Remember explicit relationships with link, remove via unlink, "
                    "or find connections with find. Source is an entity, target optional for find. Example Alice manages Apollo.",
                    {
                        "operation": choices("link", "unlink", "find"),
                        "source": string(80),
                        "relation": string(50),
                        "target": string(80),
                    },
                    "operation",
                    "source",
                )
            )
        if self.mac:
            tools.append(
                action(
                    self.run,
                    "screen_changes",
                    "Start a consented on-device visual watch. Give app name and a word "
                    "in its window title. Exclude request phrases like 'for changes' from title. changes reports changes since the last check. history gives all. stop clears observations.",
                    {
                        "operation": choices("start", "changes", "history", "status", "stop"),
                        "app": string(100),
                        "title": string(60),
                        "minutes": integer(1, 30),
                    },
                    "operation",
                )
            )
        if self.allowed:
            tools.append(
                action(
                    self.run,
                    "research_topics",
                    "Research and compare up to four topics across approved sources. "
                    "The result panel already displays all sources. Do not duplicate it. Give comma-separated topics and optionally comma-separated sources. Summarize evidence with source attribution, "
                    "flag disagreement and missing results. Sources: " + ", ".join(sorted(self.allowed)),
                    {"topics": string(400), "sources": string(180)},
                    "topics",
                )
            )
        return tools

    def check(self, turn):
        if not self.ready() or turn != self.turn():
            raise ToolFailure("Request changed or session ended.")

    async def consent(self, turn, name, detail):
        self.check(turn)
        if not await self.approve(name, detail):
            raise ToolFailure("Declined.")
        self.check(turn)

    async def display(self, turn, title, rows, kind="table", **extra):
        self.check(turn)
        card = {"title": title, "kind": kind, "rows": rows[:20]}
        if not await self.publish(card):
            raise ToolFailure("No connected display.")
        self.check(turn)
        self.last = card
        return ToolOutcome({"displayed": title, "untrusted_rows": card["rows"], **extra}, "Displayed " + title)

    async def run(self, name, args):
        turn = self.turn()
        self.check(turn)
        if name == "research_topics":
            return await self.research(turn, args)
        if name == "knowledge_graph":
            return await self.graph(turn, args)
        if name == "screen_changes":
            return await self.screen(turn, args)
        op = args["operation"]
        if op in ("repeat", "inspect"):
            if not self.last:
                raise ToolFailure("There is no current panel.")
            if op == "inspect":
                i = args.get("index", 0)
                if not 1 <= i <= len(self.last["rows"]):
                    raise ToolFailure("Ask which row the user means.")
                return ToolOutcome(
                    {"title": self.last["title"], "untrusted_row": self.last["rows"][i - 1]}, "Row selected"
                )
            return await self.display(turn, **self.last)
        try:
            rows = json.loads(args.get("rows", ""))
        except (ValueError, RecursionError):
            raise ToolFailure("Provide a JSON array of pairs.") from None
        if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
            raise ToolFailure("Use 1 to 20 rows.")
        pairs = []
        for row in rows:
            if not isinstance(row, list) or len(row) != 2:
                raise ToolFailure("Each row needs a label and value.")
            label, val = row
            if type(val) in (int, float):
                if not -1e12 <= val <= 1e12 or not math.isfinite(val):
                    raise ToolFailure("Number outside chart range.")
                val = str(val)
            elif op == "chart":
                raise ToolFailure("Charts require numeric values.")
            pairs.append([clean(label), clean(val, 360)])
        return await self.display(turn, clean(args.get("title")), pairs, op)

    async def graph(self, turn, args):
        if self.store.invalid:
            raise ToolFailure("Project storage needs repair.")
        edges = self.store.data["relationships"]
        if (
            not isinstance(edges, dict)
            or len(edges) > 500
            or not all(
                isinstance(edge, list)
                and len(edge) == 3
                and all(
                    isinstance(label, str)
                    and 0 < len(label) <= 80
                    and label.isprintable()
                    and redact(label) == label
                    for label in edge
                )
                for edge in edges.values()
            )
        ):
            raise ToolFailure("Saved relationships need repair.")
        src = clean(args["source"])
        dst = clean(args["target"]) if "target" in args else None
        op = args["operation"]
        if op != "find":
            rel = clean(args.get("relation"), 50)
            if not dst or dst.casefold() == src.casefold():
                raise ToolFailure("Choose two distinct entities.")
            edge = [src, rel, dst]
            key = hashlib.sha256(json.dumps(edge, ensure_ascii=False).casefold().encode()).hexdigest()
            if (key in edges) == (op == "link"):
                raise ToolFailure("Relationship already exists or is missing.")
            if op == "link" and len(edges) >= 500:
                raise ToolFailure("Remove a relationship first.")
            await self.consent(turn, "knowledge_graph", f"{op.title()} locally? {src} → {rel} → {dst}")
            self.store.put("relationships", key, edge if op == "link" else None)
            return ToolOutcome({"operation": op, "relationship": edge}, "Relationship updated")
        # Search both directions but preserve each assertion's original direction.
        queue = deque([(src.casefold(), [])])
        visited = {src.casefold()}
        found = []
        while queue:
            here, path = queue.popleft()
            if dst and here == dst.casefold():
                found = path
                break
            if len(path) >= 6:
                continue
            for edge in edges.values():
                a, _, b = edge
                if here not in (a.casefold(), b.casefold()):
                    continue
                if not dst:
                    found.append(edge)
                    continue
                other = b.casefold() if here == a.casefold() else a.casefold()
                if other not in visited:
                    visited.add(other)
                    queue.append((other, path + [edge]))
        if not found:
            return ToolOutcome({"connections": []}, "No saved connection")
        return await self.display(
            turn, "Connections", [[a, f"{r} → {b}"] for a, r, b in found], total=len(found)
        )

    async def screen(self, turn, args):
        op = args["operation"]
        watch = self.window
        if op == "stop":
            watch.stop()
            self.last = None
        elif op == "start":
            title = clean(args.get("title"), 60)
            target = await asyncio.to_thread(self.resolve or resolve, clean(args.get("app"), 100))
            if target.bundle in watch.denied:
                raise ToolFailure("Protected application.")
            minutes = args.get("minutes", 10)
            await self.consent(
                turn,
                "screen_changes",
                f"Watch {target.bundle} main window matching {title!r} for {minutes} minutes? "
                "All visible text may be read locally every 3 seconds, including private tabs. Last 20 changes stay in RAM. "
                "Requested reports go to chat and the voice model.",
            )
            reader = (self.reader or WindowReader)(target, title)
            lines = await asyncio.to_thread(reader.visible_lines)
            self.check(turn)
            watch.stop()
            watch.record(lines)
            watch.status = "watching"
            watch.task = asyncio.create_task(watch.monitor(reader, minutes))
        elif op in ("changes", "history"):
            rows = list(watch.history)
            if op == "changes":
                rows = rows[-watch.seen :] if watch.seen else []
            if rows:
                result = await self.display(turn, "Screen changes", rows, status=watch.status)
                watch.seen = 0
                return result
        return ToolOutcome(
            {"status": watch.status, "changes": len(watch.history), "unread": watch.seen}, "Screen watch"
        )

    async def research(self, turn, args):
        topics = list(dict.fromkeys(clean(x, 100) for x in args["topics"].split(",")))
        default = (
            "wikipedia"
            if "wikipedia" in self.allowed
            else ",".join(sorted(self.allowed - {"github_repo", "slack_history"})[:3])
        )
        sources = list(dict.fromkeys(s.strip() for s in args.get("sources", default).split(",")))
        if not set(sources) <= self.allowed or not 1 <= len(topics) <= 4 or len(topics) * len(sources) > 12:
            raise ToolFailure("Choose up to four topics and twelve enabled topic/source combinations.")
        await self.consent(
            turn,
            "research_topics",
            "Search each topic and share results with chat and the voice model? "
            + json.dumps({"topics": topics, "sources": sources}, ensure_ascii=False),
        )
        limit = asyncio.Semaphore(3)

        async def collect(topic, source):
            async with limit:
                self.check(turn)
                try:
                    async with asyncio.timeout(18):
                        if source == "wikipedia":
                            result = await encyclopedia(topic)
                        else:
                            data = await read(self.client, source, topic)
                            if "error" in data:
                                raise ToolFailure("Unavailable")
                            result = describe(source, data)
                    return [f"{topic} · {source}", evidence(result) or "No results"]
                except Exception:  # noqa: BLE001 - isolate each connector and omit private error details
                    return [f"{topic} · {source}", "Source unavailable"]

        rows = await asyncio.gather(*(collect(topic, source) for topic in topics for source in sources))
        return await self.display(
            turn, "Research", rows, unavailable=sum(v == "Source unavailable" for _, v in rows)
        )


async def encyclopedia(topic):
    import httpx

    async with httpx.AsyncClient(
        timeout=10,
        follow_redirects=False,
        headers={"User-Agent": "Jarvis/1.0 (https://github.com/Jwuthri/Jarvis)"},
    ) as client:
        response = await client.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrsearch": topic,
                "gsrlimit": 1,
                "prop": "extracts",
                "exintro": 1,
                "explaintext": 1,
                "exchars": 260,
            },
        )
        response.raise_for_status()
        pages = response.json().get("query", {}).get("pages", {})
        if not pages:
            return "No results"
        page = next(iter(pages.values()))
        return f"https://en.wikipedia.org/?curid={int(page['pageid'])} · {page['title']} · {page.get('extract', '')}"


def follow_up(text: str):
    """Whole-turn follow-ups only. No mutation without the ordinary approval card."""
    link = re.fullmatch(
        r'in my knowledge graph,? link ([\w-]+) to ([\w-]+) with the relationship "?([\w-]+)[.!" ]*',
        text.strip(),
        re.IGNORECASE,
    )
    if link:
        return "knowledge_graph", {
            "operation": "link",
            "source": link[1],
            "target": link[2],
            "relation": link[3],
        }
    text = text.strip().casefold().replace("’", "'").rstrip("?.! ")
    notes = re.fullmatch(
        r"(?:please )?research(?: and compare)? ([\w-]+(?: and [\w-]+){1,3}) "
        r"using only (?:my )?local notes?(?:[., ]+(?:show (?:the )?sources|identify missing evidence))?",
        text,
    )
    if notes:
        topics = notes[1].split(" and ")
        if len(set(topics)) == len(topics):
            return "research_topics", {"topics": ", ".join(topics), "sources": "note_read"}
    sources = re.fullmatch(
        r"(?:please )?research ([\w-]+) using only (.+?) and (.+?)(?:[., ]+show (?:both |the )?sources)?", text
    )
    if sources:
        workspace = {
            "my calendar": "calendar_agenda",
            "calendar": "calendar_agenda",
            "google drive": "drive_find",
            "drive": "drive_find",
            "notion": "notion_search",
            "gmail": "gmail_search",
        }
        pair = [workspace.get(sources[i]) for i in (2, 3)]
        if all(pair) and pair[0] != pair[1]:
            return "research_topics", {"topics": sources[1], "sources": ",".join(pair)}
    connection = re.fullmatch(
        r"how is ([\w .'-]{1,80}) connected to ([\w .'-]{1,80}) in my knowledge graph", text
    )
    if connection:
        return "knowledge_graph", {"operation": "find", "source": connection[1], "target": connection[2]}
    nearby = re.fullmatch(r"show (?:all )?connections for ([\w .'-]{1,80}) in my knowledge graph", text)
    if nearby:
        return "knowledge_graph", {"operation": "find", "source": nearby[1]}
    if text in {"show that again", "show the chart again", "show the table again"}:
        return "show_panel", {"operation": "repeat"}
    if (
        text in {"what changed", "what changed since i last looked", "what changed in the window i am watching"}
        or re.fullmatch(r"what changed on screen(?: since (?:the |my )?last check)?", text)
        or re.fullmatch(
            r"(?:read|show|tell me)(?: the)? (?:new|latest) (?:screen changes|changes on screen)", text
        )
    ):
        return "screen_changes", {"operation": "changes"}
    if text in {
        "are you still watching my screen",
        "check the status of the screen watch",
        "are you watching my screen",
        "is screen monitoring active",
    }:
        return "screen_changes", {"operation": "status"}
    if text in {"stop watching my screen", "stop the screen watch"}:
        return "screen_changes", {"operation": "stop"}
    if re.fullmatch(
        r"(?:actually[, ]+)?(?:make|move) (?:it|that|the reminder) (?:to )?tomorrow(?: instead)?", text
    ):
        return "revise_reminder", {"day": "tomorrow"}
    delay = re.fullmatch(
        r"(?:please )?(?:change|move|set) (?:my |the )?last reminder (?:to go off |to )?in (\d{1,3}) (minutes?|hours?)",
        text,
    )
    if delay and int(delay[1]) > 0:
        unit = 3600 if delay[2].startswith("hour") else 60
        return "revise_reminder", {"delay_seconds": int(delay[1]) * unit}
    row = re.fullmatch(
        r"(?:what about|tell me about|explain|read)(?: the)? (first|second|third|fourth|fifth) (?:one|row|item)",
        text,
    )
    if row:
        return "show_panel", {
            "operation": "inspect",
            "index": 1 + ["first", "second", "third", "fourth", "fifth"].index(row[1]),
        }
    return None
