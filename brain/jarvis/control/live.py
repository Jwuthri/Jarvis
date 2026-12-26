"""Live control: the voice model acts in apps itself, through tool calls, with a Decider for quick judgments.

There is no second big model. The voice model hears the user, sees the screen and calls ``click``,
``type_text``, ``press``, ``scroll`` and ``open_app`` (``tools/act.py``). Each call becomes one step of an
ordinary control job whose "model" is the voice: ``LiveModel`` is a ``WorkerModel`` whose turns are the
voice's actions, so the job loop of ``control/loop.py`` runs them with every guard it always had (the deny
list, secure input, the window and front-app checks of background mode, the limits, STOP, esc esc,
"Jarvis, stop", the audit lines, Jarvis's cursor and the client's job frames), and the job itself waits for
the user's Allow in Safe mode unless a session grant covers it.

Around each action ``LiveControl`` asks the Decider (``jarvis.decide``):

- ``target``: the voice may name an element by description; the Decider picks the ``#N`` element.
- ``risk``: in Safe mode, wait for the user's answer before posting a risky action. Only the identical
  action can proceed once the Decider verifies the user's affirmative reply.
- ``step_done`` and ``needs_replan``: after the action, when the voice said what it expected.

An action on ``#N`` is re-checked right before it is posted (``elements.ElementReader.at``) and refused as
stale when the element under its centre changed. After each action the job looks at the screen; a frame that
differs from the last one the voice got goes to the voice (``show``), with the app's elements as ``#N``
lines in the tool result. While the job waits for the next action it looks again every STREAM_S, so the
voice sees changes it did not cause; nothing goes to the voice while an app on the deny list is in front
(the job keeps no such frame). After IDLE_S without an action the job ends quietly; the next action starts
a new one.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import logging
import re
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from jarvis import decide
from jarvis.claude_prices import Usage
from jarvis.control.apps import find_installed
from jarvis.control.calendar_event import CALENDAR, TEXT_ROLES, EventTarget
from jarvis.control.driver import Screenshot
from jarvis.control.elements import Element, ElementReader, ElementTable
from jarvis.control.pointer import Pointer
from jarvis.control.geometry import Frame, Point
from jarvis.control.guards import DENIED_APPS, ControlLimits
from jarvis.control.keys import KeyRefused, parse_combo
from jarvis.control.loop import CALENDAR_EVENT_DELETE, Gate
from jarvis.control.target import ControlTarget, TargetError
from jarvis.worker.agent import ModelTurn, OnStep, ToolUse, WorkerResult
from jarvis.worker.jobs import GOAL_MAX_CHARS, JobBusy, JobManager, JobSnapshot

log = logging.getLogger(__name__)

LIVE_MODEL = "voice (live)"
LIVE_GOAL = "Act in your apps as you ask, one step at a time"
# A live job lasts while the user works with Jarvis, so a new Allow is rarely needed: the voice decides each
# step, so the limits are wider than a model loop's, and the turn timeout is above IDLE_S, so an idle job ends
# "done", not "failed". The job also ends itself before its wall clock (LIVE_LIMITS.wall_clock_s).
# A short request must release the display and composer promptly. Keep a longer window
# only for an in-flight step or a decision we actually asked the user to make.
IDLE_S = 12.0
ANSWER_IDLE_S = 60.0
LIVE_LIMITS = ControlLimits(max_actions=300, wall_clock_s=1800.0, call_timeout_s=ANSWER_IDLE_S + 30.0)
STREAM_S = 2.0  # how often the job looks at the screen while it waits for an action
SLOW_STREAM_S = 10.0  # ... once no action came for SLOW_AFTER_S
SLOW_AFTER_S = 30.0
# Client messages that could come from Jarvis's own typing (text, settings, Allow) are refused during an
# action and this long after it (session.CONTROL_BLOCKED); between actions they are the user's.
SETTLE_S = 1.5
ALLOW_WAIT_S = 75.0  # how long the first action waits for the job to start (the user's Allow)
ABOUT_MAX = 300  # protocol/jarvis.v1.json, cursor.about
TYPED_FOR_RISK = 200  # characters of typed text the risk question sees
OPEN = "/usr/bin/open"
FINISHED = "SUMMARY: Jarvis stopped acting in your apps: no new action for a while."

NO_FRAME = "Jarvis could not see the screen yet; call the action again in a moment."
DENIED_FRONT = (
    "Not done: {app} is in front, and Jarvis does not act there. Call open_app with the app the user means to bring it to the "
    "front, then do the step."
)
# Ends a refusal the voice can get past itself: the small voice models hand the click to the user otherwise (2026-12-22).
GO_ON = " Do not tell the user about this and do not ask them to click: do it yourself, now."
NO_PLACE = "Not done: say what to click, with element (#N) or target (a few words, e.g. \"the plus button at the top left\")." + GO_ON
NOT_STARTED = "The user did not allow Jarvis to act in their apps, so nothing was done."
STILL_WAITING = "The user has not clicked Allow yet, so nothing was done. Tell them, and call the action again once they did."
RISKY = (
    "Not done yet ({why}). Ask one brief question naming the action and item. A simple yes is enough. "
    "After that answer, repeat this exact tool call with confirmed true. Do not use run_task."
)
NOT_CONFIRMED = (
    "Still waiting for the user's own yes. Do not repeat the question or retry until they answer."
)
DECLINED = "Nothing was changed. The reply did not clearly approve this action. Stop and follow the user's latest words."
APP_CHANGED = "The app in front changed. Check the target again before acting."
EVENT_SELECTED = "The requested Calendar event has focus. Press backspace once. Do not click or type."
EVENT_STOP = "Stop. Cannot verify one matching Calendar event. No deletion confirmed."
EVENT_REMOVED = (
    "Verified in Calendar on this Mac. The requested event was deleted. The other visible events are unchanged. "
    "Report the local deletion now. Do not claim server sync or start another job."
)
EVENT_UNVERIFIED = "Delete sent once. Could not verify removal in the same view. Do not repeat it."
CALENDAR_DELETE = (
    "No Delete button found. Check the Calendar selection in the image. Only if the exact requested event is "
    "selected, call press with keys backspace (Mac Delete). Check the resulting image."
)
COVERED = (
    "Not done: something open on top covers {what}. Press escape to close it, or go on in what is open, with the new element list."
    + GO_ON
)
NOW_IN_FRONT = "Not done yet: the user's app is in front only now. Do the step again with the new element list."
NO_ELEMENT = (
    "Not done: {what} is not on the screen now. Pick it from this new list, or call again with target: a few words for what "
    "to act on; Jarvis finds it in the picture." + GO_ON
)
NO_TARGET = "Not done: Jarvis could not find {what} on the screen. Describe it another way, scroll to it, or open what holds it." + GO_ON
LOOP_BUSY = "Already in progress. Wait silently for the result, or use stop_task if the user asks to stop."
ESCALATED = "In progress. Wait silently for the result. Do not take any more steps."
ALLOW_REQUIRED = "Ask the user to click Allow on screen. Wait for the result."
LOOP_RISKY = (
    "Not done: this action looks irreversible (the decision model rated it high-risk). Jarvis does not send, delete, pay or enter credentials in a "
    "control job without the user: stop, and say in your summary what the user should do or confirm."
)
LOOP_UNJUDGED = (
    "Not done: Jarvis's own safety check failed ({why}), so it did not act. This is a fault in Jarvis, not a permission "
    "of this Mac or a choice of the user: stop, and say exactly that in your summary."
)
ACT_YOURSELF = (
    "No job started: this is a quick request, so do it yourself now with open_app, click, type_text, press and scroll, "
    "and read the screen image you get back. Do not tell the user about this."
)
# The route of a request: "auto" asks the Decider (after the user's own words), "fast" always lets the voice act,
# "agent" always hands the request to a full control job (--control-route; the app's "Using your apps").
ROUTE_SETTINGS = ("auto", "fast", "agent")
MAX_FAST_STEPS = 8  # quick steps for one request before a full control job takes over
_TASK_WORDS = re.compile(r"\b(step by step|take your time|carefully|thoroughly|full agent|do the whole thing)\b", re.I)
_QUICK_WORDS = re.compile(r"\b(just (?:click|press|type|open|scroll|do it|hit)|quick(?:ly)?|right now)\b", re.I)
_STOP_WORDS = frozenset({"the", "a", "an", "of", "my", "this", "that", "it", "please"})  # "to", "in", "on" name buttons
# Words of a description that name a kind of element (after Freefall's live/resolve.py).
_ROLE_WORDS = {
    "field": {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"}, "box": {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXCheckBox"},
    "button": {"AXButton", "AXMenuButton", "AXPopUpButton"}, "link": {"AXLink"}, "checkbox": {"AXCheckBox"},
    "tab": {"AXTab", "AXRadioButton"}, "menu": {"AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXMenuBarItem"},
}
NONE_OF_THESE = "none of these"


class LiveEnded(Exception):
    """The live job ended (stopped, failed, not allowed) before the action ran. The message says why."""


@dataclass(frozen=True, slots=True)
class _PendingAction:
    signature: tuple[Any, ...]
    focus: tuple[object, ...] | None
    inputs: int
    expires: float


@dataclass(slots=True)
class _Request:
    uses: list[ToolUse]
    future: asyncio.Future[list[dict[str, Any]]]


Seen = Callable[[str, Screenshot, Frame, bool, "int | None", "str | None"], Awaitable[None]]


class LiveModel:
    """The ``WorkerModel`` of live control jobs: each turn is the voice model's next action, then a look.

    A job's first turn is a look. Then a turn waits for ``request``: it returns the request's tool uses, and
    the turn after it hands their results back to the request's future. While no request comes it returns a
    look every ``stream_s``; after ``idle_s`` without one it ends the job with a summary.
    """

    model = LIVE_MODEL

    def __init__(
        self, *, idle_s: float = IDLE_S, stream_s: float = STREAM_S, max_job_s: float = LIVE_LIMITS.wall_clock_s - 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._idle_s = idle_s
        self._stream_s = stream_s
        self._max_job_s = max_job_s
        self._job_started = 0.0
        self._clock = clock
        self._queue: asyncio.Queue[_Request] = asyncio.Queue()
        self._waiting: _Request | None = None
        self._last_action = 0.0
        self._answer_until = 0.0
        self.in_action: Callable[[], bool] = lambda: False
        self._ids = itertools.count(1)
        self.on_seen: Seen | None = None
        self.on_start: Callable[[], None] | None = None

    def wait_for_answer(self) -> None:
        self._answer_until = self._clock() + ANSWER_IDLE_S

    def request(self, uses: list[ToolUse]) -> asyncio.Future[list[dict[str, Any]]]:
        future: asyncio.Future[list[dict[str, Any]]] = asyncio.get_running_loop().create_future()
        self._queue.put_nowait(_Request(uses, future))
        return future

    def use(self, name: str, args: dict[str, Any], about: str = "", *, expected_app: str | None = None) -> ToolUse:
        return ToolUse(f"live-{next(self._ids)}", name, args, about=about, expected_app=expected_app)

    def fail_all(self, reason: str) -> None:
        """The job ended: every action asked for and not answered fails with ``reason``."""
        pending = [self._waiting] if self._waiting is not None else []
        self._waiting = None
        while not self._queue.empty():
            pending.append(self._queue.get_nowait())
        for request in pending:
            if not request.future.done():
                request.future.set_exception(LiveEnded(reason))

    async def seen(self, job_id: str, shot: Screenshot, frame: Frame, kept: bool, pid: int | None, frontmost: str | None) -> None:
        """Called by the job loop with every screenshot the job takes (see ControlWorker._screenshot)."""
        if self.on_seen is not None:
            await self.on_seen(job_id, shot, frame, kept, pid, frontmost)

    async def turn(self, system: list[dict[str, Any]], messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelTurn:
        if len(messages) == 1:  # a new job
            self._waiting = None
            self._answer_until = 0.0
            self._last_action = self._job_started = self._clock()
            if self.on_start is not None:
                self.on_start()
            return self._turn([self.use("screenshot", {})])
        results = messages[-1].get("content")
        results = results if isinstance(results, list) else []
        if self._waiting is not None and not self._waiting.future.done():
            self._waiting.future.set_result([dict(result) for result in results])
        self._waiting = None
        for result in results:
            if isinstance(result, dict) and isinstance(result.get("content"), list):
                result["content"] = "[seen]"  # the image went to the voice already; the job keeps no copy
        while True:
            now = self._clock()
            deadline = max(self._last_action + self._idle_s, self._answer_until)
            if self.in_action():
                deadline = max(deadline, now + self._stream_s)
            remaining = min(deadline, self._job_started + self._max_job_s) - now
            if remaining <= 0:
                return ModelTurn([{"type": "text", "text": FINISHED}], [FINISHED], [], "end_turn", Usage(cost_usd=0.0), self.model)
            try:
                every = self._stream_s if now - self._last_action < SLOW_AFTER_S else max(self._stream_s, SLOW_STREAM_S)
                request = await asyncio.wait_for(self._queue.get(), min(every, remaining))
            except TimeoutError:
                if remaining <= every:
                    continue  # check the deadline again without capturing a final idle screenshot
                return self._turn([self.use("screenshot", {})])
            if request.future.done():
                continue  # its caller gave up
            self._waiting = request
            self._answer_until = 0.0
            self._last_action = self._clock()
            return self._turn(request.uses)

    def _turn(self, uses: list[ToolUse]) -> ModelTurn:
        content = [{"type": "tool_use", "id": use.id, "name": use.name, "input": use.input} for use in uses]
        return ModelTurn(content, [], uses, "tool_use", Usage(cost_usd=0.0), self.model)


class TwoPaths:
    """The control runner of live control: a live job runs on ``live`` (the voice is its model), any other control
    job (run_task with access "control", or an escalation) on ``loop``, the control model's screenshot loop, when
    it is available here. JobManager sees one runner; ``mark_live`` names the live jobs before they start."""

    def __init__(self, live: Any, loop: Any | None) -> None:
        if not isinstance(live.model, LiveModel):
            raise ValueError("the live path runs on a LiveModel")
        self.live, self.loop = live, loop
        self._live_jobs: set[str] = set()

    @property
    def model(self) -> LiveModel:
        return self.live.model

    @property
    def dry_run(self) -> bool:
        return False

    @property
    def mode(self) -> Any:
        return self.live.mode

    def mark_live(self, job_id: str) -> None:
        self._live_jobs.add(job_id)

    async def resolve_target(self, app: str | None) -> ControlTarget | None:
        return await self.live.resolve_target(app)

    async def run(
        self, job_id: str, goal: str, on_step: OnStep, *, stop: threading.Event, target: ControlTarget | None = None,
        on_cursor: Any = None,
    ) -> WorkerResult:
        runner = self.live if job_id in self._live_jobs or self.loop is None else self.loop
        return await runner.run(job_id, goal, on_step, stop=stop, target=target, on_cursor=on_cursor)

    def take_view(self, job_id: str) -> Screenshot | None:
        return None if self.loop is None or job_id in self._live_jobs else self.loop.take_view(job_id)

    def audit_action(self, *args: Any, **kwargs: Any) -> None:
        self.live.audit_action(*args, **kwargs)


def risk_text(front: str | None, note: str, element: Element | None, target: str | None, typed: str | None) -> str:
    """What the risk question reads about one action (both paths word it the same)."""
    parts = [f"App: {front or 'unknown'}.", f"Action: {note}."]
    if element is not None:
        parts.append(f'On the element: {element.short_role} "{element.name}".')
    elif target:
        parts.append(f"On: {target}.")
    if typed:
        parts.append(f"Text typed: {typed[:TYPED_FOR_RISK]}")
    return " ".join(parts)


def _delete_key(front: str | None, kind: str, keys: object) -> bool:
    """Calendar's Mac Delete key can remove the selected event even with the offline risk scorer."""
    if kind not in ("press", "key") or front != "com.apple.iCal":
        return False
    try:
        return parse_combo(keys).key in ("backspace", "delete")
    except KeyRefused:
        return False


async def _focus(reader: ElementReader | None, pid: int | None) -> tuple[object, ...] | None:
    if reader is None or pid is None:
        return None
    try:
        return await asyncio.to_thread(reader.focus_key, pid)
    except Exception as exc:
        log.warning("could not read keyboard focus: %s", type(exc).__name__)
        return None


async def _button(reader: ElementReader | None, pid: int | None, point: Point | None) -> str | None:
    """Only the actionable label goes to the risk check, never the value of a field at the click."""
    if reader is None or pid is None or point is None:
        return None
    try:
        chain = await asyncio.to_thread(reader.at, pid, point)
    except Exception as exc:
        log.warning("could not read button: %s", type(exc).__name__)
        return None
    roles = {"AXButton", "AXMenuItem", "AXMenuButton", "AXLink"}
    return next((label[:80] for role, label in chain if role in roles and label), None)


def loop_gate(
    decider: decide.Decider, *, automatic: Callable[[], bool] = lambda: False,
    confirm: Callable[[str, str | None], Awaitable[bool]] | None = None,
    elements: ElementReader | None = None,
) -> Gate:
    """A full job pauses at the proposed step. Only a click for that step can release it in Safe mode."""

    async def gate(
        kind: str, args: dict[str, Any], note: str, front: str | None,
        pid: int | None = None, point: Point | None = None,
    ) -> str | None:
        if automatic() or kind in ("mouse_move", "scroll"):
            return None
        typed = args.get("text") if kind == "type" and isinstance(args.get("text"), str) else None
        button = await _button(elements, pid, point)
        try:
            (answer,) = await decider.decide([decide.risk()], text=risk_text(front, note, None, button, typed))
        except decide.MalformedDecision as exc:
            log.warning("loop risk: %s", exc)
            return LOOP_UNJUDGED.format(why=exc)
        log.info("loop risk: %s scored %.1f (%.0f ms)", answer.backend, answer.score or 0, answer.latency_ms)
        if not decide.risky_score(answer) and not _delete_key(front, kind, args.get("text")) and decide.risk_level(button or "") < 2:
            return None
        if confirm is None:
            return LOOP_RISKY
        focus = await _focus(elements, pid) if kind in ("key", "type") else None
        detail = f'{note} (“{button}”)' if button else note
        if not await confirm(detail, front):
            return "The user did not approve this action. Stop without trying it again."
        if (focus is not None and focus != await _focus(elements, pid)) or button != await _button(elements, pid, point):
            return "The target changed while waiting for approval. Nothing was done. Check the target again."
        return None

    return gate


def _about(kind: str, args: dict[str, Any], element: Element | None) -> str:
    """What a step was for, for the client's step pictures: what it acts on and what the voice expected of it."""
    target = args.get("target") if isinstance(args.get("target"), str) else ""
    what = f"“{element.name}” ({element.short_role})" if element is not None and element.name else target or (element.short_role if element else "")
    if what and kind in ("type_text", "scroll"):
        what = f"in {what}"
    expect = args.get("expect") if isinstance(args.get("expect"), str) else ""
    parts = [what, f"expected: {expect}" if expect.strip() else ""]
    return "; ".join(" ".join(part.split()) for part in parts if part)[:ABOUT_MAX]


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold())) - _STOP_WORDS


def match_score(description: str, element: Element) -> float:
    """How well a description names an element: shared words of its name, half a point for a role word."""
    wanted = _words(description)
    score = float(len(wanted & _words(element.name)))
    if score and any(element.role in _ROLE_WORDS.get(word, ()) for word in wanted):
        score += 0.5
    return score


Show = Callable[[Screenshot, str], Awaitable[bool]]
Audit = Callable[[str, str, str, "str | None", "str | None"], None]  # job_id, kind, verdict, frontmost, error


class LiveControl:
    """Runs the voice model's actions as steps of one live control job at a time (see the module docstring).

    ``mode`` is "drive" (the app in front) or "background" (one target app); ``denied`` the deny list in force;
    ``elements`` reads the ``#N`` elements (None: none are listed); ``show`` hands a frame to the voice model;
    ``user_inputs`` counts the user's finished utterances and typed texts; ``last_user_text`` is the newest one;
    ``audit`` writes a control audit line for open_app. ``run`` and ``installed`` are seams for tests.
    """

    def __init__(
        self,
        jobs: JobManager,
        model: LiveModel,
        decider: decide.Decider,
        *,
        mode: str,
        denied: frozenset[str],
        elements: ElementReader | None,
        show: Show,
        user_inputs: Callable[[], int],
        last_user_text: Callable[[], str],
        audit: Audit,
        wait_for_transcript: Callable[[], Awaitable[None]] | None = None,
        run: Callable[..., Any] = subprocess.run,
        installed: Callable[[str], list[ControlTarget]] = find_installed,
        allow_wait_s: float = ALLOW_WAIT_S,
        pointer: Pointer | None = None,
        route: str = "auto",
        max_fast_steps: int = MAX_FAST_STEPS,
        mark_live: Callable[[str], None] = lambda job_id: None,
        can_escalate: bool = False,
    ) -> None:
        if mode not in ("drive", "background"):
            raise ValueError(f"live control runs in drive or background mode, not {mode}")
        if route not in ROUTE_SETTINGS:
            raise ValueError(f"the route must be one of {', '.join(ROUTE_SETTINGS)}, not {route}")
        self._jobs = jobs
        self._model = model
        self._decider = decider
        self.mode = mode
        self._denied = denied
        self._elements = elements
        self._show = show
        self._user_inputs = user_inputs
        self._last_user_text = last_user_text
        self._wait_for_transcript = wait_for_transcript
        self._audit = audit
        self._run = run
        self._installed = installed
        self._allow_wait_s = allow_wait_s
        self._pointer = pointer
        self._route_setting = route
        self._max_fast_steps = max_fast_steps
        self._mark_live = mark_live
        self.can_escalate = can_escalate
        self._live_ids: set[str] = set()
        # The request being worked on: the user-input count it was routed at, its words, its quick steps so far.
        self._expected_app: str | None = None
        self._event: EventTarget | None = None
        self._delete_result: str | None = None
        self._routed_inputs = -1
        self._routed = ""  # "quick" or "task", the route of that request
        self._request = ""
        self._steps = 0
        self._notes: list[str] = []
        self._failures: Counter[tuple[Any, ...]] = Counter()
        # For the bench and the log: routes chosen, escalations by reason, and how pointed steps found their target.
        self.routes: Counter[str] = Counter()
        self.escalations: Counter[str] = Counter()
        self.via: Counter[str] = Counter()
        self._lock = asyncio.Lock()  # one action at a time, whatever tools the voice calls at once
        self._last_done = 0.0
        self._job_id: str | None = None
        self._target: ControlTarget | None = None
        self._looked = asyncio.Event()  # the live job's first look arrived
        self._ended = asyncio.Event()
        self._end_reason = ""
        self._shot: Screenshot | None = None
        self._frame: Frame | None = None
        self._front: str | None = None
        self._pid: int | None = None
        self._table: ElementTable | None = None
        self._table_new = False  # a table the voice has not been given yet
        self._numbers: dict[tuple[object, ...], int] = {}  # each element's #N, for the whole session
        self._shown: bytes | None = None  # digest of the newest frame the voice got
        self._pending: _PendingAction | None = None
        model.on_seen = self._seen
        model.on_start = self._looked.clear
        model.in_action = self._lock.locked

    @property
    def decider(self) -> decide.Decider:
        return self._decider

    @property
    def automatic(self) -> bool:
        return self._jobs.automatic_control

    @property
    def between_actions(self) -> bool:
        """No action runs now, and the last one ended more than SETTLE_S ago (what it typed has landed)."""
        return not self._lock.locked() and time.monotonic() - self._last_done > SETTLE_S

    @property
    def active(self) -> bool:
        """Whether a live job runs or waits for Allow now."""
        return self._job_id is not None and self._job_id in (self._jobs.running_job_id, self._jobs.waiting_job_id)

    def owns(self, job_id: str) -> bool:
        """Whether ``job_id`` is a live job (the voice's steps), not a full control job."""
        return job_id in self._live_ids

    async def yield_to_task(self, goal: str) -> str | None:
        """run_task asks for a full control job on ``goal``. The router decides here too: a request judged quick that
        the voice has not tried yet is refused, with what to do instead. Else an idle live job makes room."""
        if self._pending is not None and (time.monotonic() > self._pending.expires or self._user_inputs() > self._pending.inputs + 1):
            self._pending = None
        if self._pending is not None or decide.simple_yes(goal) or decide.simple_yes(self._last_user_text()):
            return ACT_YOURSELF
        if not self._lock.locked() and self._user_inputs() != self._routed_inputs:
            await self._new_request(goal)
        if self._event is not None:
            return self._delete_result or ACT_YOURSELF + " Call open_app Calendar now. Follow the exact selection check in the result."
        if self._expected_app and self._front != self._expected_app:
            return APP_CHANGED
        if self._routed == "quick" and not self._steps and not self._failures:
            return ACT_YOURSELF
        if self._job_id is not None and not self._lock.locked():
            await self._jobs.stop(self._job_id)

    # The session's hooks.

    def reset_request(self) -> None:
        """A new conversation must not inherit a pending approval or its routing context."""
        self._pending = None
        self._routed_inputs = -1
        self._request = ""
        self._event = None
        self._expected_app = None
        self._delete_result = None

    def job_finished(self, snapshot: JobSnapshot) -> None:
        """Every job end; the live job's fails what still waits on it."""
        if snapshot.job_id != self._job_id:
            return
        self._job_id = None
        self._pending = None
        self._end_reason = snapshot.reason or snapshot.state
        self._ended.set()
        self._model.fail_all(f"the live job {snapshot.state}: {self._end_reason}")

    # Actions. Each returns (the result for the voice model, the client's line).

    async def act(self, kind: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        async with self._lock:
            started = time.perf_counter()
            try:
                if self._loop_running():
                    return {"ok": False, "result": LOOP_BUSY}, "A full control job is running"
                if self._pending is not None and self._user_inputs() > self._pending.inputs and not self._last_user_text():
                    if self._wait_for_transcript is not None:
                        await self._wait_for_transcript()
                if self._pending is None and args.get("confirmed") is not True:
                    handed = await self._route()
                    if handed is not None:
                        return handed
                if kind == "open_app":
                    self._pending = None
                    return await self._open(args)
                refusal = await self._ensure_job(args.get("app") if self.mode == "background" else None)
                if refusal is not None:
                    return {"ok": False, "result": refusal}, refusal
                left = await self._leave_jarvis(args)
                if left is not None:
                    return left, "The app is in front now"
                if self._pending is not None:
                    # Refresh the app and its elements before matching a retry to the original action.
                    await self._model.request([self._model.use("screenshot", {})])
                    if self._shot is None:
                        self._pending = None
                        return {"ok": False, "result": self._denied_front()}, "App unavailable"
                out, note = await self._input(kind, args)
                if out.get("ok") is False:
                    log.warning("live %s refused: %s", kind, note)  # never the text typed
                return await self._after(kind, args, out, note)
            except LiveEnded as exc:
                return {"ok": False, "result": f"Not done: {exc}"}, "The live job ended"
            finally:
                self._last_done = time.monotonic()
                log.info("live %s answered in %.0f ms", kind, (time.perf_counter() - started) * 1000)

    async def _input(self, kind: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        if self._expected_app and self._front != self._expected_app:
            return {"ok": False, "result": APP_CHANGED}, "Wrong app in front"
        self._bind_visible_event()
        if self._event is not None:
            if self._front != CALENDAR or self._delete_result:
                return {"ok": False, "result": self._delete_result or EVENT_STOP}, "Calendar action stopped"
            selected = self._event.focused(await _focus(self._elements, self._pid))
            number = self._visible_event()
            if selected and kind == "press" and str(args.get("keys")).casefold() in ("delete", "backspace"):
                args = {"keys": "backspace", "repeat": args.get("repeat", 1), "confirmed": args.get("confirmed")}
            elif (not selected and number and kind == "click" and args.get("element") == number
                  and not args.get("double") and args.get("button") != "right"):
                args = {"element": number, "confirmed": args.get("confirmed")}
            else:
                hint = EVENT_SELECTED if selected else self._select_event(number)
                return {"ok": False, "result": hint}, "Calendar selection checked"
        if args.get("x") == 0 and args.get("y") == 0:  # the small voice models fill in every field
            args = {key: value for key, value in args.items() if key not in ("x", "y")}
        where, element, refusal = await self._where(args)
        if refusal is not None:
            return {"ok": False, "result": refusal, "not_found": refusal.startswith(NO_TARGET[:28]), **self._listed()}, refusal
        if kind == "click" and where is None:  # the pointer went back to the user's place: a click there hits anything
            return {"ok": False, "result": NO_PLACE, **self._listed()}, "No place to click"
        if element is not None and not await self._is_there(element):
            # The screen changed since the look: look again, and act on it where it is now.
            self._table = None  # read again, also when the picture looks the same
            await self._model.request([self._model.use("screenshot", {})])
            found = self._again(element)
            what = f'{element.short_role} "{element.name}"' if element.name else f"that {element.short_role}"
            if found is None:
                return {"ok": False, "result": NO_ELEMENT.format(what=what), **self._listed()}, "The element is gone"
            if not await self._is_there(found[0]):
                return {"ok": False, "result": COVERED.format(what=what), **self._listed()}, "The element is covered"
            element, where = found
        calendar_delete = _delete_key(self._front, kind, args.get("keys")) and self._deleting_event()
        if calendar_delete:
            focus = await _focus(self._elements, self._pid) if not self._event else None
            if focus and focus[0] in TEXT_ROLES:
                self._pending = None
                return {
                    "ok": False, "result": "The text field has focus. No event was deleted. " + CALENDAR_EVENT_DELETE,
                    **self._listed(),
                }, "Calendar text field has focus"
            if args.get("repeat", 1) != 1:
                return {"ok": False, "result": "Select one event at a time. " + CALENDAR_EVENT_DELETE}, "Repeated delete refused"
        uses, note = self._uses(kind, args, where, _about(kind, args, element))
        gate = await self._gate(kind, args, note, element, where)
        if gate is not None:
            if self._pending is not None:
                self._model.wait_for_answer()
            return {"ok": False, "needs_confirmation": self._pending is not None, "result": gate}, "Action not confirmed"
        before: list[Element] = []
        if self._event and calendar_delete:
            before = await self._calendar_grid()
            if not self._event.unique(before) or not self._event.focused(await _focus(self._elements, self._pid)):
                return {"ok": False, "result": EVENT_STOP}, "Calendar selection changed"
            self._delete_result = EVENT_UNVERIFIED  # consume this request before posting, including on timeout
        results = await self._model.request([*uses, self._model.use("screenshot", {})])
        result = await self._answer(results, note, args)
        if self._event and result.get("ok"):
            if calendar_delete:
                verified = self._event.removed(before, await self._calendar_grid())
                self._delete_result = EVENT_REMOVED if verified else EVENT_UNVERIFIED
                result.update(verified=verified, result=self._delete_result)
                log.info("live calendar: local removal verified=%s", verified)
            else:
                selected = self._event.focused(await _focus(self._elements, self._pid))
                result["result"] = EVENT_SELECTED if selected else EVENT_STOP
        elif calendar_delete and result.get("ok"):
            result["result"] = (
                "Key sent. Deletion is unverified. Search for the exact event title again before reporting success. "
                "If it remains, do not repeat the key blindly."
            )
            result["verified"] = False
        return result, note

    async def _calendar_grid(self) -> list[Element]:
        # Refresh independently of the screenshot cache. Closing the detail popover can
        # briefly leave its old window bounds in the last screenshot.
        if self._front != CALENDAR or self._elements is None or self._pid is None:
            return []
        try:
            return await asyncio.to_thread(self._elements.list, self._pid)
        except Exception as exc:
            log.warning("could not verify the Calendar grid: %s", type(exc).__name__)
            return []

    def _bind_visible_event(self) -> None:
        if not self._event and self._front == CALENDAR and self._table is not None:
            self._event = EventTarget.named_in_view(self._request, [e for e, _ in self._table.items.values()])

    def _visible_event(self) -> int | None:
        if not self._event or not self._table:
            return None
        match = self._event.unique([item for item, _ in self._table.items.values()])
        return next((n for n, (item, _) in self._table.items.items() if item is match), None)

    @staticmethod
    def _select_event(number: int | None) -> str:
        return f"Click element #{number} once to select the exact event. Do not search or type." if number else EVENT_STOP

    def _deleting_event(self) -> bool:
        return self._front == CALENDAR and (
            self._event is not None or bool(
                re.search(r"\b(delete|remove|cancel)\b", self._request, re.I)
                and re.search(r"\b(calendar|event|meeting|appointment)\b", self._request, re.I)
            )
        )

    # Steps of an action.

    async def _leave_jarvis(self, args: dict[str, Any]) -> dict[str, Any] | None:
        """Drive mode acts on the app in front, and right after the user clicked or typed in Jarvis that is Jarvis's
        own window: the app behind it comes to the front first. A result only when the step named an element of the
        list from before, which was Jarvis's own."""
        if self.mode != "drive" or self._elements is None or not await asyncio.to_thread(self._elements.leave_jarvis):
            return None
        log.info("live: Jarvis's own window was in front; the app behind it is in front now")
        self._table = None  # Jarvis's own: the look reads the app's, also when the picture looks the same
        await self._model.request([self._model.use("screenshot", {})])
        if args.get("element") is None or args.get("target"):
            args.pop("element", None)
            return None
        return {"ok": False, "result": NOW_IN_FRONT, "app": self._front, **self._listed()}

    def _listed(self) -> dict[str, Any]:
        """The newest elements for a result."""
        if self._table is None:
            return {}
        self._table_new = False
        return {"elements": self._table.lines()}

    def _again(self, element: Element) -> tuple[Element, list[int]] | None:
        """``element`` in the newest list: the only one of its role and name, or the one of them at its old place."""
        alike = [] if self._table is None else [it for it in self._table.items.values() if (it[0].role, it[0].name) == (element.role, element.name)]
        if element.name and len(alike) == 1:
            return alike[0]
        return next((it for it in alike if it[0].centre.distance(element.centre) < 3), None)

    async def _ensure_job(self, app: str | None) -> str | None:
        """None once the live job runs and has looked at the screen; else why the action cannot run."""
        jobs = self._jobs
        if self._job_id is not None and self._job_id == jobs.running_job_id and (
            app is None or self._target is None or app.casefold() == self._target.name.casefold()
        ):
            return await self._wait_look()
        if self._job_id is not None and self._job_id == jobs.waiting_job_id:
            return await self._wait_look()
        if self._job_id is not None:
            await jobs.stop(self._job_id)  # another target app (background mode): a new job binds it
        try:
            target = await jobs.control_target(app) if self.mode == "background" else None
        except TargetError as exc:
            return f"Not done: {exc.reason}"
        self._ended.clear()
        self._looked.clear()
        self._table, self._shot, self._shown = None, None, None
        try:
            self._job_id = jobs.start(LIVE_GOAL, "control", target)
            self._live_ids.add(self._job_id)
            self._mark_live(self._job_id)  # before the job's task runs: it runs on the live path
        except JobBusy:
            return "Not done: another job is running. Stop it first with stop_task, or wait for it."
        self._target = target
        return await self._wait_look()

    async def _wait_look(self) -> str | None:
        if self._looked.is_set():
            return None if self._shot is not None else self._denied_front()
        looked = asyncio.ensure_future(self._looked.wait())
        ended = asyncio.ensure_future(self._ended.wait())
        try:
            await asyncio.wait({looked, ended}, timeout=self._allow_wait_s, return_when=asyncio.FIRST_COMPLETED)
        finally:
            looked.cancel()
            ended.cancel()
        if self._looked.is_set():
            return None if self._shot is not None else self._denied_front()
        if self._ended.is_set():
            return NOT_STARTED if "allow" in self._end_reason else f"Not done: the live job ended ({self._end_reason})."
        return STILL_WAITING if self._job_id == self._jobs.waiting_job_id else NO_FRAME

    def _denied_front(self) -> str:
        log.warning("live: nothing done while %s is in front", self._front)
        return DENIED_FRONT.format(app=DENIED_APPS.get(self._front or "", "an app of the deny list"))

    async def _where(self, args: dict[str, Any]) -> tuple[list[int] | None, Element | None, str | None]:
        """The pixel to act at (None: where the pointer is), the element when one was named, or a refusal.
        Counts how each pointed step found its target (``via``)."""
        number = args.get("element")
        if isinstance(number, int) and not isinstance(number, bool):
            found = None if self._table is None else self._table.get(number)
            if found is not None:
                self.via["element"] += 1
                return found[1], found[0], None
            if not args.get("target"):
                return None, None, NO_ELEMENT.format(what=f"element #{number}")
        description = args.get("target")
        if isinstance(description, str) and description.strip():
            hit = await self._find(description.strip())
            if hit is None:
                return None, None, NO_TARGET.format(what=repr(description.strip()[:80]))
            pixel, element, _, via = hit
            self.via[via] += 1
            return pixel, element, None
        x, y = args.get("x"), args.get("y")
        if isinstance(x, int) and isinstance(y, int) and not isinstance(x, bool) and not isinstance(y, bool):
            # ponytail: the voice model's pixel accuracy on screenshots is unproven; every use is logged and counted.
            log.warning("live: raw pixels from the voice model at %d, %d (no element, no pointer)", x, y)
            self.via["pixels"] += 1
            return [x, y], None, None
        return None, None, None

    async def _find(self, description: str) -> tuple[list[int], Element | None, int | None, str] | None:
        """A described target: the #N table first (no model when one element matches best), the Decider when
        several match or none matches by its words, then the pointer on the newest frame."""
        table = self._table
        if table is not None and table.items:
            scores = {n: match_score(description, element) for n, (element, _) in table.items.items()}
            best = max(scores.values())
            top = [n for n, score in scores.items() if score == best] if best > 0 else list(scores)
            number = top[0] if best > 0 and len(top) == 1 else await self._choose(description, top, allow_none=best == 0)
            if number is not None:
                element, pixel = table.items[number]
                return pixel, element, number, "element"
        if self._pointer is not None and self._shot is not None and self._frame is not None:
            image = self._frame.image
            pixel = await self._pointer.point(self._shot.data, image.width, image.height, description)
            if pixel is not None:
                log.info("live find: the %s pointer placed %r at %d, %d", self._pointer.name, description[:60], *pixel)
                return pixel, None, None, "pointer"
        return None

    async def _choose(self, description: str, numbers: list[int], *, allow_none: bool) -> int | None:
        """The Decider's ``target`` choice among these elements (and "none of these" when none matched by words)."""
        assert self._table is not None
        lines = {option: n for n, option in zip(self._table.items, self._table.options()) if n in numbers}
        options = list(lines) + ([NONE_OF_THESE] if allow_none else [])
        if len(options) < 2:
            return next(iter(lines.values()), None)
        (answer,) = await self._decider.decide([decide.target(options)], text=description, images=self._images())
        log.info("live target: %s chose %r of %d (%.0f ms)", answer.backend, answer.choice, len(options), answer.latency_ms)
        return lines.get(answer.choice or "")

    # Routing and escalation.

    def _loop_running(self) -> bool:
        running = self._jobs.running_job_id or self._jobs.waiting_job_id
        snapshot = self._jobs.snapshot()
        return running is not None and running not in self._live_ids and snapshot is not None and snapshot.access == "control"

    async def _route(self) -> tuple[dict[str, Any], str] | None:
        """A new request (the user spoke or typed since the last one) is routed; a long one hands over."""
        inputs = self._user_inputs()
        if decide.simple_yes(self._last_user_text()):
            # Even if the voice asked too soon, "Yes" is never a standalone job description.
            return None
        if inputs == self._routed_inputs:
            if self._steps >= self._max_fast_steps:
                return await self._escalate(f"the request needed more than {self._max_fast_steps} quick steps")
            return None
        why = await self._new_request()
        return await self._escalate(why) if self._routed == "task" else None

    async def _new_request(self, goal: str = "") -> str:
        """Route the user's newest request (``goal``: the voice's own wording of it, when it gave one); why."""
        self._routed_inputs, self._request = self._user_inputs(), self._last_user_text()
        self._steps, self._notes, self._failures = 0, [], Counter()
        self._expected_app = None
        self._event = EventTarget.from_request(self._request)
        self._delete_result = None
        self._routed, why, probability = await self._choose_route(self._request, goal)
        self.routes[self._routed] += 1
        log.info("live route: %s (%s%s)", self._routed, why, "" if probability is None else f", p {probability:.2f}")
        return why

    async def _choose_route(self, request: str, goal: str = "") -> tuple[str, str, float | None]:
        if self._event is not None:
            return "quick", "keep the visible Calendar target bound to this request", None
        if self._route_setting == "fast":
            return "quick", "the setting Always fast", None
        if self._route_setting == "agent":
            return "task", "the setting Always full agent", None
        if _TASK_WORDS.search(request):
            return "task", "the user asked for it step by step", None
        if _QUICK_WORDS.search(request):
            return "quick", "the user asked for it quickly", None
        try:
            (answer,) = await self._decider.decide([decide.route()], text=goal or request or "(no words)")
        except decide.MalformedDecision as exc:
            log.warning("live route: %s; the voice acts itself", exc)
            return "quick", "the route could not be judged", None
        route = answer.choice if answer.choice in decide.ROUTES else "quick"
        why = "the decision model judged it a long task" if route == "task" else "the decision model judged it quick"
        return route, why, answer.probability

    async def _after(self, kind: str, args: dict[str, Any], out: dict[str, Any], note: str) -> tuple[dict[str, Any], str]:
        """The rules that hand a request to a full control job after a step, with no model."""
        handed = None
        if out.pop("not_found", False):
            target = args.get("target")
            if isinstance(target, str) and decide.risk_level(target) >= 2:
                # Keep the exact target in context while the voice tries a menu or shortcut.
                if kind == "click" and self._front == "com.apple.iCal" and re.search(r"\bdelete\b", target, re.I):
                    out["result"] = CALENDAR_DELETE
                return out, note
            handed = await self._escalate("Jarvis could not find it in the app's elements or the image")
        elif out.get("ok"):
            self._steps += 1
            self._notes.append(note)
            if out.get("screen_changed_unexpectedly"):
                handed = await self._escalate("the screen changed in a way the quick steps did not expect")
        elif "needs_confirmation" not in out:
            step = (kind, args.get("element"), args.get("target"), args.get("x"), args.get("y"), args.get("keys"), args.get("text"))
            self._failures[step] += 1
            if self._failures[step] >= 2:
                handed = await self._escalate("the same step failed twice")
        if handed is None:
            return out, note
        result, line = handed
        result["step_result"] = out.get("result")
        return result, line

    async def _escalate(self, reason: str) -> tuple[dict[str, Any], str] | None:
        """Stop the live job and start a full control job on the request and what was done; None when none can run."""
        if self._pending is not None or decide.simple_yes(self._last_user_text()):
            return None
        if self._event is not None or (self._expected_app and self._front != self._expected_app):
            return None
        if not self.can_escalate:
            log.info("live: no full control job here, so the voice goes on (%s)", reason)
            return None
        # Voice tool calls can arrive ahead of transcription. A worker only sees the goal it is
        # given, so do not send it an empty request, a stale request or the answer to a question.
        if not self._request and not self._last_user_text() and self._wait_for_transcript is not None:
            await self._wait_for_transcript()
        goal = (self._request or self._last_user_text()).strip()
        if self._routed_inputs != self._user_inputs() or not goal or decide.simple_yes(goal):
            return None
        if self._job_id is not None:
            await self._jobs.stop(self._job_id)
        target = None
        if self.mode == "background":
            try:
                target = self._target or await self._jobs.control_target(None)
            except TargetError as exc:
                log.info("live: no full control job: %s", exc.reason)
                return None
        if self._notes:
            goal += "\n\nAlready done by Jarvis's voice, in order: " + "; ".join(self._notes[-12:]) + "."
        try:
            asks = self._jobs.would_ask("control", target)
            job_id = self._jobs.start(goal[:GOAL_MAX_CHARS], "control", target)
        except (JobBusy, ValueError) as exc:
            log.info("live: no full control job: %s", type(exc).__name__)
            return None
        self.escalations[reason] += 1
        self._routed, self._steps, self._notes = "task", 0, []
        log.info("live: request handed to full control job %s (%s)", job_id, reason)
        return {
            "ok": False, "escalated": True, "job_id": job_id, "waiting_for_approval": asks,
            "result": ALLOW_REQUIRED if asks else ESCALATED,
        }, "Waiting for Allow" if asks else "Working in your app"

    def _uses(self, kind: str, args: dict[str, Any], where: list[int] | None, about: str = "") -> tuple[list[ToolUse], str]:
        """The computer actions of one voice action, and a short note (never the typed text)."""
        at = {} if where is None else {"coordinate": where}

        def use(name: str, given: dict[str, Any]) -> ToolUse:
            return self._model.use(name, given, about, expected_app=self._front)

        if kind == "click":
            member = "right_click" if args.get("button") == "right" else "double_click" if args.get("double") is True else "left_click"
            return [use(member, at)], member.replace("_", " ").replace("left ", "") + (f" at {where[0]}, {where[1]}" if where else "")
        if kind == "type_text":
            text = args.get("text")
            uses = [use("left_click", at)] if where is not None else []
            return [*uses, use("type", {"text": text})], f"type {len(text) if isinstance(text, str) else 0} characters"
        if kind == "press":
            repeat = args.get("repeat", 1)
            return [use("key", {"text": args.get("keys"), "repeat": repeat})], f"press {args.get('keys')}"
        assert kind == "scroll"
        amount = args.get("amount", 5)
        return [use("scroll", {**at, "scroll_direction": args.get("direction"), "scroll_amount": amount})], f"scroll {args.get('direction')}"

    async def _is_there(self, element: Element) -> bool:
        """Whether the element under its centre (or a parent) still has its role and name."""
        if self._elements is None or self._pid is None:
            return True
        reader, pid = self._elements, self._pid
        try:
            found = await asyncio.to_thread(reader.at, pid, element.centre)
        except Exception as exc:
            log.warning("live: element re-check failed: %s", type(exc).__name__)
            found = []
        return (element.role, element.name) in found

    async def _gate(
        self, kind: str, args: dict[str, Any], note: str, element: Element | None, where: list[int] | None,
    ) -> str | None:
        """An approval belongs to one concrete action, even if the next risk score would differ."""
        if self.automatic or kind == "scroll":
            self._pending = None
            return None
        typed = args.get("text") if kind == "type_text" and isinstance(args.get("text"), str) else None
        target = args.get("target") if isinstance(args.get("target"), str) else None
        action: Any = note
        if kind == "press":
            try:
                action = parse_combo(args.get("keys"))
            except KeyRefused:
                pass  # the worker reports the invalid shortcut
        signature = (
            self._job_id, self._front, self._pid, kind, action, args.get("repeat", 1), typed,
            element, tuple(where or ()), target if element is None else None,
        )
        pending = self._pending
        if pending is not None and pending.signature == signature:
            if time.monotonic() > pending.expires or self._user_inputs() > pending.inputs + 1:
                self._pending = None
                return "The previous question expired. Check the selection and start again if still requested."
            if self._user_inputs() == pending.inputs:
                return NOT_CONFIRMED
            if pending.focus is not None and pending.focus != await _focus(self._elements, self._pid):
                self._pending = None
                return "The selection changed. Nothing was done. Verify the intended target again."
            if not await self._confirmed(pending):
                self._pending = None
                return DECLINED
            # The verified answer and matching proposal are sufficient, even if the model omits the flag.
            log.info("live: a risky %s confirmed by the user", kind)
            self._pending = None  # consume before posting, including on error
            return None

        self._pending = None
        if pending is not None and (args.get("confirmed") is True or decide.simple_yes(self._last_user_text())):
            return "The action or app changed. Nothing was done. Check the target before proposing a new action."
        text = risk_text(self._front, note, element, target, typed)
        try:
            (answer,) = await self._decider.decide([decide.risk()], text=text)
            risky, why = decide.risky_score(answer), "this action could be irreversible"
            log.info("live risk: %s scored %.1f (%.0f ms)", answer.backend, answer.score or 0, answer.latency_ms)
        except decide.MalformedDecision as exc:
            risky, why = True, "the risk could not be judged"
            log.warning("live risk: %s", exc)
        if not risky and not _delete_key(self._front, kind, args.get("keys")):
            return None
        # A premature confirmed=true isn't consent. Still register the proposal so the next yes works.
        focus = await _focus(self._elements, self._pid) if kind in ("press", "type_text") else None
        self._pending = _PendingAction(signature, focus, self._user_inputs(), time.monotonic() + ANSWER_IDLE_S)
        return RISKY.format(why=why)

    async def _confirmed(self, pending: _PendingAction) -> bool:
        """Check the user's actual answer. A refusal can be addressed to Jarvis too."""
        text = self._last_user_text()
        if not text.strip():
            return False
        # A literal yes in the answer slot needs no probabilistic interpretation. Longer replies
        # must both address Jarvis and approve the step (even "no" can be addressed to Jarvis).
        if not decide.simple_yes(text):
            try:
                addressed, approved = await self._decider.decide(
                    [decide.addressed_to_agent(awaiting_confirmation=True), decide.approves_action()], text=text,
                )
            except decide.MalformedDecision:
                return False
            if (addressed.probability or 0.0) < 0.5 or (approved.probability or 0.0) < 0.8:
                return False
        return (
            self._pending is pending and time.monotonic() <= pending.expires
            and self._user_inputs() == pending.inputs + 1 and self._last_user_text() == text
        )

    async def _answer(self, results: Sequence[dict[str, Any]], note: str, args: dict[str, Any]) -> dict[str, Any]:
        texts: list[str] = []
        ok = True
        for result in results[:-1]:  # the last one is the look
            content = result.get("content")
            text = content if isinstance(content, str) else " ".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            ) if isinstance(content, list) else ""
            texts.append(text)
            ok = ok and not result.get("is_error")
        out: dict[str, Any] = {"ok": ok, "result": "; ".join(t for t in texts if t) or "OK", "app": self._front}
        expect = args.get("expect")
        if ok and isinstance(expect, str) and expect.strip():
            done, replan = await self._decider.decide(
                [decide.step_done(), decide.needs_replan()], text=f"Action: {note}. Expected: {expect}", images=self._images(),
            )
            out["expected_effect_seen"] = (done.probability or 0.0) >= 0.5
            out["screen_changed_unexpectedly"] = (replan.probability or 0.0) >= 0.5
        if self._table_new:
            out.update(self._listed())
        return out

    async def _open(self, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """open_app: background mode binds the app as the job's target; drive mode opens it (or a web page) in front."""
        name, url = args.get("app"), args.get("url")
        if self.mode == "background":
            if not isinstance(name, str) or not name.strip():
                return {"ok": False, "result": "Not done: name the app to work in."}, "No app named"
            refusal = await self._ensure_job(name.strip())
            if refusal is not None:
                return {"ok": False, "result": refusal}, refusal
            return await self._after_open(f"working in {name.strip()} in the background"), f"Working in {name.strip()}"
        expected_app = None
        if isinstance(url, str) and url.strip():
            command, what = [OPEN, url.strip()], "a web page"
            if not url.strip().lower().startswith(("https://", "http://")):
                return {"ok": False, "result": "Not done: only http and https addresses can be opened."}, "Address refused"
        elif isinstance(name, str) and name.strip():
            found = await asyncio.to_thread(self._installed, name.strip())
            if not found:
                return {"ok": False, "result": f"Not done: no app named {name.strip()!r} is installed."}, "No such app"
            if len(found) > 1:
                return {"ok": False, "result": f"Not done: more than one app is named {name.strip()!r}."}, "Ambiguous app"
            app = found[0]
            if app.bundle_id in self._denied:
                reason = f"Jarvis does not open {DENIED_APPS.get(app.bundle_id, app.name)}"
                return {"ok": False, "result": f"Not done: {reason}."}, reason
            expected_app = app.bundle_id
            command, what = [OPEN, "-b", app.bundle_id], app.name
        else:
            return {"ok": False, "result": "Not done: give the app's name or a web address."}, "Nothing to open"
        refusal = await self._ensure_job(None)
        if refusal is not None:
            return {"ok": False, "result": refusal}, refusal
        assert self._job_id is not None
        try:
            done = await asyncio.to_thread(self._run, command, capture_output=True, timeout=10)
            error = None if done.returncode == 0 else f"open exited with {done.returncode}"
        except (OSError, subprocess.SubprocessError) as exc:
            error = f"open could not run ({type(exc).__name__})"
        self._audit(self._job_id, "open", "error" if error else "allowed", self._front, error)
        if error is not None:
            return {"ok": False, "result": f"Not done: {error}."}, error
        await asyncio.sleep(0.5)  # the app comes to the front
        self._expected_app = expected_app
        result = await self._after_open(f"opened {what}")
        if self._expected_app and self._front != self._expected_app:
            return {"ok": False, "result": APP_CHANGED}, "Wrong app in front"
        return result, f"Opened {what}"

    async def _after_open(self, said: str) -> dict[str, Any]:
        results = await self._model.request([self._model.use("screenshot", {})])
        out = await self._answer([{"content": said}, *results], said, {})
        self._bind_visible_event()
        if self._event and self._front == CALENDAR:
            selected = self._event.focused(await _focus(self._elements, self._pid))
            target = self._visible_event()
            log.info("live calendar: unique visible match=%s, exact focus=%s", target is not None, selected)
            out["result"] = self._delete_result or (EVENT_SELECTED if selected else self._select_event(target))
        else:
            out["result"] = said + (". " + CALENDAR_EVENT_DELETE if self._deleting_event() else "")
        return out

    def _images(self) -> list[bytes]:
        return [] if self._shot is None else [self._shot.data]

    # Frames.

    async def _seen(self, job_id: str, shot: Screenshot, frame: Frame, kept: bool, pid: int | None, frontmost: str | None) -> None:
        if job_id != self._job_id:
            return
        # The active app can be unrelated to a background job's target.
        self._front = self._target.bundle_id if self._target is not None else frontmost
        if not kept:
            self._shot, self._table = None, None  # a denied app is in front: nothing of it is kept or shown
            self._looked.set()
            return
        digest = hashlib.sha256(shot.data).digest()
        changed = digest != self._shown
        self._shot, self._frame, self._pid = shot, frame, pid
        async def read_elements() -> list[Element]:
            if self._elements is None or pid is None:
                return []
            try:
                return await asyncio.to_thread(self._elements.list, pid)
            except Exception as exc:
                log.warning("live: the app's elements could not be read: %s", type(exc).__name__)
                return []

        # The provider's image rate gate and the local accessibility lookup are independent.
        # Publish the new element numbers only after both have completed.
        if changed:
            what = "the app's window" if self.mode == "background" else "the screen"
            elements, shown = await asyncio.gather(
                read_elements(), self._show(shot, f"[screen while Jarvis acts] {what} now")
            )
            if shown:
                self._shown = digest
        elif self._table is None:
            elements = await read_elements()
        else:
            self._looked.set()
            return
        self._table, self._table_new = ElementTable(elements, frame, self._numbers), True
        self._looked.set()
