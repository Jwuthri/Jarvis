"""One consented, session-scoped macOS title watch. Only structured events leave the sensor."""
import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jarvis.decide import Decider, Question
from jarvis.memory import _read_jsonl, _replace_lines
from jarvis.tools.automation import Approve, action, integer, string
from jarvis.tools.registry import Tool, ToolFailure, ToolOutcome
from jarvis.worker.redact import redact

log = logging.getLogger(__name__)
ACTIVITY = re.compile(r"\b(build|tests?|deploy(?:ment)?|export|download|upload|pipeline|sync|backup|render|job)\b", re.I)
STATES = {
    "blocked": r"failed|failure|blocked|timed out|needs approval|waiting for approval|action required",
    "finished": r"passed|succeeded|successful|finished|completed?|done",
    "running": r"running|started|pending|queued|in progress|retrying",
}
QUESTION = Question(
    "ambient_alert", "choice",
    "Decide whether to interrupt for the current project activity given the user's goal and prior states "
    "(oldest first). Choose quiet for irrelevant changes or redundant alerts. For blockers or both, report "
    "new failures and approval requests as blocker. For completion or both, report success as complete, "
    "or recovered if it resolved a previous failure. A retry followed by failure is a new blocker.",
    ("quiet", "blocker", "complete", "recovered"),
)


def classify(title: str, project: str) -> tuple[str, str] | None:
    if len(title) > 512 or redact(title) != title:
        return None
    match = re.search(rf"(?<!\w){re.escape(project)}(?!\w)", title, re.I)
    if not match:
        return None
    text = (title[:match.start()] + " " + title[match.end():]).lower()
    if re.search(r"\b(not|never|no|without|zero|0)\s+(?:yet\s+)?[a-z]|\?", text):
        return None
    states = [key for key, pattern in STATES.items() if re.search(rf"\b({pattern})\b", text)]
    activities = {a.replace("deployment", "deploy").replace("tests", "test") for a in ACTIVITY.findall(text)}
    if len(states) == 1 and len(activities) == 1:
        return activities.pop(), states[0]
    return None


@dataclass(frozen=True)
class Target:
    bundle: str
    pid: int
    launched: float


def resolve(app: str) -> Target:
    import objc
    from AppKit import NSWorkspace

    with objc.autorelease_pool():
        matches = [a for a in NSWorkspace.sharedWorkspace().runningApplications()
                   if a.bundleIdentifier() and a.launchDate() and app.casefold() in
                   (a.bundleIdentifier().casefold(), (a.localizedName() or "").casefold())]
        if len(matches) != 1:
            raise ToolFailure("Choose one open application by exact name or bundle ID.")
        a = matches[0]
        return Target(str(a.bundleIdentifier()), a.processIdentifier(), a.launchDate().timeIntervalSince1970())


def observe(target: Target, project: str) -> tuple[str, str] | None:
    import objc
    import Quartz
    from AppKit import NSRunningApplication, NSWorkspace

    from jarvis.control.macos_background import Accessibility

    with objc.autorelease_pool():
        s = Quartz.CGSessionCopyCurrentDictionary()
        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        a = NSRunningApplication.runningApplicationWithProcessIdentifier_(target.pid)
        if (not s or not s.get("kCGSessionLoginDoneKey") or not s.get("kCGSSessionOnConsoleKey")
                or s.get("CGSSessionScreenIsLocked") or not front or front.bundleIdentifier() == "com.apple.loginwindow"
                or not a or a.isTerminated() or a.bundleIdentifier() != target.bundle or not a.launchDate()
                or a.launchDate().timeIntervalSince1970() != target.launched):
            raise ToolFailure("Desktop or watched app unavailable.")
        ax = Accessibility()
        with ax._owned(ax.application(target.pid)) as app, ax._value(app, "AXMainWindow") as window:
            if window and ax.pid(window) == target.pid:
                return classify(ax.text_attribute(window, "AXTitle") or "", project)
    return None


class ActivityMemory:
    """Separate bounded history. Never injected into the general voice prompt."""
    def __init__(self, folder: Path):
        self.path = folder / "activity.jsonl"

    def history(self, project: str) -> list[dict[str, Any]]:
        return [r for r in _read_jsonl(self.path) if r["project"] == project]

    def record(self, project: str, bundle: str, activity: str, state: str) -> list[str]:
        rows = _read_jsonl(self.path)
        prior = [r["state"] for r in rows if (r["project"], r["app"], r["activity"]) == (project, bundle, activity)]
        if not prior or prior[-1] != state:
            rows.append(dict(project=project, app=bundle, activity=activity, state=state,
                             observed=datetime.now(UTC).isoformat(timespec="seconds")))
            _replace_lines(self.path, rows[-500:])
        return prior[-6:]

    def forget(self, project: str) -> None:
        _replace_lines(self.path, [r for r in _read_jsonl(self.path) if r["project"] != project])


class Ambient:
    def __init__(self, folder: Path, decider: Decider, approve: Approve,
                 notify: Callable[[str], Awaitable[bool]], ready: Callable[[], bool],
                 idle: Callable[[], bool], denied: frozenset[str]):
        self.memory = ActivityMemory(folder)
        self.decider, self.approve, self.notify = decider, approve, notify
        self.ready, self.idle, self.denied = ready, idle, denied
        self.task: asyncio.Task[None] | None = None
        self.watch: dict[str, Any] = {}

    def tools(self) -> tuple[Tool, ...]:
        project = {"project": string(48, "Exact project name in the title")}
        return (
            action(self.dispatch, "ambient_start", "On request watch one app's main window title for project "
                   "build, test, deployment or transfer status changes. Replaces the current watch.",
                   {**project, "app": string(100), "minutes": integer(1, 120),
                    "goal": {**string(12), "enum": ["blockers", "completion", "both"]}}, "app", "project", "goal"),
            action(self.dispatch, "ambient_stop", "Stop watching immediately.", {}),
            action(self.dispatch, "ambient_status", "Check the current watch and latest observation.", {}),
            action(self.dispatch, "recall_activity", "Recall recent project statuses across chats.", project, "project"),
            action(self.dispatch, "forget_activity", "Delete a project's observed history and stop its watch.",
                   project, "project"),
        )

    async def dispatch(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        if not self.ready():
            raise ToolFailure("Project watches are unavailable in this chat.")
        if name == "ambient_stop":
            await self.close()
            return ToolOutcome({"stopped": True}, "Watch stopped")
        if name == "ambient_status":
            return ToolOutcome(dict(self.watch), "Watching" if self.watch else "No watch")
        project = args["project"].strip().casefold()
        if not re.fullmatch(r"[\w][\w .-]{0,47}", project) or redact(project) != project:
            raise ToolFailure("Use a short, non-sensitive project name.")
        if name == "recall_activity":
            return ToolOutcome({"events": self.memory.history(project)[-12:]}, "Project history")
        if name == "forget_activity":
            if not await self.approve("Forget activity", f"Delete all local activity records for {project}?"):
                raise ToolFailure("Deletion declined.")
            if self.watch.get("project") == project:
                await self.close()
            self.memory.forget(project)
            return ToolOutcome({"deleted": True}, "Activity deleted")
        target = await asyncio.to_thread(resolve, args["app"])
        if target.bundle in self.denied or self.decider.name == "heuristic":
            raise ToolFailure("App or decision model unavailable.")
        minutes, goal = args.get("minutes", 30), args["goal"]
        detail = (f"Read {target.bundle} main window titles locally for {minutes} minutes for {project} ({goal}). "
                  "Save project, app, time and status locally. Send activity and status history to the decision "
                  "model and announce alerts through voice. Replaces any active watch.")
        if not await self.approve("Watch project", detail) or not self.ready():
            raise ToolFailure("Watch declined.")
        await self.close()
        first = await asyncio.to_thread(observe, target, project)
        if not self.ready():
            raise ToolFailure("Session ended.")
        self.watch = dict(project=project, app=target.bundle, goal=goal, minutes=minutes)
        self.task = asyncio.create_task(self._run(target, project, goal, first, time.monotonic() + minutes * 60))
        return ToolOutcome(dict(self.watch), "Watching project")

    def pause(self) -> None:
        if self.task:
            self.task.cancel()
        self.watch = {}

    async def close(self) -> None:
        task = self.task
        self.pause()
        if task:
            await asyncio.gather(task, return_exceptions=True)
            if task is self.task:
                self.task = None

    async def _run(self, target: Target, project: str, goal: str, event: tuple[str, str] | None, end: float) -> None:
        seen: dict[str, str] = {}
        last_alert: dict[tuple[str, str], float] = {}
        candidate = None
        pending: asyncio.Task[None] | None = None
        initial = True
        remaining = 30

        async def consider(change: tuple[str, str], history: list[str]) -> None:
            if await self._consider(target, project, goal, change, history, end):
                last_alert[change] = time.monotonic()

        try:
            while self.ready() and time.monotonic() < end:
                if pending and (pending.done() or event != candidate):
                    if not pending.done():
                        pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
                    pending = None
                if event and seen.get(event[0]) != event[1]:
                    activity, state = event
                    seen[activity] = state
                    prior = self.memory.record(project, target.bundle, activity, state)
                    self.watch.update(activity=activity, state=state)
                    relevant = state == "blocked" and goal != "completion" or state == "finished" and goal != "blockers"
                    if (not initial and relevant and prior[-1:] != [state]
                            and time.monotonic() - last_alert.get(event, -60) >= 30 and remaining):
                        remaining -= 1
                        candidate = event
                        pending = asyncio.create_task(consider(event, prior))
                initial = False
                await asyncio.sleep(0.33)
                if not self.ready() or time.monotonic() >= end:
                    break
                event = await asyncio.to_thread(observe, target, project)
        except Exception as exc:
            log.warning("Ambient watch stopped (%s)", type(exc).__name__)
        finally:
            if pending:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            if self.task is asyncio.current_task():
                self.watch = {}

    async def _consider(self, target: Target, project: str, goal: str, event: tuple[str, str],
                        prior: list[str], end: float) -> bool:
        activity, state = event
        data = dict(goal=goal, activity=activity, prior=prior, current=state)
        try:
            answer, = await asyncio.wait_for(self.decider.decide([QUESTION], text=json.dumps(data)), 4)
        except Exception as exc:
            log.warning("Ambient decision skipped (%s)", type(exc).__name__)
            return False
        if answer.backend != self.decider.name or answer.name != QUESTION.name:
            return False
        if state == "blocked" and goal != "completion" and answer.choice == "blocker":
            message = "needs attention"
        elif state == "finished" and goal != "blockers" and answer.choice in ("complete", "recovered"):
            previous = next((s for s in reversed(prior) if s != "running"), None)
            message = "recovered" if answer.choice == "recovered" and previous == "blocked" else "finished"
        else:
            return False
        deadline = min(end, time.monotonic() + 15)
        while self.ready() and time.monotonic() < deadline:
            if self.idle():
                current = await asyncio.to_thread(observe, target, project)
                if current != event:
                    return False
                if self.ready() and self.idle() and time.monotonic() < deadline:
                    return await self.notify(f"{project} {activity} {message}.")
            await asyncio.sleep(0.25)
        return False
