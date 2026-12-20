"""Voice tools: registry, policy, the runner's idempotency, busy, cancel and deadline rules, and snapshot reassembly."""

import asyncio
import gc
import json
import logging
import unittest
import warnings
from collections.abc import Callable
from typing import Any

from jarvis.tools.catalog import voice_tools
from jarvis.tools.registry import (
    HALTED_CALL_REASON,
    HALTED_REASON,
    TOOL_CANCELLED_BY_HALT,
    DeliveryHalted,
    NOT_LIVE_REASON,
    DeadlineExceeded,
    SessionView,
    Tool,
    ToolFailure,
    ToolOutcome,
    ToolRegistry,
    ToolRunner,
    policy,
    within,
)
from jarvis import schema
from jarvis.tools.look import LOOK_MAX_CONCURRENT, LOOK_MAX_WAITING
from jarvis.tools.snapshot import (
    FIRST_PIECE_TIMEOUT_S,
    JPEG_MAGIC,
    MAX_SNAPSHOT_BYTES,
    SHARE_WINDOW_S,
    TRANSFER_TIMEOUT_S,
    PNG_MAGIC,
    Snapshot,
    SnapshotBroker,
    SnapshotError,
    media_type_of,
)
from jarvis.wire import FLAG_FIRST, FLAG_LAST, HEADER_SIZE, Frame, Kind

LIVE = SessionView(live=True, halted=False, screen_on=True)
PIECE_PAYLOAD = 8192 - HEADER_SIZE  # the web sender's largest piece


class ManualClock:
    """A sleep function whose time only moves when the test calls advance()."""

    def __init__(self) -> None:
        self.now = 0.0
        self._sleepers: list[tuple[float, asyncio.Future[None]]] = []

    async def sleep(self, seconds: float) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._sleepers.append((self.now + seconds, future))
        await future

    def advance(self, seconds: float) -> None:
        self.now += seconds
        for deadline, future in self._sleepers:
            if deadline <= self.now and not future.done():
                future.set_result(None)
        self._sleepers = [(d, f) for d, f in self._sleepers if not f.done()]

    def waiting(self) -> list[float]:
        """Seconds left for every sleeper still waiting."""
        return sorted(d - self.now for d, f in self._sleepers if not f.done())


class FakeVision:
    """VisionClient for tests: records sizes and questions (never the bytes) and answers, fails or blocks."""

    def __init__(self, answer: str = "The value is 4719.", *, error: Exception | None = None, block: bool = False) -> None:
        self.answer = answer
        self.error = error
        self.block = block
        self.calls: list[tuple[int, str, str]] = []
        self.started = asyncio.Event()
        self.cancelled = False

    async def describe(self, image: bytes, media_type: str, question: str) -> str:
        self.calls.append((len(image), media_type, question))
        self.started.set()
        try:
            if self.block:
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        if self.error is not None:
            raise self.error
        return self.answer


async def until(probe: Callable[[], Any], timeout: float = 2.0) -> Any:
    async with asyncio.timeout(timeout):
        while not (value := probe()):
            await asyncio.sleep(0.002)
    return value


def pieces(data: bytes, stream: int, first_seq: int = 0, kind: Kind = Kind.SNAPSHOT) -> list[Frame]:
    """``data`` as the web sender splits it: pieces of at most 8 KB with FIRST and LAST flags."""
    frames = []
    for index, offset in enumerate(range(0, len(data), PIECE_PAYLOAD)):
        flags = (FLAG_FIRST if offset == 0 else 0) | (FLAG_LAST if offset + PIECE_PAYLOAD >= len(data) else 0)
        frames.append(Frame(kind, flags, stream, first_seq + index, 0, data[offset : offset + PIECE_PAYLOAD]))
    return frames


def png(size: int) -> bytes:
    return (PNG_MAGIC + b"PIXELDATA" * size)[:size]


class Recorder:
    """The runner's two callbacks, recording what it sends."""

    def __init__(self, view: SessionView = LIVE) -> None:
        self.view = view
        self.results: list[tuple[str, str, dict[str, Any], str]] = []
        self.messages: list[tuple[str, str, str, str]] = []
        self.send_gate: asyncio.Event | None = None
        self.send_error: Exception | None = None
        self.halted_before_send = False  # the session's rule: no result that could start a reply while halted

    async def send_result(self, call_id: str, name: str, result: dict[str, Any], scheduling: str) -> None:
        if self.send_gate is not None:
            await self.send_gate.wait()
        if self.send_error is not None:
            raise self.send_error
        if self.halted_before_send and scheduling != "silent":
            raise DeliveryHalted()
        self.results.append((call_id, name, result, scheduling))

    async def notify(self, call_id: str, name: str, phase: str, text: str) -> None:
        self.messages.append((call_id, name, phase, text))

    def phases(self, call_id: str) -> list[str]:
        return [phase for cid, _, phase, _ in self.messages if cid == call_id]


class RegistryTest(unittest.TestCase):
    def test_voice_tools_declare_look_closely_only(self) -> None:
        registry = voice_tools(SnapshotBroker(lambda i, s: asyncio.sleep(0), lambda i: None), FakeVision(), None, lambda: 0, capped=lambda: False)
        self.assertEqual(registry.names(), ["look_closely"])
        (declaration,) = registry.declarations()
        self.assertEqual(set(declaration), {"name", "description", "parameters"})
        self.assertEqual(declaration["parameters"]["required"], ["question"])
        self.assertIn("Never guess such text.", declaration["description"])

    def test_without_a_vision_client_no_tool_is_offered(self) -> None:
        # Measured: a tool that can only answer "not installed" made the model promise to zoom in.
        registry = voice_tools(SnapshotBroker(lambda i, s: asyncio.sleep(0), lambda i: None), None, None, lambda: 0, capped=lambda: False)
        self.assertEqual((registry.names(), registry.declarations()), ([], []))

    def test_max_concurrent_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            make_tool("t", lambda args: asyncio.sleep(0), max_concurrent=0)

    def test_no_call_waits_unless_the_tool_says_so(self) -> None:
        tool = Tool(
            name="t", description="d", parameters={"type": "object"}, handler=lambda args: asyncio.sleep(0),
            scheduling="interrupt", start_text="running t", deadline_s=1.0,
        )
        self.assertEqual(tool.max_waiting, 0)
        with self.assertRaises(ValueError):
            make_tool("t", lambda args: asyncio.sleep(0), max_waiting=-1)

    def test_duplicate_names_are_rejected(self) -> None:
        tool = make_tool("t", lambda args: asyncio.sleep(0))
        with self.assertRaises(ValueError):
            ToolRegistry([tool, tool])

    def test_policy_refuses_halted_not_live_and_failed_precondition_in_that_order(self) -> None:
        tool = make_tool("t", lambda args: asyncio.sleep(0), precondition=lambda v: None if v.screen_on else "share first")
        self.assertIsNone(policy(tool, LIVE))
        self.assertEqual(policy(tool, SessionView(live=True, halted=True, screen_on=False)), HALTED_REASON)
        self.assertEqual(policy(tool, SessionView(live=False, halted=False, screen_on=False)), NOT_LIVE_REASON)
        self.assertEqual(policy(tool, SessionView(live=True, halted=False, screen_on=False)), "share first")


def make_tool(
    name: str, handler: Any, *, precondition: Any = None, deadline_s: float = 20.0, max_concurrent: int = 1, max_waiting: int = 0
) -> Tool:
    return Tool(
        name=name, description="d", parameters={"type": "object"}, handler=handler, scheduling="interrupt",
        start_text=f"running {name}", deadline_s=deadline_s, precondition=precondition, max_concurrent=max_concurrent,
        max_waiting=max_waiting,
    )


class RunnerTest(unittest.IsolatedAsyncioTestCase):
    def make_runner(self, *tools: Tool, view: SessionView = LIVE, sleep: Any = asyncio.sleep, history: int = 256) -> Recorder:
        self.recorder = Recorder(view)
        self.idle_reports = 0
        self.runner = ToolRunner(
            ToolRegistry(tools), view=lambda: self.recorder.view, send_result=self.recorder.send_result,
            notify=self.recorder.notify, sleep=sleep, history=history, on_idle=self.report_idle,
        )
        return self.recorder

    def report_idle(self) -> None:
        self.assertFalse(self.runner.busy)
        self.idle_reports += 1

    async def asyncTearDown(self) -> None:
        await self.runner.close()

    async def test_busy_until_the_result_is_delivered_then_idle_is_reported_once(self) -> None:
        release = asyncio.Event()

        async def handler(args: dict[str, Any]) -> ToolOutcome:
            await release.wait()
            return ToolOutcome({}, "done")

        rec = self.make_runner(make_tool("t", handler))
        self.assertFalse(self.runner.busy)
        self.runner.call("c1", "t", {})
        self.assertTrue(self.runner.busy)
        await until(lambda: rec.phases("c1") == ["start"])
        rec.send_gate = asyncio.Event()
        release.set()
        await asyncio.sleep(0.01)
        self.assertTrue(self.runner.busy)  # the result is still being delivered
        self.assertEqual(self.idle_reports, 0)
        rec.send_gate.set()
        await until(lambda: self.idle_reports == 1)
        self.assertFalse(self.runner.busy)

    async def test_a_cancelled_call_is_busy_until_its_closing_result_is_sent(self) -> None:
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            await asyncio.Event().wait()
            raise AssertionError("never reached")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {})
        await until(lambda: rec.phases("c1") == ["start"])
        rec.send_gate = asyncio.Event()
        self.runner.cancel(["c1"], "stopped", answer="closed")
        await asyncio.sleep(0.01)
        self.assertTrue(self.runner.busy)
        self.assertEqual(self.idle_reports, 0)
        rec.send_gate.set()
        await until(lambda: self.idle_reports == 1)
        self.assertEqual(rec.results, [("c1", "t", {"cancelled": True, "reason": "closed"}, "silent")])

    async def test_a_handler_can_report_its_own_refusal(self) -> None:
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"refused": True, "reason": "busy elsewhere"}, "already running", "denied")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {})
        await until(lambda: rec.phases("c1") == ["start", "denied"])
        self.assertEqual(rec.results, [("c1", "t", {"refused": True, "reason": "busy elsewhere"}, "interrupt")])
        self.assertEqual(rec.messages[-1], ("c1", "t", "denied", "already running"))

    async def test_ok_result_and_messages(self) -> None:
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"answer": args["q"]}, "done")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {"q": "x"})
        await until(lambda: rec.phases("c1") == ["start", "ok"])
        self.assertEqual(rec.results, [("c1", "t", {"answer": "x"}, "interrupt")])
        self.assertEqual(rec.messages, [("c1", "t", "start", "running t"), ("c1", "t", "ok", "done")])

    async def test_failures_become_error_results(self) -> None:
        async def fails(args: dict[str, Any]) -> ToolOutcome:
            raise ToolFailure("the screen was blank")

        async def crashes(args: dict[str, Any]) -> ToolOutcome:
            raise KeyError("bug")

        rec = self.make_runner(make_tool("fails", fails), make_tool("crashes", crashes))
        with self.assertLogs("jarvis.tools.registry", logging.ERROR) as logs:
            self.runner.call("c1", "fails", {})
            self.runner.call("c2", "crashes", {})
            await until(lambda: len(rec.results) == 2)
        self.assertEqual(rec.results[0][2], {"error": "the screen was blank"})
        self.assertEqual(rec.results[1][2], {"error": "crashes failed unexpectedly"})
        self.assertIn("KeyError", "\n".join(logs.output))
        self.assertEqual((rec.phases("c1"), rec.phases("c2")), (["start", "error"], ["start", "error"]))

    async def test_unknown_tool_gets_an_error_result_and_an_error_message(self) -> None:
        rec = self.make_runner()
        self.runner.call("c1", "run_task", {})
        await until(lambda: rec.results)
        # Ready in the same moment as the call: it must not cut the call's spoken preamble.
        self.assertEqual(rec.results, [("c1", "run_task", {"error": "There is no tool named run_task."}, "when_idle")])
        self.assertEqual(rec.messages, [("c1", "run_task", "error", "Unknown tool run_task")])

    async def test_refusals_are_results_with_a_sentence_and_denied_messages(self) -> None:
        ran = []

        async def handler(args: dict[str, Any]) -> ToolOutcome:
            ran.append(args)
            return ToolOutcome({}, "")

        tool = make_tool("t", handler, precondition=lambda v: None if v.screen_on else "Share a window first.")
        rec = self.make_runner(tool, view=SessionView(live=True, halted=False, screen_on=False))
        self.runner.call("c1", "t", {})
        await until(lambda: rec.results)
        rec.view = SessionView(live=False, halted=False, screen_on=True)
        self.runner.call("c2", "t", {})
        await until(lambda: len(rec.results) == 2)
        rec.view = SessionView(live=True, halted=True, screen_on=True)
        self.runner.call("c3", "t", {})
        await until(lambda: len(rec.results) == 3)
        self.assertEqual(
            [(r[2], r[3]) for r in rec.results],
            [
                # Ready in the same moment as the call: the call's spoken preamble plays to its end first.
                ({"refused": True, "reason": "Share a window first."}, "when_idle"),
                ({"refused": True, "reason": NOT_LIVE_REASON}, "when_idle"),
                # While halted nothing may make the model speak.
                ({"refused": True, "reason": HALTED_REASON}, "silent"),
            ],
        )
        self.assertEqual([m[2] for m in rec.messages], ["denied"] * 3)
        self.assertEqual(rec.messages[0][3], "Share a window first.")
        self.assertEqual(ran, [])

    async def test_a_second_call_while_one_runs_is_busy(self) -> None:
        release = asyncio.Event()

        async def handler(args: dict[str, Any]) -> ToolOutcome:
            await release.wait()
            return ToolOutcome({"answer": "a"}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {})
        self.runner.call("c2", "t", {})
        await until(lambda: rec.results)
        self.assertEqual(rec.results, [("c2", "t", {"error": "busy"}, "silent")])  # never cuts the model
        self.assertEqual(rec.phases("c2"), ["error"])
        release.set()
        await until(lambda: len(rec.results) == 2)
        self.runner.call("c3", "t", {})  # the tool is free again
        await until(lambda: len(rec.results) == 3)
        self.assertEqual(rec.results[2][2], {"answer": "a"})

    async def test_up_to_max_concurrent_calls_run_together_each_with_its_own_result(self) -> None:
        # Measured: two looks in one response; the second was answered "busy" at once.
        gates = {cid: asyncio.Event() for cid in ("c1", "c2", "c3")}
        started: list[str] = []

        async def handler(args: dict[str, Any]) -> ToolOutcome:
            started.append(args["id"])
            await gates[args["id"]].wait()
            if args["id"] == "c2":
                raise ToolFailure("the zoom model is busy right now")
            return ToolOutcome({"answer": args["id"]}, "ok")

        rec = self.make_runner(make_tool("t", handler, max_concurrent=3))
        for call_id in ("c1", "c2", "c3", "c4"):
            self.runner.call(call_id, "t", {"id": call_id})
        await until(lambda: len(started) == 3 and rec.results)
        self.assertEqual(rec.results, [("c4", "t", {"error": "busy"}, "silent")])  # a fourth one is busy
        self.runner.cancel(["c3"], "Cancelled by the voice model")
        gates["c2"].set()
        gates["c1"].set()
        await until(lambda: len(rec.results) == 3 and rec.phases("c3") == ["start", "cancelled"])
        self.assertEqual(
            sorted(rec.results),
            [
                ("c1", "t", {"answer": "c1"}, "interrupt"),
                ("c2", "t", {"error": "the zoom model is busy right now"}, "interrupt"),
                ("c4", "t", {"error": "busy"}, "silent"),
            ],
        )
        self.assertEqual((rec.phases("c1"), rec.phases("c2")), (["start", "ok"], ["start", "error"]))
        gates["c5"] = asyncio.Event()
        gates["c5"].set()
        self.runner.call("c5", "t", {"id": "c5"})  # every place is free again
        await until(lambda: rec.phases("c5") == ["start", "ok"])

    async def test_a_result_the_session_withholds_after_a_halt_is_replaced_by_the_closing_result(self) -> None:
        # Measured: a result recorded after the halt was answered from after resume, with no new look.
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"answer": "4817"}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        rec.halted_before_send = True
        with self.assertLogs("jarvis.tools.registry", logging.INFO):
            self.runner.call("c1", "t", {})
            await until(lambda: rec.phases("c1") == ["start", "cancelled"])
        closing = ("c1", "t", {"cancelled": True, "reason": HALTED_CALL_REASON}, "silent")
        self.assertEqual(rec.results, [closing])  # exactly one result, and not the data
        self.assertEqual(rec.messages[-1][3], TOOL_CANCELLED_BY_HALT)
        self.runner.call("c1", "t", {})  # the stored result is the one the model has
        await until(lambda: len(rec.results) == 2)
        self.assertEqual(rec.results[1], closing)

    async def test_a_result_taken_back_after_delivery_is_closed_as_cancelled(self) -> None:
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"answer": "4817"}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {})
        await until(lambda: rec.phases("c1") == ["start", "ok"])
        self.runner.withdraw(["c1"])
        await until(lambda: rec.phases("c1") == ["start", "ok", "cancelled"])
        closing = ("c1", "t", {"cancelled": True, "reason": HALTED_CALL_REASON}, "silent")
        self.assertEqual(rec.results, [("c1", "t", {"answer": "4817"}, "interrupt"), closing])
        self.runner.call("c1", "t", {})
        await until(lambda: len(rec.results) == 3)
        self.assertEqual(rec.results[2], closing)

    async def test_a_result_taken_back_while_its_send_waits_is_closed_once_the_send_returns(self) -> None:
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"answer": "4817"}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        rec.send_gate = asyncio.Event()
        self.runner.call("c1", "t", {})
        await until(lambda: rec.phases("c1") == ["start"])
        await asyncio.sleep(0.01)
        self.runner.withdraw(["c1"])
        rec.send_gate.set()
        await until(lambda: rec.phases("c1") == ["start", "cancelled"])  # never told "ok"
        self.assertEqual([r[2] for r in rec.results], [{"answer": "4817"}, {"cancelled": True, "reason": HALTED_CALL_REASON}])

    async def test_a_repeated_call_id_gets_the_stored_result_without_running_again(self) -> None:
        runs = []

        async def handler(args: dict[str, Any]) -> ToolOutcome:
            runs.append(1)
            return ToolOutcome({"answer": len(runs)}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {})
        self.runner.call("c1", "t", {})  # still running: ignored
        await until(lambda: rec.phases("c1") == ["start", "ok"])
        self.runner.call("c1", "t", {})
        await until(lambda: len(rec.results) == 2)
        self.assertEqual(runs, [1])
        self.assertEqual([r[2] for r in rec.results], [{"answer": 1}, {"answer": 1}])
        self.assertEqual(rec.phases("c1"), ["start", "ok"])  # the client is not told twice

    async def test_results_are_kept_for_the_last_256_call_ids(self) -> None:
        runs = []

        async def handler(args: dict[str, Any]) -> ToolOutcome:
            runs.append(1)
            return ToolOutcome({}, "ok")

        rec = self.make_runner(make_tool("t", handler), history=3)
        for call_id in ("c1", "c2", "c3", "c4"):
            self.runner.call(call_id, "t", {})
            await until(lambda: rec.phases(call_id) == ["start", "ok"])
        self.runner.call("c1", "t", {})  # evicted: runs again
        await until(lambda: len(runs) == 5)
        self.runner.call("c4", "t", {})  # kept: the stored result
        await until(lambda: len(rec.results) == 6)
        self.assertEqual(len(runs), 5)

    async def test_cancel_stops_the_handler_sends_nothing_and_never_runs_late(self) -> None:
        started, stopped = asyncio.Event(), asyncio.Event()

        async def handler(args: dict[str, Any]) -> ToolOutcome:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
            return ToolOutcome({}, "")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {})
        await started.wait()
        self.runner.cancel(["c1"], "Cancelled by the voice model")
        await stopped.wait()
        await until(lambda: rec.phases("c1") == ["start", "cancelled"])
        self.assertEqual(rec.messages[-1][3], "Cancelled by the voice model")
        self.runner.call("c1", "t", {})  # the provider repeats it: still cancelled
        self.runner.cancel(["c0"], "Cancelled by the voice model")  # cancelled before it arrives
        self.runner.call("c0", "t", {})
        await asyncio.sleep(0.02)
        self.assertEqual(rec.results, [])
        self.assertEqual(rec.phases("c0"), [])
        self.runner.call("c2", "t", {})  # a cancelled call frees the tool
        await until(lambda: rec.phases("c2") == ["start"])

    async def test_a_call_cancelled_before_its_task_starts_frees_the_tool(self) -> None:
        # The provider's ToolCall and ToolCancel (or a halt) can be handled in the same loop turn, so
        # the task is cancelled before its first step and the run never begins.
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"answer": "a"}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.runner.call("c1", "t", {})
            self.runner.cancel(["c1"], "Cancelled by the voice model")
            self.runner.call("c2", "t", {})  # same turn: c1 still holds the tool
            await until(lambda: rec.results)
            self.runner.call("c3", "t", {})
            await until(lambda: rec.phases("c3") == ["start", "ok"])
            gc.collect()
        self.assertEqual(rec.results, [("c2", "t", {"error": "busy"}, "silent"), ("c3", "t", {"answer": "a"}, "interrupt")])
        self.assertEqual(rec.phases("c1"), [])  # it never started, so the client was never told
        self.assertEqual([str(w.message) for w in caught if "never awaited" in str(w.message)], [])
        self.runner.call("c4", "t", {})
        self.runner.cancel_all("Cancelled: the session was halted")
        await asyncio.sleep(0.01)
        self.runner.call("c5", "t", {})
        await until(lambda: rec.phases("c5") == ["start", "ok"])

    async def test_a_cancel_during_delivery_lets_the_one_result_go_out(self) -> None:
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"answer": "a"}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        rec.send_gate = asyncio.Event()  # the session waits for the client's flush before an interrupt result
        self.runner.call("c1", "t", {})
        await until(lambda: rec.phases("c1") == ["start"])
        await asyncio.sleep(0.01)
        self.runner.cancel_all("Cancelled: the session was halted", answer="The user stopped this.")
        rec.send_gate.set()
        await until(lambda: rec.phases("c1") == ["start", "ok"])
        await asyncio.sleep(0.01)
        self.assertEqual(rec.results, [("c1", "t", {"answer": "a"}, "interrupt")])  # no closing result on top

    async def test_a_cancel_with_an_answer_closes_the_call_silently_once(self) -> None:
        # Measured: a halted call without a result left the model waiting for it after resume.
        started = asyncio.Event()

        async def handler(args: dict[str, Any]) -> ToolOutcome:
            started.set()
            await asyncio.Event().wait()
            return ToolOutcome({}, "")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {})
        await started.wait()
        self.runner.cancel_all("Cancelled: the session was halted", answer="The user stopped this.")
        self.runner.cancel_all("Cancelled: the session was halted", answer="The user stopped this.")  # a second halt
        await until(lambda: rec.phases("c1") == ["start", "cancelled"])
        closing = ("c1", "t", {"cancelled": True, "reason": "The user stopped this."}, "silent")
        self.assertEqual(rec.results, [closing])
        self.assertEqual(rec.messages[-1][3], "Cancelled: the session was halted")
        self.runner.call("c1", "t", {})  # a repeat gets the result the model already has, and never runs
        await until(lambda: len(rec.results) == 2)
        self.assertEqual(rec.results, [closing, closing])
        self.assertEqual(rec.phases("c1"), ["start", "cancelled"])

    async def test_a_call_cancelled_with_an_answer_before_its_task_starts_is_closed_too(self) -> None:
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"answer": "a"}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {})
        self.runner.cancel_all("Cancelled: the session was halted", answer="The user stopped this.")
        await until(lambda: rec.results)
        await asyncio.sleep(0.01)
        self.assertEqual(rec.results, [("c1", "t", {"cancelled": True, "reason": "The user stopped this."}, "silent")])
        self.assertEqual(rec.phases("c1"), [])  # it never started, so the client was never told

    async def test_a_provider_cancel_takes_back_a_closing_result_not_sent_yet(self) -> None:
        # The provider's call is gone (a reconnect cancelled it), so a result for it must not be sent.
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            await asyncio.Event().wait()
            return ToolOutcome({}, "")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {})
        await until(lambda: rec.phases("c1") == ["start"])
        self.runner.cancel_all("Cancelled: the session was halted", answer="The user stopped this.")
        self.runner.cancel(["c1"], "Cancelled by the voice model")  # same loop turn, before the closing task runs
        await until(lambda: rec.phases("c1") == ["start", "cancelled"])
        await asyncio.sleep(0.01)
        self.assertEqual(rec.results, [])

    async def test_a_provider_cancel_after_delivery_clears_the_stored_result(self) -> None:
        # A when_idle result still queued in the adapter when the connection dropped never reached the model.
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"answer": "a"}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {})
        await until(lambda: rec.phases("c1") == ["start", "ok"])
        self.runner.cancel(["c1"], "Cancelled by the voice model")
        self.runner.call("c1", "t", {})
        await asyncio.sleep(0.02)
        self.assertEqual(len(rec.results), 1)  # nothing stored to send again, and the call does not run again
        self.assertEqual(rec.phases("c1"), ["start", "ok"])

    async def test_a_removed_call_is_over_its_result_is_never_sent_again(self) -> None:
        # The backend deletes an unheard result with its call.
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"answer": "TIMEOUT_MS is 4817"}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        self.runner.call("c1", "t", {})
        await until(lambda: rec.phases("c1") == ["start", "ok"])
        with self.assertLogs("jarvis.tools.registry", "INFO") as logs:
            self.runner.forget("c1", "its reply was cut before the user heard a word of it")
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(logs.records[0].levelno, logging.INFO)
        line = logs.records[0].getMessage()
        self.assertIn("c1", line)
        self.assertIn("its reply was cut before the user heard a word of it", line)
        self.assertNotIn("4817", line)  # no payload in the log
        self.runner.call("c1", "t", {})
        await asyncio.sleep(0.02)
        self.assertEqual(len(rec.results), 1)  # exactly one output for the call_id, and no second run
        self.assertEqual(rec.phases("c1"), ["start", "ok"])  # the client is told nothing new

    async def test_a_call_removed_while_its_result_is_on_its_way_stores_nothing(self) -> None:
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"answer": "a"}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        rec.send_gate = asyncio.Event()
        self.runner.call("c1", "t", {})
        await until(lambda: rec.phases("c1") == ["start"])
        await asyncio.sleep(0.01)
        self.runner.forget("c1", "the output was discarded before any reply to it started")
        rec.send_gate.set()
        await until(lambda: rec.phases("c1") == ["start", "ok"])
        self.runner.call("c1", "t", {})
        await asyncio.sleep(0.02)
        self.assertEqual(len(rec.results), 1)

    async def test_a_result_that_cannot_be_delivered_is_an_error_message(self) -> None:
        async def handler(args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome({"answer": "a"}, "ok")

        rec = self.make_runner(make_tool("t", handler))
        rec.send_error = RuntimeError("backend closed")
        with self.assertLogs("jarvis.tools.registry", logging.WARNING) as logs:
            self.runner.call("c1", "t", {})
            await until(lambda: rec.phases("c1") == ["start", "error"])
        self.assertIn("RuntimeError: backend closed", "\n".join(logs.output))
        self.assertIn("could not be delivered", rec.messages[-1][3])
        rec.send_error = None
        self.runner.call("c1", "t", {})  # nothing reached the model, so there is nothing to send again
        await asyncio.sleep(0.02)
        self.assertEqual(rec.results, [])

    async def test_the_deadline_cancels_the_handler_and_fails_the_call(self) -> None:
        clock = ManualClock()
        stopped = asyncio.Event()

        async def handler(args: dict[str, Any]) -> ToolOutcome:
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
            return ToolOutcome({}, "")

        rec = self.make_runner(make_tool("look", handler, deadline_s=20.0), sleep=clock.sleep)
        self.runner.call("c1", "look", {})
        await until(lambda: clock.waiting() == [20.0])
        clock.advance(19.9)
        await asyncio.sleep(0.01)
        self.assertEqual(rec.results, [])
        clock.advance(0.1)
        await until(lambda: rec.results)
        self.assertTrue(stopped.is_set())
        self.assertEqual(rec.results[0][2], {"error": "look took longer than 20 seconds"})
        self.assertEqual(rec.phases("c1"), ["start", "error"])


class WaitingCallsTest(unittest.IsolatedAsyncioTestCase):
    """A call beyond max_concurrent waits for a free place, up to max_waiting calls (see ToolRunner)."""

    async def asyncSetUp(self) -> None:
        self.gates: dict[str, asyncio.Event] = {}
        self.started: list[str] = []
        self.running = 0
        self.most_running = 0

    async def handler(self, args: dict[str, Any]) -> ToolOutcome:
        call_id = args["id"]
        self.started.append(call_id)
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        try:
            await self.gates.setdefault(call_id, asyncio.Event()).wait()
        finally:
            self.running -= 1
        if args.get("fail"):
            raise ToolFailure("the zoom model is busy right now")
        return ToolOutcome({"answer": call_id}, "ok")

    def release(self, *ids: str) -> None:
        for call_id in ids:
            self.gates.setdefault(call_id, asyncio.Event()).set()

    def make_runner(self, tool: Tool, *, sleep: Any = asyncio.sleep, recorder: Recorder | None = None) -> Recorder:
        self.recorder = recorder or Recorder()
        self.idle_reports = 0
        self.runner = ToolRunner(
            ToolRegistry([tool]), view=lambda: self.recorder.view, send_result=self.recorder.send_result,
            notify=self.recorder.notify, sleep=sleep, on_idle=self.report_idle,
        )
        return self.recorder

    def report_idle(self) -> None:
        self.assertFalse(self.runner.busy)
        self.idle_reports += 1

    async def asyncTearDown(self) -> None:
        await self.runner.close()

    def look_tool(self, **kwargs: Any) -> Tool:
        kwargs.setdefault("max_concurrent", LOOK_MAX_CONCURRENT)
        kwargs.setdefault("max_waiting", LOOK_MAX_WAITING)
        return make_tool("look", self.handler, **kwargs)

    def call(self, *ids: str, **args: Any) -> None:
        for call_id in ids:
            self.runner.call(call_id, "look", {"id": call_id, **args})

    async def test_a_burst_of_nine_looks_is_served_three_at_a_time_in_call_order(self) -> None:
        # Measured: asked to read a list of 9 values, the model made 9 look calls in one response.
        rec = self.make_runner(self.look_tool())
        ids = [f"c{i}" for i in range(1, 10)]
        with self.assertLogs("jarvis.tools.registry", logging.INFO):
            self.call(*ids)
            self.call("c5")  # a repeat of a waiting call is ignored and takes no second place
            await until(lambda: len(self.started) == 3)
            await asyncio.sleep(0.01)
            self.assertEqual(self.started, ["c1", "c2", "c3"])
            self.assertEqual([cid for cid, *_ in rec.messages], ["c1", "c2", "c3"])  # waiting calls are not shown as running
            self.assertTrue(self.runner.busy)
            self.release("c2")  # a freed place goes to the first waiting call
            await until(lambda: len(self.started) == 4)
            self.assertEqual(self.started[-1], "c4")
            self.release(*ids)
            await until(lambda: len(rec.results) == 9)
        self.assertEqual(self.started, ids)
        self.assertEqual(self.most_running, LOOK_MAX_CONCURRENT)
        self.assertEqual(sorted(r[2]["answer"] for r in rec.results), sorted(ids))
        for call_id in ids:
            self.assertEqual(rec.phases(call_id), ["start", "ok"])
        await until(lambda: self.idle_reports == 1)

    async def test_a_call_beyond_the_running_and_waiting_places_is_busy(self) -> None:
        rec = self.make_runner(self.look_tool())
        places = LOOK_MAX_CONCURRENT + LOOK_MAX_WAITING
        self.assertGreaterEqual(places, 12)
        ids = [f"c{i}" for i in range(1, places + 2)]
        with self.assertLogs("jarvis.tools.registry", logging.INFO):
            self.call(*ids)
            await until(lambda: rec.results)
        self.assertEqual(rec.results, [(ids[-1], "look", {"error": "busy"}, "silent")])
        self.assertEqual(rec.phases(ids[-1]), ["error"])
        self.release(*ids)
        await until(lambda: len(rec.results) == places + 1)
        self.assertEqual(self.started, ids[:-1])
        self.assertEqual(self.most_running, LOOK_MAX_CONCURRENT)

    async def test_without_waiting_places_a_further_call_is_busy_at_once(self) -> None:
        rec = self.make_runner(self.look_tool(max_concurrent=1, max_waiting=0))
        self.call("c1", "c2")
        await until(lambda: rec.results)
        self.assertEqual(rec.results, [("c2", "look", {"error": "busy"}, "silent")])
        self.assertEqual(self.started, ["c1"])

    async def test_the_deadline_counts_from_the_arrival_of_a_waiting_call(self) -> None:
        clock = ManualClock()
        rec = self.make_runner(self.look_tool(max_concurrent=1, max_waiting=1, deadline_s=20.0), sleep=clock.sleep)
        self.call("c1")
        await until(lambda: clock.waiting() == [20.0])
        clock.advance(10.0)
        self.call("c2")  # waits 10 s for c1's deadline to free the place
        await until(lambda: clock.waiting() == [10.0, 20.0])
        clock.advance(10.0)
        await until(lambda: self.started == ["c1", "c2"])
        self.assertEqual(clock.waiting(), [10.0])  # the deadline it arrived with, not a new one
        clock.advance(9.9)
        await asyncio.sleep(0.01)
        self.assertEqual(len(rec.results), 1)
        clock.advance(0.1)
        await until(lambda: len(rec.results) == 2)
        self.assertEqual(rec.results[1], ("c2", "look", {"error": "look took longer than 20 seconds"}, "interrupt"))
        self.assertEqual(rec.phases("c2"), ["start", "error"])

    async def test_a_call_that_waits_past_its_deadline_fails_and_never_runs(self) -> None:
        clock = ManualClock()
        cleaning, cleaned = asyncio.Event(), asyncio.Event()

        async def slow_cleanup(args: dict[str, Any]) -> ToolOutcome:
            self.started.append(args["id"])
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await cleaned.wait()  # c1 keeps its place after its own deadline
            raise AssertionError("never reached")

        rec = self.make_runner(make_tool("look", slow_cleanup, max_waiting=1, deadline_s=20.0), sleep=clock.sleep)
        self.call("c1")
        await until(lambda: clock.waiting() == [20.0])
        clock.advance(5.0)
        self.call("c2")
        await until(lambda: clock.waiting() == [15.0, 20.0])
        clock.advance(15.0)
        await cleaning.wait()
        clock.advance(5.0)
        await until(lambda: rec.results)
        self.assertEqual(rec.results, [("c2", "look", {"error": "look took longer than 20 seconds"}, "interrupt")])
        self.assertEqual(rec.phases("c2"), ["error"])  # never told "start": it never ran
        cleaned.set()
        await until(lambda: len(rec.results) == 2)
        self.assertEqual(self.started, ["c1"])

    async def test_a_cancelled_waiting_call_leaves_the_queue_and_never_runs(self) -> None:
        rec = self.make_runner(self.look_tool(max_concurrent=1, max_waiting=2))
        self.call("c1", "c2", "c3")
        await until(lambda: self.started == ["c1"])
        self.runner.cancel(["c2"], "Cancelled by the voice model")
        await asyncio.sleep(0.01)
        self.assertEqual((rec.results, rec.phases("c2")), ([], []))  # a provider cancel sends nothing
        self.assertTrue(self.runner.busy)
        self.call("c4")  # c2's waiting place is free again
        self.release("c1")
        await until(lambda: self.started == ["c1", "c3"])
        self.release("c3", "c4")
        await until(lambda: len(rec.results) == 3)
        self.assertEqual(self.started, ["c1", "c3", "c4"])
        self.assertEqual(rec.phases("c2"), [])
        self.call("c2")  # the provider repeats it: still cancelled
        await asyncio.sleep(0.01)
        self.assertEqual(self.started, ["c1", "c3", "c4"])

    async def test_a_waiting_call_cancelled_just_after_it_got_its_place_never_runs(self) -> None:
        case = self

        class CancelC2OnC1Result(Recorder):
            async def send_result(self, call_id: str, name: str, result: dict[str, Any], scheduling: str) -> None:
                if call_id == "c1":
                    # c1's run has just handed its place to c2, whose wakeup is already queued: a cancel
                    # in the same loop turn (the provider's ToolCancel) must still keep c2 from running.
                    case.runner.cancel(["c2"], "Cancelled by the voice model")
                await super().send_result(call_id, name, result, scheduling)

        rec = self.make_runner(self.look_tool(max_concurrent=1, max_waiting=2), recorder=CancelC2OnC1Result())
        self.call("c1", "c2", "c3")
        await until(lambda: self.started == ["c1"])
        self.release("c1")
        await until(lambda: "c3" in self.started)
        self.release("c3")
        await until(lambda: len(rec.results) == 2)
        self.assertEqual(self.started, ["c1", "c3"])
        self.assertEqual(rec.phases("c2"), [])  # never told "start"
        self.assertEqual((self.runner._holders, self.runner._waiting), ({}, {}))

    async def test_cancel_all_closes_running_and_waiting_calls_and_empties_the_queue(self) -> None:
        rec = self.make_runner(self.look_tool(max_concurrent=1, max_waiting=2))
        self.call("c1", "c2", "c3")
        await until(lambda: self.started == ["c1"])
        self.runner.cancel_all(TOOL_CANCELLED_BY_HALT, answer=HALTED_CALL_REASON)
        await until(lambda: len(rec.results) == 3 and self.idle_reports == 1)
        closing = {"cancelled": True, "reason": HALTED_CALL_REASON}
        self.assertEqual(sorted(rec.results), [(cid, "look", closing, "silent") for cid in ("c1", "c2", "c3")])
        self.assertEqual(self.started, ["c1"])
        self.assertEqual([rec.phases(cid) for cid in ("c1", "c2", "c3")], [["start", "cancelled"], [], []])
        self.release("c4")
        self.call("c4")  # every place is free
        await until(lambda: rec.phases("c4") == ["start", "ok"])

    async def test_close_leaves_no_task_behind_with_waiting_calls(self) -> None:
        rec = self.make_runner(self.look_tool(max_concurrent=1, max_waiting=2))
        self.call("c1", "c2", "c3")
        await until(lambda: self.started == ["c1"])
        await self.runner.close()
        self.assertEqual(self.runner._tasks, {})  # every call's task has ended
        self.assertEqual((self.runner._holders, self.runner._waiting), ({}, {}))
        await until(lambda: self.idle_reports == 1)
        self.assertEqual(self.started, ["c1"])
        self.assertEqual(rec.results, [])  # provider calls end with the session: nothing to close
        self.assertEqual([rec.phases(cid) for cid in ("c1", "c2", "c3")], [["start", "cancelled"], [], []])
        await asyncio.sleep(0.01)
        self.assertEqual(self.started, ["c1"])  # nothing runs late

    async def test_a_failed_running_call_gives_its_place_to_a_waiting_call(self) -> None:
        rec = self.make_runner(self.look_tool(max_concurrent=1, max_waiting=1))
        self.runner.call("c1", "look", {"id": "c1", "fail": True})
        self.call("c2")
        await until(lambda: self.started == ["c1"])
        self.release("c1")
        await until(lambda: self.started == ["c1", "c2"])
        self.release("c2")
        await until(lambda: len(rec.results) == 2)
        self.assertEqual(
            rec.results,
            [("c1", "look", {"error": "the zoom model is busy right now"}, "interrupt"), ("c2", "look", {"answer": "c2"}, "interrupt")],
        )
        self.assertEqual((rec.phases("c1"), rec.phases("c2")), (["start", "error"], ["start", "ok"]))

    async def test_the_policy_is_asked_again_when_a_waiting_call_gets_its_place(self) -> None:
        # A look at a window the user stopped sharing while the call waited must not run.
        tool = self.look_tool(max_concurrent=1, max_waiting=1, precondition=lambda v: None if v.screen_on else "Share a window first.")
        rec = self.make_runner(tool)
        self.call("c1", "c2")
        await until(lambda: self.started == ["c1"])
        rec.view = SessionView(live=True, halted=False, screen_on=False)
        self.release("c1")
        await until(lambda: len(rec.results) == 2)
        self.assertEqual(rec.results[1], ("c2", "look", {"refused": True, "reason": "Share a window first."}, "when_idle"))
        self.assertEqual(rec.phases("c2"), ["denied"])
        self.assertEqual(self.started, ["c1"])


class WithinTest(unittest.IsolatedAsyncioTestCase):
    async def test_result_error_and_deadline(self) -> None:
        clock = ManualClock()
        self.assertEqual(await within(asyncio.sleep(0, "x"), 1.0, clock.sleep), "x")
        with self.assertRaises(KeyError):
            await within(self._raise(KeyError("k")), 1.0, clock.sleep)
        self.assertEqual(clock.waiting(), [])  # the timers of finished calls are gone
        task = asyncio.ensure_future(within(asyncio.Event().wait(), 4.0, clock.sleep))
        await until(lambda: clock.waiting() == [4.0])
        clock.advance(4.0)
        with self.assertRaises(DeadlineExceeded):
            await task

    async def test_a_handler_timeout_is_not_the_deadline(self) -> None:
        with self.assertRaises(TimeoutError):
            await within(self._raise(TimeoutError()), 1.0, ManualClock().sleep)

    @staticmethod
    async def _raise(exc: Exception) -> None:
        raise exc


class SnapshotBrokerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.clock = ManualClock()
        self.requests: list[tuple[int, str]] = []
        self.cancels: list[int] = []
        self.broker = SnapshotBroker(
            self.request, self.cancels.append, sleep=self.clock.sleep, max_bytes=64 * 1024, clock=lambda: self.clock.now
        )

    async def request(self, snapshot_id: int, source: str) -> None:
        self.requests.append((snapshot_id, source))

    async def start(self) -> asyncio.Task[Snapshot]:
        task = asyncio.ensure_future(self.broker.take("screen"))
        count = len(self.requests)
        await until(lambda: len(self.requests) == count + 1)
        return task

    def feed(self, frames: list[Frame]) -> None:
        for frame in frames:
            self.broker.piece(frame)

    async def test_png_and_jpeg_are_reassembled(self) -> None:
        task = await self.start()
        snapshot_id = self.requests[-1][0]
        data = png(20_000)  # three pieces
        self.feed(pieces(data, snapshot_id))
        snapshot = await task
        self.assertEqual((snapshot.data, snapshot.media_type), (data, "image/png"))
        self.assertNotIn("PIXELDATA", repr(snapshot))
        self.clock.advance(SHARE_WINDOW_S + 0.5)
        task = await self.start()
        jpeg = JPEG_MAGIC + b"\x00" * 100
        self.feed(pieces(jpeg, self.requests[-1][0], first_seq=3))
        self.assertEqual((await task).media_type, "image/jpeg")
        self.assertEqual([r[0] for r in self.requests], [0, 1])

    async def test_ids_are_u16_and_wrap(self) -> None:
        self.broker._next_id = 65535
        task = await self.start()
        self.feed(pieces(png(10), 65535))
        await task
        self.clock.advance(SHARE_WINDOW_S + 0.5)
        task = await self.start()
        self.assertEqual(self.requests[-1][0], 0)
        self.feed(pieces(png(10), 0))
        await task

    async def test_bad_magic_bytes_fail_at_once(self) -> None:
        task = await self.start()
        self.feed(pieces(b"GIF89a" + b"\x00" * 50, self.requests[-1][0]))
        with self.assertRaisesRegex(SnapshotError, "not a PNG or JPEG"):
            await task
        self.assertEqual(self.cancels, [self.requests[-1][0]])

    async def test_oversize_fails_at_once(self) -> None:
        task = await self.start()
        self.feed(pieces(png(64 * 1024 + 1), self.requests[-1][0]))
        with self.assertRaisesRegex(SnapshotError, "larger than 65536 bytes"):
            await task

    async def test_the_12_mb_limit_is_the_default(self) -> None:
        self.assertEqual(SnapshotBroker(self.request, self.cancels.append)._max_bytes, 12 * 1024 * 1024)

    def test_the_limits_match_the_protocol_file(self) -> None:
        limits = json.loads(schema.SCHEMA_PATH.read_text())["x-binary"]["kinds"]["5"]["limits"]
        self.assertEqual(
            (limits["max_bytes"], limits["first_piece_s"], limits["transfer_s"]),
            (MAX_SNAPSHOT_BYTES, FIRST_PIECE_TIMEOUT_S, TRANSFER_TIMEOUT_S),
        )

    async def test_a_missing_piece_fails_at_once(self) -> None:
        task = await self.start()
        frames = pieces(png(20_000), self.requests[-1][0])
        self.feed([frames[0], frames[2]])
        with self.assertRaisesRegex(SnapshotError, "arrived broken \\(missing piece\\)"):
            await task

    async def test_no_first_piece_within_4_seconds(self) -> None:
        task = await self.start()
        await until(lambda: self.clock.waiting() == [4.0])
        self.clock.advance(4.0)
        with self.assertRaisesRegex(SnapshotError, "no snapshot within 4 seconds"):
            await task
        self.assertEqual(self.cancels, [self.requests[-1][0]])  # the client stops encoding or sending it
        self.feed(pieces(png(10), self.requests[-1][0]))  # late: dropped as stray
        self.assertEqual(self.broker.stray_pieces, 1)

    async def test_the_transfer_may_take_8_seconds_after_the_first_piece(self) -> None:
        # A 4 MiB PNG takes about 5.1 s through the client's sender (2 pieces of 8 KB per 20 ms), more
        # than a 4 s wait from the request would allow.
        task = await self.start()
        frames = pieces(png(20_000), self.requests[-1][0])
        await until(lambda: self.clock.waiting() == [4.0])
        self.clock.advance(3.5)  # encoding took 3.5 s
        self.feed(frames[:1])
        await until(lambda: self.clock.waiting() == [8.0])
        self.clock.advance(7.9)
        await asyncio.sleep(0.01)
        self.assertFalse(task.done())
        self.feed(frames[1:])
        self.assertEqual((await task).data, png(20_000))
        self.assertEqual(self.cancels, [])

    async def test_a_transfer_over_8_seconds_fails_and_is_cancelled(self) -> None:
        task = await self.start()
        frames = pieces(png(20_000), self.requests[-1][0])
        self.feed(frames[:1])
        await until(lambda: self.clock.waiting() == [8.0])
        self.clock.advance(8.0)
        with self.assertRaisesRegex(SnapshotError, "longer than 8 seconds to arrive"):
            await task
        self.assertEqual(self.cancels, [self.requests[-1][0]])
        self.feed(frames[1:])  # the rest comes late: dropped as stray
        self.assertEqual(self.broker.stray_pieces, 2)

    async def test_pieces_of_an_unknown_id_are_dropped(self) -> None:
        self.feed(pieces(png(10), 77))  # nothing awaited
        task = await self.start()
        self.feed(pieces(png(10), 78))  # another id
        self.assertFalse(task.done())
        self.assertEqual(self.broker.stray_pieces, 2)
        self.feed(pieces(png(10), self.requests[-1][0]))
        await task

    async def test_snapshot_failed_answers_without_the_timeout(self) -> None:
        task = await self.start()
        self.broker.failed(999, "not_sharing")  # another id: ignored
        self.assertFalse(task.done())
        self.broker.failed(self.requests[-1][0], "not_sharing")
        with self.assertRaisesRegex(SnapshotError, "not sharing a window"):
            await task
        task = await self.start()
        self.broker.failed(self.requests[-1][0], "capture_failed")
        with self.assertRaisesRegex(SnapshotError, "could not take a snapshot"):
            await task
        self.assertEqual(self.cancels, [])  # the client already gave up; nothing to cancel

    async def test_one_snapshot_at_a_time_and_cancel_clears_it(self) -> None:
        task = await self.start()
        with self.assertRaisesRegex(SnapshotError, "another snapshot"):
            await self.broker.take("camera")
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.cancels, [self.requests[-1][0]])
        self.feed(pieces(png(10), self.requests[-1][0]))  # late: stray
        self.assertEqual(self.broker.stray_pieces, 1)
        task = await self.start()
        self.broker.fail_pending("the browser disconnected")
        with self.assertRaisesRegex(SnapshotError, "disconnected"):
            await task

    async def test_takes_while_a_snapshot_is_on_its_way_share_it(self) -> None:
        # Measured: two looks of one response need the same window, so they read one snapshot.
        first = await self.start()
        second = asyncio.ensure_future(self.broker.take("screen"))
        await asyncio.sleep(0.01)
        self.assertEqual(len(self.requests), 1)
        self.feed(pieces(png(20_000), self.requests[-1][0]))
        self.assertIs(await first, await second)

    async def test_a_take_within_2_s_after_arrival_shares_it_and_a_later_one_does_not(self) -> None:
        task = await self.start()
        self.feed(pieces(png(100), self.requests[-1][0]))
        snapshot = await task
        self.clock.advance(SHARE_WINDOW_S)
        self.assertIs(await self.broker.take("screen"), snapshot)
        self.assertEqual(len(self.requests), 1)
        self.clock.advance(0.01)
        task = await self.start()  # a new request
        self.feed(pieces(png(200), self.requests[-1][0]))
        self.assertEqual(len((await task).data), 200)

    async def test_forget_ends_sharing(self) -> None:
        task = await self.start()
        self.feed(pieces(png(100), self.requests[-1][0]))
        await task
        self.broker.forget()
        await self.start()
        self.assertEqual(len(self.requests), 2)
        # A snapshot requested before forget() is not shared after it either.
        self.broker.forget()
        with self.assertRaisesRegex(SnapshotError, "another snapshot"):
            await self.broker.take("screen")

    async def test_one_caller_cancelled_leaves_the_shared_request_to_the_other(self) -> None:
        first = await self.start()
        second = asyncio.ensure_future(self.broker.take("screen"))
        await asyncio.sleep(0.01)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertEqual(self.cancels, [])  # the other caller still waits for it
        self.feed(pieces(png(100), self.requests[-1][0]))
        self.assertEqual(len((await second).data), 100)
        self.assertEqual(len(self.requests), 1)

    async def test_the_last_caller_cancelled_gives_the_request_up(self) -> None:
        first = await self.start()
        second = asyncio.ensure_future(self.broker.take("screen"))
        await asyncio.sleep(0.01)
        first.cancel()
        second.cancel()
        await asyncio.gather(first, second, return_exceptions=True)
        self.assertEqual(self.cancels, [self.requests[-1][0]])
        third = await self.start()  # a new request, not the abandoned one
        self.assertEqual(len(self.requests), 2)
        self.feed(pieces(png(100), self.requests[-1][0]))
        await third

    async def test_a_failed_shared_snapshot_fails_every_caller(self) -> None:
        first = await self.start()
        second = asyncio.ensure_future(self.broker.take("screen"))
        await asyncio.sleep(0.01)
        self.broker.failed(self.requests[-1][0], "capture_failed")
        for task in (first, second):
            with self.assertRaisesRegex(SnapshotError, "could not take a snapshot"):
                await task
        await self.start()  # a failure is never shared later
        self.assertEqual(len(self.requests), 2)

    async def test_a_request_that_cannot_be_sent_fails(self) -> None:
        async def no_client(snapshot_id: int, source: str) -> None:
            raise SnapshotError("the browser is not connected")

        broker = SnapshotBroker(no_client, self.cancels.append, sleep=self.clock.sleep)
        with self.assertRaisesRegex(SnapshotError, "not connected"):
            await broker.take("screen")
        self.assertEqual(self.clock.waiting(), [])
        self.assertEqual(self.cancels, [])  # nothing was requested

    async def test_no_bytes_in_the_log(self) -> None:
        with self.assertLogs("jarvis.tools.snapshot", logging.DEBUG) as logs:
            self.feed(pieces(png(100), 5))
            task = await self.start()
            self.feed(pieces(png(30_000), self.requests[-1][0]))
            await task
        output = "\n".join(logs.output)
        self.assertNotIn("PIXELDATA", output)
        self.assertNotIn("\\x89PNG", output)
        self.assertIn("30000 bytes", output)

    def test_media_type_of(self) -> None:
        self.assertEqual(media_type_of(PNG_MAGIC + b"x"), "image/png")
        self.assertEqual(media_type_of(JPEG_MAGIC + b"x"), "image/jpeg")
        self.assertIsNone(media_type_of(b"\x89PN"))


if __name__ == "__main__":
    unittest.main()
