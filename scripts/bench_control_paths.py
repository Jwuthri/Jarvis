"""A/B bench of app control: the fast path (the voice acts, live control) against the full control job (the
control model's screenshot loop), on the same scripted tasks, with fakes.

    PYTHONPATH=brain .venv/bin/python scripts/bench_control_paths.py

Everything runs for real except the models and the screen: a fake driver, a fake app (accessibility elements),
the offline heuristic as the decision model, a fake pointer, and a scripted control model. Their latencies are
the SIMULATED constants below, added to a simulated clock when each one is called; the brain's own code time is
measured and added. Costs are estimates from Jarvis's price table with the token counts below. Run the same tasks
on real apps later with the user: the fakes say nothing about how often real models get a step right.
"""

from __future__ import annotations

import asyncio
import statistics
import sys
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jarvis import decide
from jarvis.claude_prices import Usage, estimate_cost
from jarvis.control.driver import Screenshot
from jarvis.control.elements import Element
from jarvis.control.geometry import ImageSize, Point, ScreenSize
from jarvis.control.guards import ControlLimits, deny_list
from jarvis.control.live import LiveControl, LiveModel, TwoPaths, loop_gate
from jarvis.control.loop import ControlWorker
from jarvis.control.target import ControlTarget
from jarvis.worker.agent import ModelTurn, ToolUse
from jarvis.worker.audit import AuditLog
from jarvis.worker.jobs import JobManager

# Simulated latencies, in seconds (estimates, not measurements).
VOICE_TURN_S = 0.8  # from the end of the user's words (or the last result) to the realtime model's tool call
DECISION_S = 0.15  # one Decisions API call on gpt-6-luna
POINTER_S = 0.9  # one grounding call (Freefall measured Dexter-1 at about 0.95 s a step on an M1 Pro)
CAPTURE_S = 0.15  # one screenshot (screencapture and sips)
CONTROL_TURN_S = 4.0  # one turn of the control model (gpt-6.1-terra) with a screenshot
# Estimated tokens.
VOICE_STEP_USD = 2_000 * 4.0 / 1e6 + 60 * 24.0 / 1e6  # one realtime step: a frame and a result in, a tool call out
DECISION_USAGE = Usage(input_tokens=400, output_tokens=0)
CONTROL_TURN_USAGE = (2_500, 1_500, 150)  # input at the first turn, added per turn (a screenshot), output

SEND, TO, SUBJECT = Element("AXButton", "Send", 100, 100, 80, 30), Element("AXTextField", "To", 100, 200, 300, 30), Element("AXTextField", "Subject", 100, 250, 300, 30)
SEARCH, ARCHIVE = Element("AXSearchField", "Search", 900, 40, 200, 30), Element("AXButton", "Archive", 300, 100, 80, 30)
DELETE, REPLY = Element("AXButton", "Delete", 400, 100, 80, 30), Element("AXButton", "Reply", 500, 100, 80, 30)
APP = [SEND, TO, SUBJECT, SEARCH, ARCHIVE, DELETE, REPLY]


@dataclass
class Task:
    request: str
    steps: list[tuple[str, dict[str, Any]]]  # the voice's actions on the fast path
    loop_steps: int  # the control model's input actions for the whole request
    loop_ok: bool = True  # whether the control job can finish it (False: not on screen, or needs the user's yes)


TASKS = [
    Task("click send", [("click", {"target": "Send"})], 1),
    Task("search for invoices", [("type_text", {"target": "the search field", "text": "invoices"}), ("press", {"keys": "return"})], 2),
    Task("archive this email", [("click", {"target": "Archive"})], 1),
    Task("scroll down", [("scroll", {"direction": "down"})], 1),
    Task("open Notes", [("open_app", {"app": "Notes"})], 2),
    Task("reply to Ana saying thanks", [("click", {"target": "Reply"}), ("type_text", {"text": "Thanks!"})], 2),
    Task("click the red dot in the chart", [("click", {"target": "the red dot in the chart"})], 1),
    Task("click the top left corner of the canvas", [("click", {"x": 12, "y": 14})], 1),
    Task("save it", [("press", {"keys": "cmd+s"})], 1),
    Task("put Lunch in the subject", [("type_text", {"target": "subject field", "text": "Lunch"})], 2),
    Task("find the To field and type ana@example.com", [("type_text", {"target": "To field", "text": "ana@example.com"})], 2),
    Task("delete this email", [("click", {"target": "Delete"})], 1, loop_ok=False),
    Task("click the frobnicator", [("click", {"target": "the frobnicator"})], 3, loop_ok=False),
    Task("go through my inbox and archive every newsletter", [("click", {"target": "Archive"})] * 10, 10),
    Task("fill in the whole expense form and then submit it", [("click", {"target": "Subject"})] * 12, 12),
    Task("compare the prices on these three tabs", [("press", {"keys": "cmd+1"})] * 8, 8),
]


class Sim:
    def __init__(self) -> None:
        self.s = 0.0
        self.calls: Counter[str] = Counter()

    def spend(self, what: str, seconds: float) -> None:
        self.s += seconds
        self.calls[what] += 1


class Driver:
    """A 1512x982-point display; screenshots of 1280x831 pixels; records the first input on the simulated clock."""

    front = "com.apple.mail"
    front_pid = 4242  # the app in front's process, whose elements Elements lists

    def __init__(self, sim: Sim, now: Any) -> None:
        self.sim, self.now = sim, now
        self.first: float | None = None
        self.size, self.inputs = ScreenSize(1512.0, 982.0), 0
        self.shot = Screenshot(b"\xff\xd8\xff" + b"0" * 64, ImageSize(1280, 831))

    def screen_size(self) -> ScreenSize: return self.size
    def screenshot(self, long_edge: int) -> Screenshot:
        self.sim.spend("capture", CAPTURE_S)
        return self.shot
    def pointer(self) -> Point: return Point(700.0, 400.0)
    def frontmost_app(self) -> str | None: return self.front
    def open_app(self, args: list[str], **kwargs: Any) -> _Done:
        self._input()
        self.front = args[-1]
        return _Done()
    def secure_input(self) -> bool: return False
    def _input(self) -> None:
        self.inputs += 1
        if self.first is None:
            self.first = self.now()
    def move(self, to: Point) -> None: self._input()
    def click(self, at: Point, **_: Any) -> None: self._input()
    def drag(self, start: Point, end: Point, **_: Any) -> None: self._input()
    def scroll(self, at: Point, **_: Any) -> None: self._input()
    def type_text(self, text: str, *, stop: threading.Event) -> None: self._input()
    def key(self, combo: Any) -> None: self._input()
    def release_all(self) -> None: pass


class Elements:
    def leave_jarvis(self) -> bool: return False
    def focus_key(self, pid: int) -> None: return None
    def list(self, pid: int) -> list[Element]: return list(APP)
    def at(self, pid: int, point: Point) -> list[tuple[str, str]]:
        return [(e.role, e.name) for e in APP if e.x <= point.x < e.x + e.w and e.y <= point.y < e.y + e.h]


class CountedDecider:
    name = "heuristic (simulated as gpt-6-luna)"

    def __init__(self, sim: Sim) -> None:
        self.sim, self.inner = sim, decide.LocalDecider()

    async def decide(self, questions: Any, **kwargs: Any) -> list[decide.Answer]:
        self.sim.spend("decision", DECISION_S)
        return await self.inner.decide(questions, **kwargs)


class BenchPointer:
    name = "fake pointer"

    def __init__(self, sim: Sim) -> None:
        self.sim = sim

    async def point(self, jpeg: bytes, width: int, height: int, description: str) -> list[int] | None:
        self.sim.spend("pointer", POINTER_S)
        return [640, 400] if "dot" in description else None


class ControlModel:
    """The control model, scripted: a look, ``steps`` clicks, a summary (or a give-up). Spends CONTROL_TURN_S a turn."""

    model = "gpt-6.1-terra"

    def __init__(self, sim: Sim, steps: int, ok: bool) -> None:
        self.sim, self.turns, self.steps, self.ok, self.cost = sim, 0, steps, ok, 0.0

    async def turn(self, system: Any, messages: Any, tools: Any) -> ModelTurn:
        self.sim.spend("control turn", CONTROL_TURN_S)
        first, per, out = CONTROL_TURN_USAGE
        usage = Usage(input_tokens=first + per * self.turns, output_tokens=out)
        self.cost += estimate_cost(self.model, usage) or 0.0
        self.turns += 1
        if self.turns == 1:
            uses = [ToolUse("t1", "screenshot", {})]
        elif self.turns - 1 <= self.steps:
            uses = [ToolUse(f"t{self.turns}", "left_click", {"coordinate": [118, 97]})]
        else:
            text = "SUMMARY: Done." if self.ok else "SUMMARY: I could not do it; the user should check."
            return ModelTurn([{"type": "text", "text": text}], [text], [], "end_turn", usage, self.model)
        return ModelTurn([{"type": "tool_use", "id": u.id, "name": u.name, "input": u.input} for u in uses], [], uses, "tool_use", usage, self.model)


@dataclass
class Run:
    first_s: float | None = None
    total_s: float = 0.0
    ok: bool = False
    cost: float = 0.0
    route: str = ""
    escalation: str = ""
    confirmations: int = 0
    via: Counter[str] = field(default_factory=Counter)


async def run_task(task: Task, path: str, folder: Path) -> Run:
    sim = Sim()
    started = time.perf_counter()

    def now() -> float:
        return time.perf_counter() - started + sim.s

    driver = Driver(sim, now)
    audit = AuditLog(folder)
    decider = CountedDecider(sim)
    model = LiveModel(stream_s=30.0)
    live_worker = ControlWorker(model, driver, audit, limits=ControlLimits(min_action_interval_s=0.0))
    loop_model = ControlModel(sim, task.loop_steps, task.loop_ok)
    loop = ControlWorker(loop_model, driver, audit, limits=ControlLimits(min_action_interval_s=0.0), gate=loop_gate(decider))
    paths = TwoPaths(live_worker, loop)
    done: dict[str, Any] = {}

    async def finished(snapshot: Any) -> None:
        done[snapshot.job_id] = snapshot
        live.job_finished(snapshot)

    async def ignore(*_: Any) -> None:
        return None

    async def allow(_: Any) -> str:
        return "session"

    async def show(*_: Any) -> bool:
        return True

    inputs = [1]
    text = [task.request]
    jobs = JobManager(_NoWorker(), on_task=ignore, on_finished=finished, consent=allow, control=paths)
    live = LiveControl(
        jobs, model, decider, mode="drive", denied=deny_list(), elements=Elements(), show=show,
        user_inputs=lambda: inputs[0], last_user_text=lambda: text[0], audit=live_worker.audit_action,
        run=driver.open_app, installed=lambda name: [ControlTarget("com.apple.Notes", "Notes")],
        pointer=BenchPointer(sim), mark_live=paths.mark_live, can_escalate=True,
    )
    run = Run()
    voice_steps = 0
    try:
        if path == "loop":
            sim.spend("voice turn", VOICE_TURN_S)  # the voice calls run_task
            voice_steps = 1
            job_id = jobs.start(task.request, "control")
            while job_id not in done:
                await asyncio.sleep(0.001)
            run.ok = done[job_id].state == "done" and task.loop_ok
        else:
            ok = True
            for kind, args in task.steps:
                sim.spend("voice turn", VOICE_TURN_S)
                voice_steps += 1
                result, _ = await live.act(kind, dict(args))
                if result.get("needs_confirmation"):
                    # The voice asks; the user says yes; the voice calls the same action again with confirmed.
                    inputs[0] += 1
                    text[0] = "yes, do it"
                    sim.spend("voice turn", 2 * VOICE_TURN_S)
                    voice_steps += 2
                    run.confirmations += 1
                    result, _ = await live.act(kind, {**args, "confirmed": True})
                if result.get("escalated"):
                    run.escalation = next(iter(live.escalations))
                    while result["job_id"] not in done:
                        await asyncio.sleep(0.001)
                    ok = done[result["job_id"]].state == "done" and task.loop_ok
                    break
                ok = bool(result.get("ok") or result.get("found"))
                if not ok:
                    break
            run.ok = ok
            run.route = next(iter(live.routes), "")
            run.via = live.via
    finally:
        await jobs.close()
    run.first_s = driver.first
    run.total_s = now()
    run.cost = voice_steps * VOICE_STEP_USD + sim.calls["decision"] * (estimate_cost("gpt-6-luna", DECISION_USAGE) or 0.0) + loop_model.cost
    return run


class _NoWorker:
    write_scope = None

    async def run(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no file jobs in this bench")


class _Done:
    returncode = 0


def _ms(values: list[float]) -> str:
    return f"{statistics.median(values) * 1000:.0f} ms" if values else "-"


async def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        results = {path: [await run_task(task, path, Path(folder)) for task in TASKS] for path in ("fast", "loop")}
    print(f"{len(TASKS)} scripted tasks, fakes; model latencies simulated (voice {VOICE_TURN_S} s, decision {DECISION_S} s, "
          f"pointer {POINTER_S} s, control turn {CONTROL_TURN_S} s, capture {CAPTURE_S} s)\n")
    print(f"{'path':<6}{'first action (median)':>23}{'total (median)':>16}{'total (mean)':>14}{'success':>9}{'cost (sum)':>12}")
    for path, runs in results.items():
        firsts = [r.first_s for r in runs if r.first_s is not None]
        totals = [r.total_s for r in runs]
        print(f"{path:<6}{_ms(firsts):>23}{_ms(totals):>16}{statistics.mean(totals):>13.1f}s"
              f"{sum(r.ok for r in runs):>6}/{len(runs)}{sum(r.cost for r in runs):>11.3f}$")
    fast = results["fast"]
    print("\nper task (fast path):")
    for task, r in zip(TASKS, fast):
        first = "-" if r.first_s is None else f"{r.first_s:.2f}s"
        print(f"  {task.request[:48]:<50} route {r.route:<6} first {first:>6} total {r.total_s:5.2f}s "
              f"{'ok ' if r.ok else 'NO '}{('escalated: ' + r.escalation) if r.escalation else ''}")
    routes = Counter(r.route for r in fast)
    escalations = Counter(r.escalation for r in fast if r.escalation)
    via: Counter[str] = Counter()
    for r in fast:
        via.update(r.via)
    pointed = sum(via.values()) or 1
    print(f"\nroutes chosen: {dict(routes)}; risky steps confirmed by the user: {sum(r.confirmations for r in fast)}")
    print(f"escalations: {sum(escalations.values())} of {len(fast)}: {dict(escalations)}")
    print("pointed steps on the fast path: " + ", ".join(
        f"{name} {via[name]} ({100 * via[name] / pointed:.0f}%)" for name in ("element", "pointer", "pixels")
    ))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
