"""Voice tools: the registry, the policy every call passes, and the runner that executes calls.

The session hands the backend's ``ToolCall`` and ``ToolCancel`` events to a ``ToolRunner``. The runner
looks the tool up in a ``ToolRegistry``, asks ``policy`` whether it may run, runs its handler under the
tool's deadline, and answers through two callbacks: one returns the result to the live model, the
other tells the client with a ``tool`` message. It keeps results by call_id, so a repeated call never
runs twice and a cancelled call never runs late.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from jarvis.live.base import ToolScheduling

log = logging.getLogger(__name__)

T = TypeVar("T")
ToolPhase = Literal["start", "ok", "error", "denied", "cancelled"]
Sleep = Callable[[float], Awaitable[None]]

RESULT_HISTORY = 256  # results kept by call_id
# A refusal or an unknown-tool error is ready in the same moment as the call, while the response that
# carries the call may still be playing its spoken preamble. "when_idle" lets that preamble finish and
# then starts a response for the answer; "interrupt" would cut the preamble off mid-word.
IMMEDIATE_SCHEDULING: ToolScheduling = "when_idle"
HALTED_REASON = "The user halted me. I cannot use tools until they press Resume."
NOT_LIVE_REASON = "The live session is not connected, so the tool cannot run."
BUSY_ERROR = "busy"
# The result a call gets when the user pressed Stop before its own result started a reply: the
# provider conversation still holds the function call, and an open call left the model waiting for it
# after resume. "Ask before trying it again" made the model ask for permission when the
# user simply asked again (2 of 4), so a repeated request is named as the reason to call again.
HALTED_CALL_REASON = "Cancelled because the user pressed Stop. Nothing was read. If the user asks for it again, call the tool again."
TOOL_CANCELLED_BY_HALT = "Cancelled: the session was halted"
# The call that holds the tool will start a response with its own result. A busy answer that started
# one too would cut whatever the model is saying, so it is only recorded for the model.
BUSY_SCHEDULING: ToolScheduling = "silent"


class ToolFailure(Exception):
    """A tool could not do its work. The message is a short reason the voice model can say."""


class DeadlineExceeded(Exception):
    """``within`` gave up waiting. Kept apart from TimeoutError so a handler's own timeouts are never mistaken for it."""


class DeliveryHalted(Exception):
    """Raised by ``send_result``: the session was halted before this result went out, so nothing was sent.

    The runner then closes the call with the halted closing result instead.
    """


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """A handler's result, and the short line the client shows for it (never image or file content).

    ``phase`` "denied" marks a refusal the handler itself decided, such as a busy worker, so the client
    shows it like a policy refusal.
    """

    result: dict[str, Any]
    text: str
    phase: Literal["ok", "denied"] = "ok"
    scheduling: ToolScheduling | None = None  # for this result only; None means the tool's own scheduling


@dataclass(frozen=True, slots=True)
class SessionView:
    """The session state that the policy reads, taken when a call arrives."""

    live: bool
    halted: bool
    screen_on: bool
    # Seconds since the user last finished speaking or typed text, None if they have not yet.
    user_input_age_s: float | None = None
    temporary: bool = False


Handler = Callable[[dict[str, Any]], Awaitable[ToolOutcome]]
Precondition = Callable[[SessionView], "str | None"]  # the refusal sentence, or None when the tool may run


@dataclass(frozen=True, slots=True, kw_only=True)
class Tool:
    name: str
    description: str  # for the voice model
    parameters: dict[str, Any]  # JSON schema of the arguments
    handler: Handler
    scheduling: ToolScheduling  # how the result is delivered to the model
    start_text: str  # the client's line while the tool runs
    deadline_s: float  # the handler is cancelled after this long and the call fails
    precondition: Precondition | None = None
    max_concurrent: int = 1  # calls that may run at once
    max_waiting: int = 0  # further calls that wait for a free place; a call beyond them is answered "busy"

    def __post_init__(self) -> None:
        if self.max_concurrent < 1:
            raise ValueError(f"tool {self.name!r}: max_concurrent must be at least 1, got {self.max_concurrent}")
        if self.max_waiting < 0:
            raise ValueError(f"tool {self.name!r}: max_waiting must not be negative, got {self.max_waiting}")

    def declaration(self) -> dict[str, Any]:
        """The provider-neutral declaration for SessionConfig.tools."""
        return {"name": self.name, "description": self.description, "parameters": self.parameters}


class ToolRegistry:
    def __init__(self, tools: Iterable[Tool]) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"tool {tool.name!r} is registered twice")
            self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def declarations(self) -> list[dict[str, Any]]:
        return [tool.declaration() for tool in self._tools.values()]


def policy(tool: Tool, view: SessionView) -> str | None:
    """Whether ``tool`` may run now: None, or the sentence the model says to explain the refusal.

    Every tool call passes through this one function: it is the only gate before a tool runs.
    """
    if view.halted:
        return HALTED_REASON
    if not view.live:
        return NOT_LIVE_REASON
    if tool.precondition is not None:
        return tool.precondition(view)
    return None


async def within(aw: Awaitable[T], seconds: float, sleep: Sleep) -> T:
    """The result of ``aw``, or DeadlineExceeded after ``seconds`` measured with ``sleep``.

    On the deadline ``aw`` is cancelled and its cleanup has run before this returns. ``sleep`` is a
    parameter so tests drive the clock by hand.
    """
    work = asyncio.ensure_future(aw)
    timer = asyncio.ensure_future(sleep(seconds))
    try:
        await asyncio.wait((work, timer), return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        work.cancel()
        timer.cancel()
        await asyncio.gather(work, timer, return_exceptions=True)
        raise
    timer.cancel()
    if work.done():
        await asyncio.gather(timer, return_exceptions=True)
        return work.result()
    work.cancel()
    await asyncio.gather(work, timer, return_exceptions=True)
    raise DeadlineExceeded(f"gave up after {seconds:g} s")


SendResult = Callable[[str, str, dict[str, Any], ToolScheduling], Awaitable[None]]
Notify = Callable[[str, str, ToolPhase, str], Awaitable[None]]


@dataclass(slots=True)
class _Call:
    name: str
    # "running": the call waits for a place or its handler may still run, and a cancel stops it;
    # "delivering": the result is on its way to the model and is no longer stopped; "done": delivered,
    # or failed to be; "cancelled": stopped, its closing result (``answer``) still to be sent.
    state: Literal["running", "delivering", "done", "cancelled"] = "running"
    result: dict[str, Any] | None = None  # what the model received for the call; None when nothing reached it
    scheduling: ToolScheduling | None = None
    started: bool = False  # the client was told "start"
    cancel_text: str = ""
    answer: str | None = None  # set by a cancel that closes the call in the provider conversation
    # The user pressed Stop before this call's result started a reply: the halted closing result
    # replaces it (see ToolRunner.withdraw).
    stopped: bool = False
    # The backend removed the call and its result from the provider conversation (see ToolRunner.forget).
    removed: bool = False


class ToolRunner:
    """Executes the voice model's tool calls.

    - A repeated call_id gets the stored result again and the handler does not run again; a repeat
      of a call that is still running, being delivered or cancelled, or whose result never reached
      the model, is ignored.
    - A cancelled call (``cancel``, ``cancel_all``) stops its handler and is stored, so it never runs
      late. A cancel for a call_id not seen yet is stored too. Only a running call is cancelled: once
      its result is being delivered, the result goes out.
    - A cancel with ``answer`` comes from the brain itself while the provider conversation still
      holds the call (a halt): the call is closed with the result ``{"cancelled": true, "reason":
      answer}``, delivered "silent". An open call made the model wait for it and never call the tool
      again. A cancel without ``answer`` comes from the provider, whose call is gone:
      it sends nothing, and also takes back a closing result not sent yet. Exactly one result per
      call reaches the model, and the stored result is that one.
    - A provider cancel of a call whose result was delivered means the result never reached the
      model (it was still queued when the connection dropped), so the stored result is cleared.
    - A call the backend removed from the provider conversation with its result (``forget``: the
      user heard nothing generated from the result) is over. Its stored result is cleared and never
      sent again; a repeat of its call_id is ignored. The client is told nothing new.
    - A tool runs at most ``max_concurrent`` calls at once. Up to ``max_waiting`` further calls wait
      for a free place and get one in call order; a call beyond them gets ``{"error": "busy"}``,
      delivered "silent" (see BUSY_SCHEDULING). A call holds its place from the moment it gets it
      until its run ends, or until its task ends if it was cancelled before the run began; a freed
      place goes straight to the first waiting call. The deadline counts from the call's arrival, so
      a call can fail on its deadline while it waits. When a waiting call gets its place, ``policy``
      is asked again (the user may have stopped sharing meanwhile); a refusal then is the normal
      refusal result. A waiting call is cancelled like a running one and then never runs, and the
      client is told "start" only once the call has its place.
    - A result the user stopped before it started a reply is replaced by the halted closing result
      ``{"cancelled": true, "reason": HALTED_CALL_REASON}``, delivered "silent", and the client is
      told the call was cancelled: when ``send_result`` raises DeliveryHalted (the session was halted
      before the result went out), and for the calls given to ``withdraw`` (the backend took their
      results back at a halt). The model must not hold data the user stopped.
    - A refusal by ``policy`` is a normal result ``{"refused": true, "reason": ...}``, delivered
      "when_idle" like an unknown-tool error (see IMMEDIATE_SCHEDULING). While halted every result is
      delivered with scheduling "silent", so nothing makes the model speak.
    - Failures are results ``{"error": "<short reason>"}``: a ToolFailure's message, the deadline, an
      unknown tool name, or an unexpected exception (logged with its traceback).
    - ``busy`` is true while any call runs, is delivered or is being closed; ``on_idle`` is called
      each time the runner stops being busy.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        view: Callable[[], SessionView],
        send_result: SendResult,
        notify: Notify,
        sleep: Sleep = asyncio.sleep,
        history: int = RESULT_HISTORY,
        on_idle: Callable[[], None] | None = None,
    ) -> None:
        self._registry = registry
        self._view = view
        self._send_result = send_result
        self._notify = notify
        self._sleep = sleep
        self._history = history
        self._on_idle = on_idle
        self._calls: OrderedDict[str, _Call] = OrderedDict()
        self._holders: dict[str, set[str]] = {}  # tool name -> the call_ids whose runs hold it
        # tool name -> the calls waiting for a place, in call order, each with the future its place is given by
        self._waiting: dict[str, OrderedDict[str, asyncio.Future[None]]] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}  # call_id -> its task, while it runs
        self._closing: set[asyncio.Task[None]] = set()  # tasks that close cancelled calls

    def declarations(self) -> list[dict[str, Any]]:
        return self._registry.declarations()

    @property
    def busy(self) -> bool:
        """Whether a call is running, being delivered, or being closed after a cancel."""
        return bool(self._tasks or self._closing)

    def call(self, call_id: str, name: str, args: dict[str, Any]) -> None:
        """Handle one ToolCall. The work and every message it causes run in a task."""
        known = self._calls.get(call_id)
        if known is not None:
            self._calls.move_to_end(call_id)
            if known.state == "done" and known.result is not None:
                log.info("repeated tool call %s (%s): sending the stored result again", call_id, name)
                assert known.scheduling is not None
                stored_name, result, scheduling = known.name, known.result, known.scheduling
                self._start(call_id, known, lambda: self._resend(call_id, stored_name, result, scheduling))
            else:
                log.info("repeated tool call %s (%s) ignored: it is %s", call_id, name, known.state)
            return
        entry = _Call(name)
        self._remember(call_id, entry)
        tool = self._registry.get(name)
        if tool is None:
            log.warning("tool call %s names an unknown tool %r", call_id, name)
            result = {"error": f"There is no tool named {name}."}
            text = f"Unknown tool {name}"
            self._start(call_id, entry, lambda: self._answer(call_id, entry, result, IMMEDIATE_SCHEDULING, "error", text))
            return
        reason = policy(tool, self._view())
        if reason is not None:
            log.info("tool call %s (%s) refused: %s", call_id, name, reason)
            result = {"refused": True, "reason": reason}
            self._start(call_id, entry, lambda: self._answer(call_id, entry, result, IMMEDIATE_SCHEDULING, "denied", reason))
            return
        holders = self._holders.setdefault(name, set())
        place: asyncio.Future[None] | None = None
        if len(holders) >= tool.max_concurrent:
            waiting = self._waiting.get(name, {})
            if len(waiting) >= tool.max_waiting:
                log.info(
                    "tool call %s (%s) refused: %d calls of the tool are running and %d waiting",
                    call_id, name, len(holders), len(waiting),
                )
                text = f"{name} is already running"
                self._start(call_id, entry, lambda: self._answer(call_id, entry, {"error": BUSY_ERROR}, BUSY_SCHEDULING, "error", text))
                return
            log.info("tool call %s (%s) waits for a free place behind %d waiting calls", call_id, name, len(waiting))
            place = asyncio.get_running_loop().create_future()
            self._waiting.setdefault(name, OrderedDict())[call_id] = place
        else:
            holders.add(call_id)
        self._start(call_id, entry, lambda: self._run(call_id, entry, tool, args, place))

    def cancel(self, ids: Iterable[str], text: str, *, answer: str | None = None) -> None:
        """Cancel these calls; ``text`` is the client's line for each call that had started.

        ``answer`` closes each call in the provider conversation (see the class docstring).
        """
        for call_id in ids:
            entry = self._calls.get(call_id)
            if entry is None:
                log.info("tool call %s cancelled before it arrived; it will not run", call_id)
                self._remember(call_id, _Call("", state="cancelled"))
                continue
            if answer is None and entry.state == "cancelled" and entry.answer is not None:
                log.info("tool call %s: no closing result, the provider cancelled the call", call_id)
                entry.answer = None
            if answer is None and entry.state == "done" and entry.result is not None:
                log.info("tool call %s (%s): its result never reached the model, the provider cancelled the call", call_id, entry.name)
                entry.result = entry.scheduling = None
            if entry.state != "running":
                continue
            entry.state = "cancelled"
            entry.cancel_text = text
            entry.answer = answer
            task = self._tasks.get(call_id)
            if task is not None:
                task.cancel()

    def cancel_all(self, text: str, *, answer: str | None = None) -> None:
        self.cancel([call_id for call_id, entry in self._calls.items() if entry.state == "running"], text, answer=answer)

    def withdraw(self, ids: Iterable[str]) -> None:
        """The backend took back these calls' results at a halt, before they reached the provider.

        Their calls are open again in the backend. Each is closed with the halted closing result,
        and the client is told it was cancelled (see the class docstring). A call whose result is
        still on its way to the backend is closed once that send returns.
        """
        for call_id in ids:
            entry = self._calls.get(call_id)
            if entry is None:
                log.error("tool call %s: its result was taken back, but the call is no longer known; it stays open", call_id)
                continue
            log.info("tool call %s (%s): its result was taken back at a halt; closing it as cancelled", call_id, entry.name)
            entry.stopped = True
            if entry.state == "done":
                self._spawn_closing(self._close_stopped(call_id, entry))

    def forget(self, call_id: str, reason: str) -> None:
        """The backend removed this call and its result from the provider conversation; ``reason`` says why."""
        log.info("tool call %s: removed from the provider conversation with its result (%s)", call_id, reason)
        entry = self._calls.get(call_id)
        if entry is not None:
            # Also covers a delivery whose send has not returned yet: it must not store the result.
            entry.removed = True
            entry.result = entry.scheduling = None

    async def close(self) -> None:
        self.cancel_all("Cancelled: the brain is shutting down")
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        await asyncio.gather(*self._closing, return_exceptions=True)

    # Internals.

    def _remember(self, call_id: str, entry: _Call) -> None:
        self._calls[call_id] = entry
        while len(self._calls) > self._history:
            self._calls.popitem(last=False)

    def _start(self, call_id: str, entry: _Call, work: Callable[[], Coroutine[Any, Any, None]]) -> None:
        """Run ``work()`` in a task. The coroutine is made inside the task, so a task cancelled before its
        first step leaves no coroutine that was never awaited."""
        task = asyncio.get_running_loop().create_task(self._invoke(work))
        self._tasks[call_id] = task
        task.add_done_callback(lambda done: self._task_done(call_id, entry, done))

    @staticmethod
    async def _invoke(work: Callable[[], Coroutine[Any, Any, None]]) -> None:
        await work()

    def _task_done(self, call_id: str, entry: _Call, task: asyncio.Task[None]) -> None:
        if self._tasks.get(call_id) is task:
            del self._tasks[call_id]
        # A task cancelled before its first step never ran _run, whose finally releases the tool.
        self._release(entry.name, call_id)
        if task.cancelled():
            if entry.state == "cancelled":
                # Also reached by a task cancelled before its first step, whose call still needs closing.
                log.info("tool call %s (%s) cancelled: %s", call_id, entry.name, entry.cancel_text)
                self._spawn_closing(self._close_cancelled(call_id, entry))
        elif task.exception() is not None:
            log.error("tool task for call %s failed", call_id, exc_info=task.exception())
        self._report_idle()

    def _spawn_closing(self, work: Coroutine[Any, Any, None]) -> None:
        closing = asyncio.get_running_loop().create_task(work)
        self._closing.add(closing)
        closing.add_done_callback(self._closing_done)

    def _closing_done(self, task: asyncio.Task[None]) -> None:
        self._closing.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("closing a cancelled tool call failed", exc_info=task.exception())
        self._report_idle()

    def _report_idle(self) -> None:
        if self._on_idle is not None and not self.busy:
            self._on_idle()

    def _release(self, name: str, call_id: str) -> None:
        """Take the call out of the waiting calls, or give back its place to the first waiting call. Idempotent."""
        waiting = self._waiting.get(name)
        if waiting is not None and waiting.pop(call_id, None) is not None:
            if not waiting:
                del self._waiting[name]
            return
        holders = self._holders.get(name)
        if holders is None or call_id not in holders:
            return
        holders.remove(call_id)
        while waiting:
            next_id, place = waiting.popitem(last=False)
            # A wait cancelled a moment ago (its call's cancel or deadline) is skipped: its run is ending
            # and its own release then finds nothing to do.
            if not place.done():
                holders.add(next_id)
                place.set_result(None)
                break
        if waiting is not None and not waiting:
            del self._waiting[name]
        if not holders:
            del self._holders[name]

    async def _run(self, call_id: str, entry: _Call, tool: Tool, args: dict[str, Any], place: asyncio.Future[None] | None) -> None:
        """Run the call, after waiting for ``place`` if it has no place yet, and answer it."""
        scheduling = tool.scheduling
        try:
            try:
                # One deadline from the call's arrival: the user waits for a waiting call too.
                outcome = await within(self._hold_and_handle(call_id, entry, tool, args, place), tool.deadline_s, self._sleep)
            except ToolFailure as exc:
                result, phase, text = {"error": str(exc)}, "error", str(exc)
            except DeadlineExceeded:
                reason = f"{tool.name} took longer than {tool.deadline_s:g} seconds"
                result, phase, text = {"error": reason}, "error", reason
            except Exception:
                log.exception("tool %s call %s failed", tool.name, call_id)
                reason = f"{tool.name} failed unexpectedly"
                result, phase, text = {"error": reason}, "error", reason
            else:
                result, phase, text = outcome.result, outcome.phase, outcome.text
                scheduling = outcome.scheduling or tool.scheduling
        finally:
            self._release(tool.name, call_id)
        await self._answer(call_id, entry, result, scheduling, phase, text)

    async def _hold_and_handle(
        self, call_id: str, entry: _Call, tool: Tool, args: dict[str, Any], place: asyncio.Future[None] | None
    ) -> ToolOutcome:
        if place is not None:
            await place
            if entry.state != "running":
                # Cancelled in the loop turn its place was given: the task's own cancel is on its way,
                # and _run's release passes the place on.
                raise asyncio.CancelledError
            reason = policy(tool, self._view())
            if reason is not None:
                log.info("tool call %s (%s) refused after waiting for a place: %s", call_id, tool.name, reason)
                return ToolOutcome({"refused": True, "reason": reason}, reason, "denied", IMMEDIATE_SCHEDULING)
            log.info("tool call %s (%s) got a free place", call_id, tool.name)
        entry.started = True
        await self._notify(call_id, tool.name, "start", tool.start_text)
        return await tool.handler(args)

    async def _answer(
        self, call_id: str, entry: _Call, result: dict[str, Any], scheduling: ToolScheduling, phase: ToolPhase, text: str
    ) -> None:
        """Deliver a result, then tell the client. From here on a cancel no longer stops the call."""
        entry.state = "delivering"
        if self._view().halted:
            scheduling = "silent"  # recorded for the model, but nothing may make it speak while halted
        try:
            failure = await self._deliver(call_id, entry, result, scheduling)
        except DeliveryHalted:
            log.info("tool call %s (%s): halted before its result went out; closing it as cancelled", call_id, entry.name)
            entry.stopped = True
            failure = None
        if entry.stopped and failure is None:
            # Withheld (above), or taken back by the backend while this send waited (withdraw).
            await self._close_stopped(call_id, entry)
            return
        if failure is not None:
            phase, text = "error", f"The result could not be delivered: {failure}"
        await self._notify(call_id, entry.name, phase, text)

    async def _close_stopped(self, call_id: str, entry: _Call) -> None:
        """Send the halted closing result for a call whose own result the user stopped, then tell the client."""
        entry.state = "delivering"
        failure = await self._deliver(call_id, entry, {"cancelled": True, "reason": HALTED_CALL_REASON}, "silent")
        if failure is not None:
            await self._notify(call_id, entry.name, "error", f"The result could not be delivered: {failure}")
        else:
            await self._notify(call_id, entry.name, "cancelled", TOOL_CANCELLED_BY_HALT)

    async def _close_cancelled(self, call_id: str, entry: _Call) -> None:
        """Send a cancelled call's closing result, if it has one, then tell the client if it was told "start"."""
        if entry.answer is not None:
            entry.state = "delivering"
            await self._deliver(call_id, entry, {"cancelled": True, "reason": entry.answer}, "silent")
        if entry.started:
            await self._notify(call_id, entry.name, "cancelled", entry.cancel_text)

    async def _deliver(self, call_id: str, entry: _Call, result: dict[str, Any], scheduling: ToolScheduling) -> str | None:
        """Send the call's one result and store it if it reached the model. Returns None, or the failure's type name."""
        try:
            await self._send_result(call_id, entry.name, result, scheduling)
        except DeliveryHalted:
            raise
        except Exception as exc:
            log.warning("tool result for call %s (%s) not delivered: %s: %s", call_id, entry.name, type(exc).__name__, exc)
            entry.state = "done"
            return type(exc).__name__
        entry.state = "done"
        if not entry.removed:
            entry.result, entry.scheduling = result, scheduling
        return None

    async def _resend(self, call_id: str, name: str, result: dict[str, Any], scheduling: ToolScheduling) -> None:
        try:
            await self._send_result(call_id, name, result, scheduling)
        except Exception as exc:
            log.warning("stored tool result for call %s (%s) not delivered again: %s: %s", call_id, name, type(exc).__name__, exc)
