import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from jarvis.decide import Answer
from jarvis.tools.ambient import Target
from jarvis.tools.missions import Graph, Missions, assemble, objective, writing_context
from jarvis.control.driver import WindowArea
from jarvis.tools.visual_context import matching_window, WindowReader, WindowUnavailable
from jarvis.tools.registry import ToolFailure


class MissionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ready = True
        self.model = AsyncMock()
        self.model.name = "openai:test"
        self.model.decide.side_effect = self.decide
        self.service = Missions(self.root, self.model, AsyncMock(return_value=True), AsyncMock(return_value=True),
                                lambda: self.ready, frozenset({"denied"}))
        self.addAsyncCleanup(self.service.close)
        self.tools = {t.name: t.handler for t in self.service.tools()}
        self.args = dict(project="Delta", goal="Make a brief", first_app="notes", second_app="schedule")
        self.enterContext(patch("jarvis.tools.missions.resolve", side_effect=lambda name: Target(name, 5, 6)))
        self.writer = self.enterContext(patch("jarvis.tools.missions.compose", new=AsyncMock(return_value="Plan: meet.")))
        self.reader = self.enterContext(patch("jarvis.tools.missions.WindowReader.read", autospec=True, return_value="meet"))
        self.confidence = .95

    async def decide(self, questions, **kw):
        q, = questions
        return [Answer(q.name, q.kind, choice=q.options[0] if q.options else None,
                       probability=self.confidence, backend=self.model.name)]

    def test_animated_windows(self):
        bounds = ((10, 20), (840, 650))
        windows = [WindowArea(i, (42, 23), (200, 118)) for i in (5, 7)]
        title = "Delta — Browser"
        self.assertEqual(matching_window(windows, bounds, title, {5: "Delta"}, 5), WindowArea(5, *bounds))
        for names in ({}, {5: "Del"}, {5: "Delta", 7: "Delta"}):
            self.assertIsNone(matching_window(windows, bounds, title, names, 5))
        with self.assertRaises(ToolFailure):
            matching_window(windows, bounds, title, {7: "Delta"}, 5)

    def test_contact_is_separate_from_model_prose(self):
        data = dict(sources=[{}, {}, dict(evidence=[
            dict(subject="Delta", relation="team", target="Maple", timestamp=1000),
            dict(subject="Maple", relation="coordinator", target="Kai")])])
        context, contact = writing_context(data)
        self.assertEqual(contact, "Maple coordinator: Kai.")
        self.assertNotIn("Kai", str(context))
        self.assertEqual(context["relationships"], [])
        self.assertNotIn("Delta", str(context))
        echoed = "Meet on Friday. Maple coordinator: [verified name]."
        self.assertEqual(assemble(echoed, context, contact), "Meet on Friday. Maple coordinator: Kai.")
        with self.assertRaises(ToolFailure):
            assemble("Ask [verified name] to lead.", context, contact)

    async def test_wait_for_absent_window_only(self):
        self.reader.side_effect = [WindowUnavailable(), "recovered", ToolFailure("replaced")]
        self.assertEqual(await self.service._read(WindowReader(None, "Delta")), "recovered")
        with self.assertRaisesRegex(ToolFailure, "replaced"):
            await self.service._read(WindowReader(None, "Delta"))
        self.assertEqual(self.reader.call_count, 3)

    async def test_original_constraints(self):
        raw = "Start a mission for Delta using notes and schedule. Compare all dates without picking one."
        self.service.request = lambda: raw
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.assertIn(raw, self.service.approve.await_args.args[1])
        self.assertEqual(self.writer.await_args.args[0]["goal"], "Compare all dates without picking one.")
        extra = "Start a mission for Delta by Tuesday. Compare dates."
        self.assertEqual(objective(extra, "Delta", ("notes", "schedule")), extra)

    async def test_project_scope_and_depth(self):
        graph = self.service.graph
        graph.link("Delta", "Delta", "team", "Maple")
        graph.link("Delta", "Maple", "owner", "Kai")
        graph.link("Delta", "maple", "owner", "Kai")
        graph.link("Delta", "Kai", "knows", "Sam")
        graph.link("Other", "Maple", "owner", "Ann")
        values = Graph(self.root).related("delta", "DELTA")
        self.assertEqual([r["target"] for r in values], ["Maple", "Kai"])
        self.assertEqual(graph.path.stat().st_mode & 0o777, 0o600)
        await self.tools["forget_knowledge"](dict(project="Delta", entity="Maple"))
        self.assertFalse(graph.related("Delta", "Delta"))
        self.assertEqual(graph.related("other", "maple")[0]["target"], "Ann")

    async def test_denied(self):
        self.service.approve.return_value = False
        with self.assertRaises(ToolFailure):
            await self.tools["start_mission"](self.args)
        with self.assertRaises(ToolFailure):
            await self.tools["link_knowledge"](dict(project="Delta", subject="Delta", relation="lead", target="Kai"))
        self.assertFalse(self.service.graph.path.exists())
        self.assertFalse(self.reader.called)
        self.service.approve.return_value = True
        for app in ("notes", "denied"):
            with self.assertRaises(ToolFailure):
                await self.tools["start_mission"]({**self.args, "second_app": app})

    async def test_verified_delivery(self):
        self.service.graph.link("Delta", "Delta", "lead", "Kai")
        result = await self.tools["start_mission"](self.args)
        self.assertEqual(result.result["state"], "running")
        await self.service.task
        status = (await self.tools["mission_status"]({})).result
        self.assertEqual(status["state"], "complete")
        self.assertEqual(len(status["sources"]), 3)
        self.assertEqual(self.model.decide.await_count, 5)
        self.service.notify.assert_awaited_once_with("Plan: meet.")

    async def test_reject_changed_window(self):
        async def change(data):
            self.reader.return_value = "updated"
            return "Old report"
        self.writer.side_effect = change
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.assertEqual(self.service.status["state"], "failed")
        self.assertNotIn("Old report", str(self.service.notify.call_args))

    async def test_verify_fails_closed(self):
        self.confidence = .1
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.assertEqual(self.service.status["state"], "failed")
        self.assertNotIn("result", self.service.status)

    async def test_cancel_during_composition(self):
        entered = asyncio.Event()

        async def slow(data):
            entered.set()
            await asyncio.sleep(30)

        self.writer.side_effect = slow
        await self.tools["start_mission"](self.args)
        await asyncio.wait_for(entered.wait(), 2)
        with self.assertRaises(ToolFailure):
            await self.tools["start_mission"](self.args)
        await self.tools["cancel_mission"]({})
        await asyncio.gather(self.service.task, return_exceptions=True)
        self.assertEqual(self.service.status["state"], "cancelled")
        self.service.notify.assert_not_called()

    async def test_session_boundary(self):
        self.ready = False
        with self.assertRaises(ToolFailure):
            await self.tools["related_knowledge"](dict(project="Delta"))
        with self.assertRaises(ToolFailure):
            await self.tools["start_mission"](self.args)
        self.assertFalse(self.service.approve.called)

    async def test_three_workers_overlap(self):
        barrier = asyncio.Barrier(3)
        self.service.graph.link("Delta", "Delta", "contact", "Kai")

        async def decide(questions, **kw):
            if questions[0].name == "evidence_role":
                await asyncio.wait_for(barrier.wait(), 1)
            return await self.decide(questions, **kw)

        self.model.decide.side_effect = decide
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.assertTrue(self.service.status["delivered"])
        self.assertEqual(self.service.status["state"], "complete")

    async def test_cancel_pending_approval(self):
        async def cancel(*args):
            await self.tools["cancel_mission"]({})
            return True
        self.service.approve.side_effect = cancel
        with self.assertRaises(ToolFailure):
            await self.tools["start_mission"](self.args)
        self.reader.assert_not_called()

    async def test_unsafe_observation(self):
        async def unsafe(questions, **kw):
            if questions[0].name == "evidence_role":
                return [Answer("evidence_role", "choice", choice="unsafe", backend=self.model.name)]
            return await self.decide(questions, **kw)
        self.model.decide.side_effect = unsafe
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.assertEqual(self.service.status["state"], "failed")
        self.writer.assert_not_awaited()

    async def test_graph_changes_before_delivery(self):
        async def change(data):
            self.service.graph.link("Delta", "Delta", "owner", "Sam")
            return "Old answer"
        self.writer.side_effect = change
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.assertEqual(self.service.status["state"], "failed")
        self.assertNotIn("Old answer", str(self.service.notify.call_args))

    async def test_exact_constraint_and_retry(self):
        self.service.request = lambda: "Start a Delta mission. Include both totals and the difference."
        calls = []

        def read(reader):
            calls.append((reader.target.bundle, reader.long_edge))
            if reader.target.bundle == "notes" and reader.long_edge == 1280:
                return ""
            return "meet"
        self.reader.side_effect = read
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.assertIn(self.service.request(), self.service.approve.call_args.args[1])
        self.assertEqual(self.writer.call_args.args[0]["goal"], "Include both totals and the difference.")
        self.assertEqual(calls.count(("notes", 1500)), 2)
        self.assertEqual(self.service.status["state"], "complete")

    async def test_missing_source(self):
        self.reader.return_value = ""
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.writer.assert_not_called()
        self.assertEqual(self.service.status["state"], "failed")
