import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from jarvis.decide import Answer
from jarvis.tools.ambient import Target
from jarvis.tools.mission_math import CalculationError, calculate
from jarvis.tools.mission_plan import build_plan, local_plan, plan_answer
from jarvis.tools.missions import PLAN, Graph, Missions, apply_edit, unsupported_assignment
from jarvis.tools.missions import compose as original_compose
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

    async def test_retry_same_model_after_transient_fallback(self):
        valid = Answer(PLAN.name, PLAN.kind, choice="brief", backend=self.model.name)
        fallback = Answer(PLAN.name, PLAN.kind, choice="plan", backend="heuristic")
        for failure in ([fallback], TimeoutError()):
            self.model.decide.side_effect = [failure, [valid]]
            self.assertIs(await self.service._ask(PLAN, {"goal": "summary"}), valid)
        self.assertEqual(self.service.status["decision_retries"], [PLAN.name, PLAN.name])
        self.model.decide.side_effect = [[fallback], [fallback]]
        with self.assertRaises(ToolFailure):
            await self.service._ask(PLAN, {})
        self.assertEqual(self.model.decide.await_count, 6)

    async def test_no_retry_for_invalid_model_response(self):
        self.model.decide.side_effect = [[Answer("wrong", PLAN.kind, choice="plan", backend=self.model.name)]]
        with self.assertRaises(ToolFailure):
            await self.service._ask(PLAN, {})
        self.model.decide.assert_awaited_once()

    async def test_itemized_costs_are_calculated_locally(self):
        plan = await plan_answer("unused", "Give total and remaining budget", [
            "The garden budget is 150 dollars. Pots cost 20.50 dollars.", "Soil costs 17 dollars."], [])
        self.assertEqual(plan.route, "budget")
        self.assertEqual(plan.results, {"total cost": "37.5", "remaining budget": "112.5"})

    def test_budget_ambiguity_goes_to_model(self):
        for source in ("Tiles cost 30 dollars each.", "Tiles cost 30 dollars. Tiles cost 30 dollars.",
                       "Tiles cost 30 dollars. Discount applies.", "Optional tiles cost 10 dollars.",
                       "Total cost 10 dollars.", "Only the deposit is due."):
            self.assertIsNone(local_plan("Total and remaining budget", ["Budget is 80 dollars.", source], []))

    def test_calculator_uses_original_inputs(self):
        self.assertEqual(calculate("3*2.25+4", "Three books at 2.25 plus 4 shipping"), "10.75")
        self.assertEqual(calculate("09:45-(27+5)", "09:45 minus 27 and 5"), "09:13")
        self.assertEqual(calculate("18:55+27", "18:55 and 27"), "19:22")
        self.assertEqual(calculate("10:25-09:50", "Walk 09:50 until 10:25"), "35")
        for bad in ("12*4", "3/0", "3**4", "exec(3)", "1e3", "00:01-4", "3/4]] [["):
            with self.subTest(bad=bad), self.assertRaises(CalculationError):
                calculate(bad, "3 4 0 00:01")

    async def test_local_facts_keep_dates_but_accept_paraphrase(self):
        plan = await plan_answer("unused", "Compare both start times", [
            "Entry starts 07:30.", "The printed notice says 08:15."], [])
        self.assertEqual(plan.route, "facts")
        self.assertEqual(plan.finish("Doors open 07:30 or 08:15 according to the flyer.")[1], [])
        self.assertEqual(plan.finish("Doors open 07:30.")[1], ["08:15"])

    def test_quantity_is_not_part_of_clock_decimal_or_negative(self):
        plan = local_plan("Describe capacity", ["Holds 30 people.", "Stairs."], [])
        for text in ("At 09:30.", "Capacity 30.5", "Balance -30"):
            self.assertEqual(plan.finish(text)[1], ["30"])
        self.assertEqual(plan.finish("Capacity:30.")[1], [])

    def test_gap_and_departure_routes(self):
        plan = local_plan("Get the gap", ["Shift ends at 09:45.", "Bus starts at 10:05 the same day."], [])
        self.assertEqual(plan.route, "clock")
        self.assertEqual(plan.results["gap minutes"], "20")
        plan = local_plan("When to leave?", ["Arrive at gate 12 by 09:40.", "Allow 19 minutes."], [])
        self.assertEqual(plan.results["latest departure"], "09:21")
        for goal, sources in [
            ("Get the gap", ["Ends at 23:00.", "Starts at 01:00 tomorrow."]),
            ("Calculate the cost", ["Eight seats at 6 each.", "Plus 7."]),
            ("When to leave?", ["Arrive by 09:40.", "Walk 19 minutes or drive 7 minutes."]),
        ]:
            self.assertIsNone(local_plan(goal, sources, []))

    def test_unique_edit_and_append(self):
        draft = "Delivery today. Contact Alex."
        def edit(old, new):
            return apply_edit(draft, json.dumps(dict(original=old, replacement=new)))
        self.assertEqual(edit("today", "tomorrow"), "Delivery tomorrow. Contact Alex.")
        self.assertEqual(edit("", "Room 3."), draft + " Room 3.")
        for old in (".", "yesterday", ""):
            with self.assertRaises(ToolFailure):
                edit(old, "")
        with self.assertRaises(ToolFailure):
            apply_edit(draft, "not JSON")

    def test_unsupported_assignment(self):
        self.assertTrue(unsupported_assignment("Jin from Events is responsible for delivery.", ("Jin",)))
        self.assertFalse(unsupported_assignment("Delivery is pending. Contact Jin.", ("Jin",)))

    async def test_repair_uses_original_draft_and_verifies_edited_result(self):
        self.writer.side_effect = original_compose
        self.reader.return_value = "Room 81."
        responses = AsyncMock(side_effect=[
            SimpleNamespace(status="completed", output_text="Meet there."),
            SimpleNamespace(status="completed", output_text='{"original":"there","replacement":"in Room 81"}'),
        ])
        client = MagicMock()
        with patch.dict(sys.modules, {"openai": SimpleNamespace(AsyncOpenAI=client)}):
            client.return_value.__aenter__.return_value.responses.create = responses
            await self.tools["start_mission"](self.args)
            await self.service.task
        payload = json.loads(responses.await_args.kwargs["input"])
        self.assertEqual(payload["draft"], "Meet there.")
        self.assertEqual(payload["correction"], [{"missing_exact_terms": ["81"]}])
        self.assertEqual(self.service.status["rejections"], [["missing"]])
        self.assertEqual(self.service.status["result"], "Meet in Room 81.")
        self.assertEqual(self.reader.call_count, 6)

    async def test_edited_answer_still_requires_grounding(self):
        self.confidence = .65
        self.writer.side_effect = ["Meet there.", "Meet at the office."]
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.assertEqual(self.service.status["rejections"], [["grounding"], ["grounding"]])
        self.assertEqual(self.service.status["state"], "failed")
        self.assertNotIn("result", self.service.status)

    async def test_chained_times_and_shared_units(self):
        plan = await plan_answer("unused", "Latest departure", [
            "Reach station by 10:25.", "Allow 15 minutes to walk and 7 for tickets."], [])
        self.assertEqual(plan.results["latest departure"], "10:03")

    def test_incomplete_interval_does_not_imply_duration(self):
        plan = build_plan("Do they overlap?", ["Work ends at 10:30.", "Session starts at 10:15."], [],
                          dict(kind="facts", keep=["10:15", "10:30"], steps=[]))
        text, missing = plan.finish("Work ends at 10:30. Session starts at 10:15. They overlap by 15 minutes.")
        self.assertFalse(missing)
        self.assertTrue(text.endswith("They overlap."))

    def test_prewrite_references(self):
        spec = dict(kind="math", keep=[], steps=["end=10:00+45", "gap=10:55-@1"])
        plan = build_plan("Get end and gap", ["Start 10:00, duration 45 minutes", "Bus 10:55"], [], spec)
        self.assertEqual(plan.results, {"end": "10:45", "gap": "10"})
        spec["steps"] = ["gap=10:55-@2"]
        with self.assertRaises(CalculationError):
            build_plan("Get gap", ["Bus 10:55"], [], spec)

    def test_checklist(self):
        spec = dict(kind="math", keep=["Three", "7", "Fabricated"], steps=["total=3*7"])
        plan = build_plan("Cost", ["Three books at 7"], [dict(relation="lead", target="Kai")], spec)
        text, missing = plan.finish("3 books at 7, total 210.")
        self.assertIn("Kai", text)
        self.assertEqual(missing, ["21"])
        self.assertEqual(plan.finish("Total 21 for three books at 7.")[1], [])

    def test_compare_from_prices_not_model_winner(self):
        facts = ["Plum charges 15 dollars per guest with 8 in fees.", "Apple charges 16 dollars each."]
        spec = dict(kind="prices", keep=[], steps=["Plum=15*4+8", "Apple=16*4"])
        plan = build_plan("Four guests", facts, [], spec)
        self.assertEqual(plan.results, {"Plum": "68", "Apple": "64", "cheaper option": "Apple", "savings": "4"})
        for step in ["Pear=15*4", "Plum=20*4"]:
            spec["steps"][0] = step
            with self.assertRaises(CalculationError):
                build_plan("Four guests", facts, [], spec)

    async def test_recover_once_then_reverify(self):
        self.reader.return_value = "3 cartons of 4"
        plan = build_plan("Calculate total", [self.reader.return_value], [],
                          dict(kind="math", keep=[], steps=["total=3*4"]))
        self.writer.side_effect = ["Missing result", "Total 12"]
        with patch("jarvis.tools.missions.plan_answer", new=AsyncMock(return_value=plan)):
            await self.tools["start_mission"](self.args)
            await self.service.task
        self.service.notify.assert_awaited_once_with("Total 12")
        self.assertEqual(self.writer.await_args_list[0].args[0]["computed"], {"total": "12"})
        self.assertTrue(self.writer.await_args.args[0]["correction"])
        self.assertEqual(self.reader.call_count, 6)
        self.assertEqual(self.service.status["attempt"], 2)
        self.assertEqual(self.service.status["calculations"], 1)

    async def test_project_label_resolved_before_approval_and_reads(self):
        self.service.request = lambda: "Start a background mission for project Delta using Notes and Schedule. Brief me."
        self.service.graph.link("Delta", "Delta", "coordinator", "Kai")
        await self.tools["start_mission"](dict(self.args, project="Project Delta"))
        await self.service.task
        self.assertIn("lines marked Delta:", self.service.approve.call_args.args[1])
        self.assertEqual(self.service.status["project"], "Delta")
        self.assertTrue(all(c.args[0].project == "Delta" for c in self.reader.call_args_list))
        self.assertIn("Kai", self.service.status["result"])

    def test_literal_project_prefix_and_conflicting_names(self):
        graph = self.service.graph
        command = "Run a mission for project Delta using two apps."
        self.assertEqual(graph.mission_project("Project Delta", command), "Project Delta")
        graph.link("Delta", "Delta", "contact", "Ari")
        self.assertEqual(graph.mission_project("Project Delta", command), "Delta")
        for literal in ('"Project Delta"', 'project Project Delta', 'project Delta East'):
            self.assertEqual(graph.mission_project("Project Delta", command.replace("project Delta", literal)),
                             "Project Delta")
        graph.link("Project Delta", "Project Delta", "contact", "Kim")
        with self.assertRaises(ToolFailure):
            graph.mission_project("Project Delta", command)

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
        self.service.notify.assert_awaited_once_with("Plan: meet. Contact: Kai.")

    async def test_reject_changed_window(self):
        async def change(data):
            self.reader.return_value = "updated"
            return "Old report"
        self.writer.side_effect = change
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.assertEqual(self.service.status["state"], "failed")
        self.assertNotIn("Old report", str(self.service.notify.call_args))

    async def test_contact_is_not_a_commitment(self):
        self.service.graph.link("Delta", "Delta", "coordinator", "Kim")
        self.writer.side_effect = ["Kim will arrange the meeting.", "Meeting. Contact Kim."]
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.service.notify.assert_awaited_once_with("Meeting. Contact Kim.")

    async def test_verify_fails_closed(self):
        self.confidence = .1
        await self.tools["start_mission"](self.args)
        await self.service.task
        self.assertEqual(self.service.status["state"], "failed")
        self.assertNotIn("result", self.service.status)
        self.assertEqual(self.writer.await_count, 2)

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
