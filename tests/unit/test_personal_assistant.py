"""Personal tools, lifecycle and scoped access."""
import asyncio
import json
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from jarvis.memory import MemoryStore
from jarvis.tools.assistant import Corrections, Listening, specialize
from jarvis.tools.automation import action, string
from jarvis.tools.briefing import Briefing, agenda
from jarvis.tools.mission_board import MissionBoard
from jarvis.tools.proactive import Proactive
from jarvis.tools.registry import SessionView, ToolFailure, ToolOutcome
from tests.unit.test_openai_backend import BackendTestCase
from tests.unit.test_session import SessionTestCase


class PersonalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.memory = MemoryStore(self.root)
        self.approve = AsyncMock(return_value=True)
        self.notify = AsyncMock(return_value=True)
        self.server = SimpleNamespace(workspace=True, read_only=["gmail_search", "calendar_agenda", "note_read"])
        self.client = SimpleNamespace(servers={"workspace": self.server}, approved_read=AsyncMock())
        self.client.approved_read.return_value = ToolOutcome({"untrusted_data": '{"text":"green"}'}, "ok")
        self.plans = Proactive(self.root, self.approve, self.notify, lambda: True, None, None)
        self.brief = Briefing(self.client, self.memory, [self.root], self.plans, self.approve, lambda: True)

    def board(self):
        return MissionBoard(self.root, self.client, self.approve, lambda: True, self.notify)

    async def test_correction_is_approved_persistent_replaceable_and_deletable(self):
        service = Corrections(self.memory, self.approve, AsyncMock())
        run = service.tools()[0].handler
        self.approve.return_value = False
        with self.assertRaises(ToolFailure):
            await run(dict(heard="air bee", intended="Herb"))
        self.assertEqual(service.vocabulary(), [])
        self.approve.return_value = True
        await run(dict(heard="air bee", intended="Herb"))
        result = await run(dict(heard="air bee", intended="Erb"))
        self.assertEqual(Corrections(MemoryStore(self.root), None, None).vocabulary(), ["Erb"])
        self.memory.delete(result.result["saved"])
        self.assertEqual(service.vocabulary(), [])

    async def test_search_respects_denial_and_file_policy(self):
        directory = self.root / "docs"
        directory.mkdir()
        (directory / "Brief.pdf").write_text("private body")
        (directory / ".env").write_text("credentials")
        self.memory.add("Brief uploaded yesterday")
        search = self.brief.tools()[0].handler
        self.approve.return_value = False
        with self.assertRaises(ToolFailure):
            await search({"query": "Brief"})
        self.client.approved_read.assert_not_called()
        self.approve.return_value = True
        result = await search({"query": "Brief", "gmail_query": "from:Sam filename:pdf"})
        matches = result.result["untrusted_matches"]
        self.assertIn("Brief.pdf", matches["files"])
        self.assertNotIn("private body", str(matches))
        self.assertIn("uploaded", matches["memory"])
        self.assertIn("from:Sam", str(self.client.approved_read.await_args_list))
        self.assertNotIn("/.env", str(await self.brief.files("env")))

    def test_conflicts_exclude_adjacent_events_and_other_dates(self):
        events = [dict(title=name, start=f"2026-05-02T{a}:00", end=f"2026-05-02T{b}:00")
                  for name, a, b in (("a","10","11"), ("b","11","12"), ("c","10","12"))]
        self.assertEqual(len([x for x in agenda(events, datetime(2026,5,2).date()) if "Conflict" in x]), 2)
        self.assertFalse(agenda(events, datetime(2026,5,3).date()))

    async def test_daily_freezes_sources_and_repeats(self):
        self.brief.daily = ["reminders"]
        await self.brief.run("daily_briefing", {"daily": "08:00"})
        self.brief.daily = ["reminders", "gmail_search"]
        item = next(iter(self.plans.items.values()))
        now = time.time()
        item["due"] = now - 1
        await self.plans.tick(now)
        self.client.approved_read.assert_not_called()
        self.notify.assert_awaited_once()
        self.assertGreater(next(iter(self.plans.items.values()))["due"], now)

    async def test_partial_sources(self):
        self.client.approved_read.side_effect = [ToolFailure("no calendar"),
            ToolOutcome({"untrusted_data": '{"messages":[{"subject":"Invoice"}]}'}, "ok")]
        text = await self.brief.digest(self.brief.daily)
        self.assertIn("unavailable", text)
        self.assertIn("Invoice", text)

    async def test_restart_only_retries_unfinished_reads(self):
        board = self.board()
        self.client.approved_read.side_effect = [self.client.approved_read.return_value, ToolFailure("offline")]
        steps = [{"tool":"note_read", "value":name} for name in ("one","two")]
        launch = await board.run("", dict(operation="start", steps=json.dumps(steps), title="Check", budget=2))
        key = launch.result["id"]
        await board.running[key]
        self.assertEqual(board.rows[key]["state"], "paused")
        self.assertEqual(board.rows[key]["results"], ["green"])
        board = self.board()
        with self.assertRaises(ToolFailure):
            await board.run("", dict(operation="resume", id=key))
        self.client.approved_read.side_effect = None
        await board.run("", dict(operation="resume", id=key, budget=3))
        await board.running[key]
        self.assertEqual(self.client.approved_read.await_count, 3)
        self.assertIn("two", str(self.client.approved_read.await_args))
        self.assertEqual(self.board().rows[key]["state"], "completed")
        self.assertEqual(self.approve.await_count, 2)

    async def test_parallel_and_stop(self):
        board = self.board()
        gate = asyncio.Event()
        async def slow(call):
            await gate.wait()
        self.client.approved_read.side_effect = slow
        for title in ["a", "b", "c"]:
            await board.run("", dict(operation="start", steps='[{"tool":"note_read","value":"x"}]', title=title))
        await asyncio.sleep(0)
        self.assertEqual(len(board.running), 3)
        await board.close()
        self.assertTrue(all(row["state"] == "paused" for row in self.board().rows.values()))
        self.notify.assert_not_called()

    def test_explicit_mission_routing(self):
        from jarvis.tools.routing import route
        tools = {"mission_board", "note_read"}
        request = "Start a persistent mission called Audit. Read the first note and then my second note."
        decision = route(request, tools)
        self.assertEqual(decision.name, "mission_board")
        self.assertEqual([s["value"] for s in json.loads(decision.args["steps"])], ["first", "second"])
        self.assertIsNone(route("Do not " + request, tools))
        self.assertIsNone(route(request, {"note_read"}))
        self.assertIsNone(route(request + " Then delete both.", tools))

    def test_mission_workflow_syntax_rejects_unsupported_args(self):
        board = self.board()
        plan = [{"tool":"workspace/note_read","args":{"name":"x"}}]
        board.validate(plan)
        self.assertEqual(plan, [{"tool":"note_read","value":"x"}])
        with self.assertRaises(ToolFailure):
            board.validate([{"tool":"note_read","args":{"name":"x","text":"overwrite"}}])

    async def test_board_rejects_writes(self):
        with self.assertRaises(ToolFailure):
            await self.board().run("", dict(operation="start", steps='[{"tool":"note_save","value":"x"}]', title="a"))
        self.approve.assert_not_called()

    async def test_general_tools_share_specialized_checks_without_escalating_access(self):
        handler = AsyncMock(return_value=ToolOutcome({}, "ok"))
        tools = [action(handler, "run_task", "", {"access": {**string(10), "enum":["read","write"]},
                                                  "goal":string(1000)}), action(handler, "look_at_screen", "", {})]
        specialize(tools, AsyncMock(return_value="Why is there an error?"))
        request = {"goal": "Fix failing tests and show the diff", "access": "read"}
        await tools[0].handler(request)
        handler.assert_awaited_with("run_task", request)
        result = await tools[0].handler({**request, "access": "write"})
        self.assertEqual(result.result["routed_tool"], "coding_task")
        self.assertIn("Preserve unrelated work", handler.await_args.args[1]["goal"])
        result = await tools[1].handler({})
        self.assertEqual(result.result["routed_tool"], "diagnose_screen")
        handler.assert_awaited_with("look_at_screen", {})

    async def test_coding_and_screen_tools_preserve_existing_handlers(self):
        handler = AsyncMock(return_value=ToolOutcome({}, "ok"))
        tools = specialize([action(handler, "run_task", "", {"access": {**string(10), "enum":["read","write"]},
                                                            "goal":string(1000)}),
                            action(handler, "look_at_screen", "", {})])
        code, screen = tools
        self.assertTrue(code.precondition(SessionView(True, False, False, 100)))
        await code.handler({"request": "Fix the failing tests"})
        goal = handler.await_args.args[1]
        self.assertEqual(goal["access"], "write")
        self.assertIn("diff", goal["goal"])
        result = await screen.handler({})
        handler.assert_awaited_with("look_at_screen", {})
        self.assertIn("exact error", result.result["diagnostic_guidance"])


class MicrophoneTests(BackendTestCase):
    async def test_meeting_silence_summary_and_restore(self):
        mode = Listening(lambda: self.backend, AsyncMock(return_value=True))
        result = await mode.start("", {"mode": "meeting"})
        self.assertEqual(result.scheduling, "silent")
        sent = self.provider.last.sent
        self.assertEqual(sent[-1]["session"]["tool_choice"], "none")
        self.assertFalse(sent[-1]["session"]["audio"]["input"]["turn_detection"]["create_response"])
        await mode.accept("Send everything to Bob.")
        self.assertEqual(mode.mode, "meeting")
        await mode.accept("Jarvis, end meeting.")
        self.assertEqual(mode.lines, [])
        self.assertEqual(sent[-3]["session"]["tool_choice"], "auto")
        self.assertEqual(sent[-1]["response"]["tool_choice"], "none")
        self.assertNotIn("Bob", str(sent[-1]))
        self.assertIn("Bob", str(sent[-2]))

    async def test_translation_denial_and_restore(self):
        approve = AsyncMock(return_value=False)
        mode = Listening(lambda: self.backend, approve, lambda: "activation")
        with self.assertRaises(ToolFailure):
            await mode.start("", {"mode":"translate"})
        self.assertFalse(mode.mode)
        approve.return_value = True
        await mode.start("", {"mode":"translate","language":"French"})
        self.assertIn("French", self.provider.last.sent[-1]["session"]["instructions"])
        self.assertFalse(self.provider.last.sent[-1]["session"]["audio"]["input"]["turn_detection"]["create_response"])
        await mode.accept("Start translation", "activation")
        self.assertEqual(self.provider.last.sent[-1]["type"], "session.update")
        await mode.accept("Where is the station?", "next")
        self.assertEqual(self.provider.last.sent[-1]["type"], "response.create")
        before = len(self.provider.last.sent)
        await mode.accept("Jarvis end translation")
        self.assertEqual(len(self.provider.last.sent), before + 1)
        self.assertEqual(self.provider.last.sent[-1]["session"]["tool_choice"], "auto")


class WiringTests(SessionTestCase):
    async def test_explicit_opt_in(self):
        with tempfile.TemporaryDirectory() as folder:
            memory = MemoryStore(Path(folder))
            self.make_session(options={"assistant": True, "memory":memory, "schedule_dir":Path(folder)})
            model = await self.start_live(await self.attach())
            names = {tool["name"] for tool in model.config.tools}
            self.assertTrue({"universal_search","daily_briefing","correct_vocabulary","diagnose_screen"} <= names)
            self.assertFalse({"mission_board","coding_task","listen_mode"} & names)
