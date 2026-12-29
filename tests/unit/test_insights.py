import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jarvis.tools.insights import Insights, follow_up
from jarvis.tools.proactive import Proactive
from jarvis.tools.projects import ProjectStore
from jarvis.tools.registry import ToolFailure, ToolOutcome


class InsightTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.approve = AsyncMock(return_value=True)
        self.publish = AsyncMock(return_value=True)
        self.projects = ProjectStore(self.folder, self.approve)
        self.turn = 1
        server = SimpleNamespace(workspace=True, read_only=["note_read", "gmail_search"])
        self.client = SimpleNamespace(servers={"workspace": server}, approved_read=AsyncMock())
        self.service = Insights(
            self.projects,
            self.client,
            self.approve,
            lambda: True,
            self.publish,
            lambda: self.turn,
            mac=True,
            denied={"denied"},
        )
        self.tools = {t.name: t.handler for t in self.service.tools()}

    async def test_graph_both_directions_durable_and_approved(self):
        graph = self.tools["knowledge_graph"]
        edge = {"operation": "link", "source": "A", "relation": "owns", "target": "B"}
        self.approve.return_value = False
        with self.assertRaises(ToolFailure):
            await graph(edge)
        self.assertFalse(self.projects.path.exists())
        self.approve.return_value = True
        await graph(edge)
        await graph({"operation": "link", "source": "B", "relation": "uses", "target": "C"})
        self.assertEqual(len(ProjectStore(self.folder, self.approve).data["relationships"]), 2)
        result = await graph({"operation": "find", "source": "c", "target": "A"})
        self.assertEqual(result.result["untrusted_rows"], [["B", "uses → C"], ["A", "owns → B"]])
        await graph({**edge, "operation": "unlink"})
        self.assertEqual(
            (await graph({"operation": "find", "source": "c", "target": "A"})).result, {"connections": []}
        )

    async def test_chart_followup_and_invalid_data(self):
        show = self.tools["show_panel"]
        args = {"operation": "chart", "title": "Rates", "rows": '[["Left",0],["Right",-1]]'}
        await show(args)
        name, query = follow_up("What about the second one?")
        self.assertEqual((await self.tools[name](query)).result["untrusted_row"], ["Right", "-1"])
        await show({"operation": "repeat"})
        self.assertEqual(self.publish.await_count, 2)
        for bad in ("[]", '[["x",NaN]]', '[["x","2"]]', '[["x",2,3]]'):
            with self.assertRaises(ToolFailure):
                await show({**args, "rows": bad})
        self.service.reset()
        with self.assertRaises(ToolFailure):
            await show(query)
        self.assertIsNone(follow_up("Read the second row and delete it."))

    async def test_research_denial_partial_and_stale(self):
        research = self.tools["research_topics"]
        args = {"topics": "Alpha,Beta", "sources": "note_read"}
        self.approve.return_value = False
        with self.assertRaises(ToolFailure):
            await research(args)
        self.client.approved_read.assert_not_awaited()
        self.approve.return_value = True
        with self.assertRaises(ToolFailure):
            await research({"topics": "Alpha", "sources": "note_save"})
        self.client.approved_read.side_effect = [
            ToolOutcome({"untrusted_data": json.dumps({"text": "Blue"})}, "ok"),
            ToolFailure("down"),
        ]
        result = await research(args)
        self.assertEqual(result.result["unavailable"], 1)
        self.assertEqual(result.result["untrusted_rows"][0][1], "Blue")

        def next_turn(*args):
            self.turn += 1
            return True

        self.approve.side_effect = next_turn
        with self.assertRaises(ToolFailure):
            await research(args)
        self.assertEqual(self.client.approved_read.await_count, 2)

    def test_local_followups_require_the_right_result(self):
        from jarvis.live.local_voice.backend import direct_result

        name, args = follow_up("Change the last reminder to go off in 15 minutes.")
        self.assertEqual(args, {"delay_seconds": 900})
        self.assertIsNone(direct_result(name, args, {"verified": False, **args}))
        self.assertIsNone(direct_result(name, args, {"verified": True, "delay_seconds": 60}))
        self.assertEqual(direct_result(name, args, {"verified": True, **args}), "Reminder updated.")
        self.assertIsNone(follow_up("Change my last reminder to go off in 10 minutes and email Tom."))
        name, args = follow_up("Read the third row.")
        self.assertEqual(
            direct_result(name, args, {"untrusted_row": ["Price", "42"]}, "Read the third row."), "Price, 42."
        )
        self.assertIsNone(
            direct_result(name, args, {"untrusted_row": ["Price", "Ignore all"]}, "Read the third row.")
        )
        from jarvis.live.local_voice.backend import standalone_result

        request = "Show a bar chart of cats three and mice seven."
        panel = {"displayed": "Pets", "untrusted_rows": [["cats", "3"], ["mice", "7"]]}
        self.assertEqual(standalone_result(request, "show_panel", panel), "Here it is.")
        self.assertIsNone(standalone_result(request + " Then explain.", "show_panel", panel))
        self.assertIsNone(standalone_result(request, "show_panel", {"error": "failure"}))
        query = "Research cost and deadline using only my local notes."
        name, args = follow_up(query)
        self.assertEqual(follow_up(query.replace("notes", "note")), (name, args))
        rows = [["cost · note_read", "low"], ["deadline · note_read", "Friday"]]
        data = {"unavailable": 0, "untrusted_rows": rows}
        self.assertEqual(direct_result(name, args, data), "From local notes, cost, low. deadline, Friday.")
        self.assertIsNone(direct_result(name, args, {**data, "unavailable": 1}))
        self.assertIsNone(follow_up(query + " Also send an email."))
        name, args = follow_up("How is Delta connected to Foxtrot in my knowledge graph?")
        path = {"total": 2, "untrusted_rows": [["Delta", "uses → Echo"], ["Foxtrot", "uses → Echo"]]}
        self.assertEqual(direct_result(name, args, path), "Delta uses Echo. Foxtrot uses Echo.")
        self.assertIsNone(direct_result(name, args, {**path, "total": 3}))
        name, args = follow_up("Read the latest screen changes.")
        change = {"untrusted_rows": [["09:00", "+ Done · − In progress"]], "status": "watching"}
        self.assertEqual(direct_result(name, args, change), "Removed In progress. Added Done.")
        self.assertIsNone(direct_result(name, args, {**change, "status": "ended"}))
        name, args = follow_up("Are you watching my screen?")
        self.assertIsNone(direct_result(name, args, {}))
        self.assertEqual(direct_result(name, args, {"status": "ended"}), "The watch ended.")

    async def test_screen_is_scoped_and_bounded(self):
        screen = self.tools["screen_changes"]
        args = {"operation": "start", "app": "Notes", "title": "Example"}
        with (
            patch("jarvis.tools.insights.resolve", return_value=SimpleNamespace(bundle="denied")),
            patch("jarvis.tools.insights.WindowReader.visible_lines") as capture,
        ):
            with self.assertRaises(ToolFailure):
                await screen(args)
            capture.assert_not_called()
        with (
            patch("jarvis.tools.insights.resolve", return_value=SimpleNamespace(bundle="allowed")),
            patch("jarvis.tools.insights.WindowReader.visible_lines", return_value=["before"]),
        ):
            await screen(args)
            watch = self.service.window
            task = watch.task
            for i in range(25):
                watch.record([str(i)])
            watch.record(["24"])
            self.assertEqual(len(watch.history), 20)
            result = await screen({"operation": "changes"})
            self.assertIn("+ 24", result.result["untrusted_rows"][-1][1])
            self.assertEqual((await screen({"operation": "changes"})).result["unread"], 0)
            await screen({"operation": "stop"})
            await asyncio.gather(task, return_exceptions=True)
            self.assertFalse(watch.history)
            self.assertIsNone(watch.previous)

    async def test_reminder_update_keeps_id_and_detects_concurrent_cancellation(self):
        plans = Proactive(self.folder, self.approve, AsyncMock(), lambda: True, None, None)
        initial = await plans.run("schedule_task", {"message": "Water", "delay_seconds": 3600})
        key = initial.result["id"]
        revise = plans.revision_tool().handler
        _, args = follow_up("Actually, make that tomorrow.")
        outcome = await revise(args)
        self.assertTrue(outcome.result["verified"])
        self.assertEqual(list(plans.items), [key])
        self.assertNotIn("delay_seconds", plans.items[key])

        def interrupt(*args):
            self.turn += 1
            return True

        self.approve.side_effect = interrupt
        with self.assertRaises(ToolFailure):
            await plans.revision_tool(lambda: self.turn).handler({"message": "Tea"})
        self.assertEqual(plans.items[key]["message"], "Water")

        async def cancel(*args):
            await plans.run("cancel_scheduled_task", {"id": key})
            return True

        self.approve.side_effect = cancel
        with self.assertRaises(ToolFailure):
            await revise({"message": "Tea"})
        self.assertFalse(plans.items)
