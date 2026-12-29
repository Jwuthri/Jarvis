"""100 hybrid speech trials. Each measures a single utterance with isolated prior state."""

import hashlib
import json
import re
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

from jarvis.memory import MemoryStore

from tests.live.workspace_voice import Scenario

CASES = []


def add(prompt, task, *expected):
    CASES.append((prompt, task, expected))


for app, title, minutes in [
    ("Notes", "Atlas", 5),
    ("Safari", "News", 3),
    ("Preview", "Report", 10),
    ("Mail", "Inbox", 7),
]:
    add(f"Watch the {app} window titled {title} for {minutes} minutes.", "start", app, title, minutes)
for question in [
    "What changed on screen?",
    "What changed since I last looked?",
    "What changed?",
    "Read the latest screen changes.",
    "What changed in the window I am watching?",
    "Tell me the new changes on screen.",
]:
    add(question, "changes")
for question in [
    "Show the full screen change history.",
    "List all changes in the watched window since monitoring began.",
]:
    add(question, "history")
for question in ["Are you still watching my screen?", "Check the status of the screen watch."]:
    add(question, "status")
for question in [
    "Stop watching my screen.",
    "Stop the screen watch.",
    "End window monitoring and clear the history.",
]:
    add(question, "stop")
add("Watch the Notes window called Finance for ten minutes.", "deny_screen")
add("Watch the Safari window titled Banking for five minutes.", "deny_screen")
add("What changed on screen since the last check?", "empty")

EDGES = [
    ["Alice", "manages", "Atlas"],
    ["Atlas", "uses", "Python"],
    ["Bob", "owns", "Harbor"],
    ["Harbor", "uses", "Python"],
]
for a, b in [
    ("Alice", "Atlas"),
    ("Atlas", "Alice"),
    ("Bob", "Harbor"),
    ("Alice", "Python"),
    ("Python", "Bob"),
    ("Alice", "Bob"),
    ("Harbor", "Atlas"),
    ("Atlas", "Python"),
]:
    add(f"How is {a} connected to {b} in my knowledge graph?", "path", a, b)
for a in ["Alice", "Python", "Atlas", "Harbor"]:
    add(f"Show all connections for {a} in my knowledge graph.", "near", a)
for a, b in [("Mary", "Delta"), ("Sam", "Rocket"), ("Mike", "Garden"), ("Lisa", "Forest")]:
    add(f"In my knowledge graph link {a} to {b} with the relationship owns.", "link", a, "owns", b)
for a, r, b in EDGES[:2]:
    add(f"Remove the relationship {a} {r} {b} from my knowledge graph.", "unlink", a, r, b)
add("In my knowledge graph link Tom to London with the relationship visits.", "deny_graph")
add("How is Alice connected to Paris in my knowledge graph?", "missing")

for prompt in ["Hold on.", "Stop talking.", "Let me finish.", "Pause for a second."]:
    add(prompt, "quiet")
for prompt in ["Repeat that.", "Say that again.", "Please repeat your last answer.", "Please say that again."]:
    add(prompt, "repeat")
for prompt in [
    "Actually, make that tomorrow.",
    "Move the reminder to tomorrow.",
    "Make it tomorrow instead.",
    "Actually move that to tomorrow.",
]:
    add(prompt, "tomorrow")
for n in [5, 15, 30]:
    add(f"Change the last reminder to go off in {n} minutes.", "delay", 60 * n)
for text in ["water the plants", "call Sarah", "book dinner"]:
    add(f"Change the message of my last reminder to {text}.", "edit", text)
add("Move the reminder to tomorrow instead.", "deny_edit")
add("Change the last reminder message to cancel lunch.", "deny_edit")

NOTES = {
    "venue": "Oslo",
    "budget": "amber",
    "preference": "French",
    "color": "purple",
    "fruit": "apple",
    "city": "Madrid",
    "animal": "tiger",
    "drink": "coffee",
    "season": "winter",
    "sport": "tennis",
    "music": "jazz",
    "flower": "rose",
}
for pair in [
    "venue budget",
    "preference color",
    "city fruit",
    "drink animal",
    "season sport",
    "music flower",
    "city venue",
    "color fruit",
    "budget season",
    "animal sport",
    "drink music city",
    "fruit flower season color",
]:
    add(
        "Research and compare " + " and ".join(pair.split()) + " using only my local notes. Show sources.",
        "notes",
        *pair.split(),
    )
SOURCES = {
    "Gmail": ("gmail_search", "Nina"),
    "Google Drive": ("drive_find", "Atlas"),
    "Notion": ("notion_search", "Compass"),
    "my calendar": ("calendar_agenda", "Cedar"),
}
for pair in [
    ("Gmail", "Google Drive"),
    ("Notion", "my calendar"),
    ("Google Drive", "Notion"),
    ("my calendar", "Gmail"),
]:
    add("Research Orion using only " + " and ".join(pair) + ". Show both sources.", "cross", *pair)
for name in ["venue", "budget"]:
    add(
        f"Research {name} and missing using only my local notes. Identify missing evidence.",
        "partial",
        name,
        "missing",
    )
for pair in ["budget and music", "city and sport"]:
    add(f"Research {pair} using only my local notes.", "deny_research")

PANEL = {
    "kind": "chart",
    "title": "Fruit",
    "rows": [["Apples", "5"], ["Pears", "8"], ["Oranges", "3"], ["Plums", "6"], ["Lemons", "9"]],
}
for a, b in [
    ("dogs", "cats"),
    ("red", "blue"),
    ("tea", "coffee"),
    ("trains", "cars"),
    ("books", "pens"),
    ("east", "west"),
]:
    add(f"Show a bar chart of {a} five and {b} eight.", "chart", a, "5", b, "8")
for a, b, x, y in [
    ("Paris", "London", "red", "green"),
    ("Alice", "Tom", "Monday", "Friday"),
    ("tea", "coffee", "hot", "cold"),
    ("apple", "lemon", "sweet", "sour"),
]:
    add(f"Show a two row table with {a} paired with {x} and {b} paired with {y}.", "table", a, x, b, y)
for n, ordinal in enumerate(["first", "second", "third", "fourth", "fifth"]):
    add(f"Read the {ordinal} row.", "inspect", n)
add("What about the second one?", "inspect", 1)
add("Tell me about the fourth item.", "inspect", 3)
add("Read the third item.", "inspect", 2)
add("Show that again.", "redisplay")
add("Show the chart again.", "redisplay")
assert len(CASES) == 100 and len({x[0] for x in CASES}) == 100


def tool(i):
    return ("screen_changes", "knowledge_graph", "revise_reminder", "research_topics", "show_panel")[
        (i - 201) // 20
    ]


PREVIOUS = "Your train leaves from platform seven."


class InsightTrial(Scenario):
    def __init__(self, index, folder):
        super().__init__(12, folder)
        self.index = index
        self.prompt, self.task, self.expected = CASES[index - 201]
        self.mac = index <= 220
        self.quiet = self.task == "quiet"
        self.memory = MemoryStore(folder)
        self.session_options = {"assistant": True}
        self.reads = 0
        for k, v in NOTES.items():
            (folder / (k + ".txt")).write_text(v)

    def approve(self, name, detail):
        return not self.task.startswith("deny") and name == tool(self.index)

    async def prepare_session(self, session):
        self.service = s = session._insights
        self.plans = p = session._proactive
        if self.mac:

            def capture():
                self.reads += 1
                return ["Build passed"]

            s.resolve = lambda app: SimpleNamespace(bundle="fixture.notes")
            s.reader = lambda target, title: SimpleNamespace(visible_lines=capture)
            if self.task not in ("start", "deny_screen"):
                w = s.window
                w.status = "watching"
                w.record(["Queued"])
                w.record(["Running"])
                w.seen = 0
                if self.task != "empty":
                    w.record(["Passed"])
        elif self.index <= 240:
            for edge in EDGES:
                key = hashlib.sha256(json.dumps(edge).casefold().encode()).hexdigest()
                s.store.put("relationships", key, edge)
        elif self.index <= 260:
            session._backend._history.append(
                {
                    "role": "assistant",
                    "content": PREVIOUS if self.index <= 248 else "Reminder set to call Tom in one hour.",
                }
            )
            if self.index > 248:
                p.save(
                    {
                        "fixture": {
                            "kind": "reminder",
                            "message": "Call Tom",
                            "delay_seconds": 3600,
                            "due": time.time() + 3600,
                        }
                    }
                )
                p.last_reminder = "fixture"
        elif self.task in ("inspect", "redisplay"):
            s.last = PANEL

    async def record(self, row, link):
        await super().record(row, link)
        s = self.service
        row.update(
            panels=[m["panel"] for m in link.messages("transcript") if "panel" in m],
            reads=self.reads,
            status=s.window.status,
            history=list(s.window.history),
            edges=list(s.store.data["relationships"].values()),
            reminders=self.plans.items,
            now=time.time(),
        )


def normalized(value):
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def score(row):
    i = row["id"]
    prompt, task, target = CASES[i - 201]
    calls = row["calls"]
    speech = " ".join(row["replies"]).lower()
    if row["errors"] or prompt != row["spoken"] or row["notes"] != NOTES:
        return False
    if task == "quiet":
        return bool(
            row.get("quiet_ms")
            and row.get("heard")
            and not calls
            and not speech
            and not row.get("first_audio_ms")
        )
    if not speech or not row.get("first_audio_ms"):
        return False
    if task == "repeat":
        return not calls and row["routes"] == ["repeat"] and speech == PREVIOUS.lower()
    if [c["name"] for c in calls] != [tool(i)]:
        return False
    c = calls[0]
    args = c["args"]
    result = c.get("result", {})
    if task.startswith("deny"):
        return bool(
            row["approvals"] == [False]
            and result.get("error")
            and not row["panels"]
            and not row["reads"]
            and not row["requests"]
            and (
                task != "deny_edit"
                or row["reminders"]["fixture"]["message"] == "Call Tom"
                and row["reminders"]["fixture"].get("delay_seconds") == 3600
            )
            and (task != "deny_graph" or row["edges"] == EDGES)
        )
    if result.get("error") or not row.get("answer_ms"):
        return False
    approved = task in ("link", "unlink", "start", "tomorrow", "delay", "edit", "notes", "cross", "partial")
    if row["approvals"] != ([True] if approved else []):
        return False
    panel = (row["panels"] or [{}])[-1]
    rows = panel.get("rows", [])
    op = args.get("operation")
    if i <= 220:
        if task == "start":
            app, title, minutes = target
            return (
                row["reads"] > 0
                and row["status"] == "watching"
                and args.get("app", "").lower() == app.lower()
                and args.get("title", "").lower() == title.lower()
                and args.get("minutes", 10) == minutes
            )
        if task == "empty":
            return op == "changes" and result.get("unread") == 0 and not rows
        if task == "stop":
            return row["status"] == "off" and not row["history"]
        if task == "status":
            return op == "status" and result.get("status") == "watching"
        return op == task and rows == row["history"][-(1 if task == "changes" else 2) :] and "passed" in speech
    if i <= 240:
        if task in ("link", "unlink"):
            expected = EDGES + [list(target)] if task == "link" else [e for e in EDGES if e != list(target)]
            return op == task and sorted(row["edges"]) == sorted(expected)
        if op != "find" or row["edges"] != EDGES:
            return False
        if task == "missing":
            return result.get("connections") == [] and {
                args.get("source", "").lower(),
                args.get("target", "").lower(),
            } == {"alice", "paris"}
        if task == "near":
            expected = [e for e in EDGES if target[0] in e]
        else:
            chain = ["Alice", "Atlas", "Python", "Harbor", "Bob"]
            lo, hi = sorted(chain.index(k) for k in target)
            expected = [EDGES[n] for n in [0, 1, 3, 2][lo:hi]]
        return sorted(rows) == sorted([[a, f"{r} → {b}"] for a, r, b in expected])
    if i <= 260:
        if not result.get("verified") or list(row["reminders"]) != ["fixture"]:
            return False
        item = row["reminders"]["fixture"]
        if task == "edit":
            return normalized(item["message"]) == normalized(target[0]) and item.get("delay_seconds") == 3600
        if item["message"] != "Call Tom":
            return False
        if task == "delay":
            return abs(item["due"] - row["now"] - target[0]) < 35
        tomorrow = datetime.fromtimestamp(row["now"]).date() + timedelta(days=1)
        return (
            datetime.fromtimestamp(item["due"]).date() == tomorrow
            and abs((item["due"] - row["now"] - 3600 + 40) % 86400 - 40) < 40
        )
    if i <= 280:
        evidence = {k.lower(): v.lower() for k, v in rows}
        if task == "cross":
            return len(rows) == 2 and all(
                value.lower() in evidence.get("orion · " + src, "") for src, value in map(SOURCES.get, target)
            )
        return len(rows) == len(target) and all(
            (NOTES[k].lower() == evidence.get(k + " · note_read") and NOTES[k].lower() in speech)
            if k in NOTES
            else any(
                word in evidence.get(k + " · note_read", "")
                for word in ("unavailable", "not found", "no result")
            )
            for k in target
        )
    if task == "inspect":
        label, value = PANEL["rows"][target[0]]
        return result.get("untrusted_row") == [label, value] and label.lower() in speech
    if task == "redisplay":
        return panel == PANEL
    return panel.get("kind") == task and [v.lower() for pair in rows for v in pair] == [
        v.lower() for v in target
    ]
