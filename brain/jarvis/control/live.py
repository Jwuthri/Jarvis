"""Live control: the voice model acts in apps itself, through tool calls, with a Decider for quick judgments.

There is no second big model. The voice model hears the user, sees the screen and calls ``click``,
``type_text``, ``press``, ``scroll`` and ``open_app`` (``tools/act.py``). Each call becomes one step of an
ordinary control job whose "model" is the voice: ``LiveModel`` is a ``WorkerModel`` whose turns are the
voice's actions, so the job loop of ``control/loop.py`` runs them with every guard it always had (the deny
list, secure input, the window and front-app checks of background mode, the limits, STOP, esc esc,
"Jarvis, stop", the audit lines, Jarvis's cursor and the client's job frames), and the job itself waits for
the user's Allow like any control job (once per session when the user allows that).

Around each action ``LiveControl`` asks the Decider (``jarvis.decide``):

- ``target``: the voice may name an element by description; the Decider picks the ``#N`` element.
- ``risk``: before posting; a risky action (send, delete, pay, credentials) is not done, and the voice must
  ask the user. It is done on a repeat call with ``confirmed`` only after the user spoke since, and only if the
  Decider says that utterance was meant for Jarvis (``addressed_to_agent``): talk in the room never confirms.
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
import subprocess
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from jarvis import decide
from jarvis.claude_prices import Usage
from jarvis.control.apps import find_installed
from jarvis.control.driver import Screenshot
from jarvis.control.elements import Element, ElementReader, ElementTable
from jarvis.control.geometry import Frame
from jarvis.control.guards import DENIED_APPS, ControlLimits
from jarvis.control.target import ControlTarget, TargetError
from jarvis.worker.agent import ModelTurn, ToolUse
from jarvis.worker.jobs import JobBusy, JobManager, JobSnapshot

log = logging.getLogger(__name__)

LIVE_MODEL = "voice (live)"
LIVE_GOAL = "Act in your apps as you ask, one step at a time"
# A live job lasts while the user works with Jarvis, so a new Allow is rarely needed: the voice decides each
# step, so the limits are wider than a model loop's, and the turn timeout is above IDLE_S, so an idle job ends
# "done", not "failed". The job also ends itself before its wall clock (LIVE_LIMITS.wall_clock_s).
IDLE_S = 300.0
LIVE_LIMITS = ControlLimits(max_actions=300, wall_clock_s=1800.0, call_timeout_s=IDLE_S + 30.0)
STREAM_S = 2.0  # how often the job looks at the screen while it waits for an action
SLOW_STREAM_S = 10.0  # ... once no action came for SLOW_AFTER_S
SLOW_AFTER_S = 30.0
# Client messages that could come from Jarvis's own typing (text, settings, Allow) are refused during an
# action and this long after it (session.CONTROL_BLOCKED); between actions they are the user's.
SETTLE_S = 1.5
ALLOW_WAIT_S = 75.0  # how long the first action waits for the job to start (the user's Allow)
TYPED_FOR_RISK = 200  # characters of typed text the risk question sees
OPEN = "/usr/bin/open"
FINISHED = "SUMMARY: Jarvis stopped acting in your apps: no new action for a while."

NO_FRAME = "Jarvis could not see the screen yet; call the action again in a moment."
DENIED_FRONT = "Not done: an app Jarvis does not use is in front (a terminal, a password store or System Settings)."
NOT_STARTED = "The user did not allow Jarvis to act in their apps, so nothing was done."
STILL_WAITING = "The user has not clicked Allow yet, so nothing was done. Tell them, and call the action again once they did."
RISKY = (
    "Not done: this looks irreversible ({why}). Ask the user in a few words whether to do it, and call the same "
    "action again with confirmed true only after they say yes."
)
NOT_CONFIRMED = (
    "Not done: a risky action needs the user's own yes, said after you asked. Ask them, then call again with confirmed true."
)
STALE = "Not done: element #{n} changed since the last look (it is no longer {what}). Use the new element list."
NO_ELEMENT = "Not done: there is no element #{n} on the latest screen. Use the element list of the last result."
NO_TARGET = "Not done: no element on the screen matches that description. Use x and y, or another description."


class LiveEnded(Exception):
    """The live job ended (stopped, failed, not allowed) before the action ran. The message says why."""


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
        self._ids = itertools.count(1)
        self.on_seen: Seen | None = None
        self.on_start: Callable[[], None] | None = None

    def request(self, uses: list[ToolUse]) -> asyncio.Future[list[dict[str, Any]]]:
        future: asyncio.Future[list[dict[str, Any]]] = asyncio.get_running_loop().create_future()
        self._queue.put_nowait(_Request(uses, future))
        return future

    def use(self, name: str, args: dict[str, Any]) -> ToolUse:
        return ToolUse(f"live-{next(self._ids)}", name, args)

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
            remaining = min(self._last_action + self._idle_s, self._job_started + self._max_job_s) - now
            if remaining <= 0:
                return ModelTurn([{"type": "text", "text": FINISHED}], [FINISHED], [], "end_turn", Usage(cost_usd=0.0), self.model)
            try:
                every = self._stream_s if now - self._last_action < SLOW_AFTER_S else max(self._stream_s, SLOW_STREAM_S)
                request = await asyncio.wait_for(self._queue.get(), min(every, remaining))
            except TimeoutError:
                return self._turn([self.use("screenshot", {})])
            if request.future.done():
                continue  # its caller gave up
            self._waiting = request
            self._last_action = self._clock()
            return self._turn(request.uses)

    def _turn(self, uses: list[ToolUse]) -> ModelTurn:
        content = [{"type": "tool_use", "id": use.id, "name": use.name, "input": use.input} for use in uses]
        return ModelTurn(content, [], uses, "tool_use", Usage(cost_usd=0.0), self.model)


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
        run: Callable[..., Any] = subprocess.run,
        installed: Callable[[str], list[ControlTarget]] = find_installed,
        allow_wait_s: float = ALLOW_WAIT_S,
    ) -> None:
        if mode not in ("drive", "background"):
            raise ValueError(f"live control runs in drive or background mode, not {mode}")
        self._jobs = jobs
        self._model = model
        self._decider = decider
        self.mode = mode
        self._denied = denied
        self._elements = elements
        self._show = show
        self._user_inputs = user_inputs
        self._last_user_text = last_user_text
        self._audit = audit
        self._run = run
        self._installed = installed
        self._allow_wait_s = allow_wait_s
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
        self._shown: bytes | None = None  # digest of the newest frame the voice got
        self._risky: tuple[tuple[Any, ...], int] | None = None  # the refused risky action, and the input count then
        model.on_seen = self._seen
        model.on_start = self._looked.clear

    @property
    def decider(self) -> decide.Decider:
        return self._decider

    @property
    def between_actions(self) -> bool:
        """No action runs now, and the last one ended more than SETTLE_S ago (what it typed has landed)."""
        return not self._lock.locked() and time.monotonic() - self._last_done > SETTLE_S

    @property
    def active(self) -> bool:
        """Whether a live job runs or waits for Allow now."""
        return self._job_id is not None and self._job_id in (self._jobs.running_job_id, self._jobs.waiting_job_id)

    # The session's hooks.

    def job_finished(self, snapshot: JobSnapshot) -> None:
        """Every job end; the live job's fails what still waits on it."""
        if snapshot.job_id != self._job_id:
            return
        self._job_id = None
        self._end_reason = snapshot.reason or snapshot.state
        self._ended.set()
        self._model.fail_all(f"the live job {snapshot.state}: {self._end_reason}")

    # Actions. Each returns (the result for the voice model, the client's line).

    async def act(self, kind: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        async with self._lock:
            started = time.perf_counter()
            try:
                if kind == "open_app":
                    return await self._open(args)
                refusal = await self._ensure_job(args.get("app") if self.mode == "background" else None)
                if refusal is not None:
                    return {"ok": False, "result": refusal}, refusal
                return await self._input(kind, args)
            except LiveEnded as exc:
                return {"ok": False, "result": f"Not done: {exc}"}, "The live job ended"
            finally:
                self._last_done = time.monotonic()
                log.info("live %s answered in %.0f ms", kind, (time.perf_counter() - started) * 1000)

    async def _input(self, kind: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        where, element, refusal = await self._where(args)
        if refusal is not None:
            return {"ok": False, "result": refusal}, refusal
        uses, note = self._uses(kind, args, where)
        if element is not None:
            stale = await self._recheck(element, args)
            if stale is not None:
                return {"ok": False, "result": stale}, "Stale element"
        gate = await self._gate(kind, args, note, element)
        if gate is not None:
            return {"ok": False, "needs_confirmation": True, "result": gate}, "Asked the user first"
        results = await self._model.request([*uses, self._model.use("screenshot", {})])
        return await self._answer(results, note, args), note

    # Steps of an action.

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
        except JobBusy:
            return "Not done: another job is running. Stop it first with stop_task, or wait for it."
        self._target = target
        return await self._wait_look()

    async def _wait_look(self) -> str | None:
        if self._looked.is_set():
            return None if self._shot is not None else DENIED_FRONT
        looked = asyncio.ensure_future(self._looked.wait())
        ended = asyncio.ensure_future(self._ended.wait())
        try:
            await asyncio.wait({looked, ended}, timeout=self._allow_wait_s, return_when=asyncio.FIRST_COMPLETED)
        finally:
            looked.cancel()
            ended.cancel()
        if self._looked.is_set():
            return None if self._shot is not None else DENIED_FRONT
        if self._ended.is_set():
            return NOT_STARTED if "allow" in self._end_reason else f"Not done: the live job ended ({self._end_reason})."
        return STILL_WAITING if self._job_id == self._jobs.waiting_job_id else NO_FRAME

    async def _where(self, args: dict[str, Any]) -> tuple[list[int] | None, Element | None, str | None]:
        """The pixel to act at (None: where the pointer is), the element when one was named, or a refusal."""
        number = args.get("element")
        if isinstance(number, int) and not isinstance(number, bool):
            found = None if self._table is None else self._table.get(number)
            if found is None:
                return None, None, NO_ELEMENT.format(n=number)
            return found[1], found[0], None
        description = args.get("target")
        if isinstance(description, str) and description.strip():
            if self._table is None or len(self._table.items) < 2:
                if self._table is not None and self._table.items:
                    element, pixel = next(iter(self._table.items.values()))
                    return pixel, element, None
                return None, None, NO_TARGET
            options = self._table.options()
            (answer,) = await self._decider.decide([decide.target(options)], text=description, images=self._images())
            number = int(answer.choice.split(" ", 1)[0].lstrip("#")) if answer.choice else -1
            found = self._table.get(number)
            if found is None:
                return None, None, NO_TARGET
            log.info("live target: %s chose #%d (%.0f ms)", answer.backend, number, answer.latency_ms)
            return found[1], found[0], None
        x, y = args.get("x"), args.get("y")
        if isinstance(x, int) and isinstance(y, int) and not isinstance(x, bool) and not isinstance(y, bool):
            return [x, y], None, None
        return None, None, None

    def _uses(self, kind: str, args: dict[str, Any], where: list[int] | None) -> tuple[list[ToolUse], str]:
        """The computer actions of one voice action, and a short note (never the typed text)."""
        at = {} if where is None else {"coordinate": where}
        use = self._model.use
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

    async def _recheck(self, element: Element, args: dict[str, Any]) -> str | None:
        """Refused as stale unless the element under its centre (or a parent) still has its role and name."""
        if self._elements is None or self._pid is None:
            return None
        reader, pid = self._elements, self._pid
        try:
            found = await asyncio.to_thread(reader.at, pid, element.centre)
        except Exception as exc:
            log.warning("live: element re-check failed: %s", type(exc).__name__)
            found = []
        if (element.role, element.name) in found:
            return None
        what = f'{element.short_role} "{element.name}"' if element.name else element.short_role
        return STALE.format(n=args.get("element", "?"), what=what)

    async def _gate(self, kind: str, args: dict[str, Any], note: str, element: Element | None) -> str | None:
        """None when the action may run; else the refusal that makes the voice ask the user first."""
        if kind == "scroll":
            return None
        parts = [f"App: {self._front or 'unknown'}.", f"Action: {note}."]
        if element is not None:
            parts.append(f'On the element: {element.short_role} "{element.name}".')
        elif isinstance(args.get("target"), str):
            parts.append(f"On: {args['target']}.")
        if kind == "type_text" and isinstance(args.get("text"), str):
            parts.append(f"Text typed: {args['text'][:TYPED_FOR_RISK]}")
        text = " ".join(parts)
        try:
            (answer,) = await self._decider.decide([decide.risk()], text=text)
            risky, why = decide.risky_score(answer), "the decision model rated it high-risk"
            log.info("live risk: %s scored %.1f (%.0f ms)", answer.backend, answer.score or 0, answer.latency_ms)
        except decide.MalformedDecision as exc:
            risky, why = True, "the risk could not be judged"
            log.warning("live risk: %s", exc)
        signature = (kind, note, element, args.get("target"), args.get("text"), args.get("keys"))
        if not risky:
            return None
        if args.get("confirmed") is True and await self._confirmed(signature):
            log.info("live: a risky %s confirmed by the user", kind)
            self._risky = None
            return None
        if args.get("confirmed") is True:
            return NOT_CONFIRMED
        self._risky = (signature, self._user_inputs())
        return RISKY.format(why=why)

    async def _confirmed(self, signature: tuple[Any, ...]) -> bool:
        """The same risky action was refused, the user spoke since, and what they said was meant for Jarvis."""
        if self._risky is None or self._risky[0] != signature or self._user_inputs() <= self._risky[1]:
            return False
        try:
            (answer,) = await self._decider.decide([decide.addressed_to_agent()], text=self._last_user_text())
        except decide.MalformedDecision:
            return False
        return (answer.probability or 0.0) >= 0.5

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
        if self._table is not None and self._table_new:
            out["elements"] = self._table.lines()
            self._table_new = False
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
        return await self._after_open(f"opened {what}"), f"Opened {what}"

    async def _after_open(self, said: str) -> dict[str, Any]:
        results = await self._model.request([self._model.use("screenshot", {})])
        out = await self._answer([{"content": said}, *results], said, {})
        out["result"] = said
        return out

    def _images(self) -> list[bytes]:
        return [] if self._shot is None else [self._shot.data]

    # Frames.

    async def _seen(self, job_id: str, shot: Screenshot, frame: Frame, kept: bool, pid: int | None, frontmost: str | None) -> None:
        if job_id != self._job_id:
            return
        self._front = frontmost
        if not kept:
            self._shot, self._table = None, None  # a denied app is in front: nothing of it is kept or shown
            self._looked.set()
            return
        digest = hashlib.sha256(shot.data).digest()
        changed = digest != self._shown
        self._shot, self._frame, self._pid = shot, frame, pid
        if changed or self._table is None:
            elements: list[Element] = []
            if self._elements is not None and pid is not None:
                reader = self._elements
                try:
                    elements = await asyncio.to_thread(reader.list, pid)
                except Exception as exc:
                    log.warning("live: the app's elements could not be read: %s", type(exc).__name__)
            self._table, self._table_new = ElementTable(elements, frame), True
        if changed:
            what = "the app's window" if self.mode == "background" else "the screen"
            if await self._show(shot, f"[screen while Jarvis acts] {what} now"):
                self._shown = digest
        self._looked.set()
