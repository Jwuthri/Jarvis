import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from jarvis.tools.automation import action
from jarvis.tools.routing import WorkspaceRouter, mode, route
from jarvis.tools.registry import ToolFailure, ToolOutcome

ENABLED = {"note_read", "note_save", "gmail_search", "drive_find", "notion_search",
           "calendar_agenda", "resume_lookup", "github_repo"}


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def test_modes(self):
        for text, expected in [
            ("Run a background search on Drive for Delta", "background"),
            ("Check my calendar asynchronously", "background"),
            ("Do not run in the background", "foreground"),
            ("Never do that asynchronously", "foreground"),
            ("Tell me about the background of the company", "foreground"),
            ("Resume that pending search", "resume"),
            ("Defer a background search for tomorrow", "defer"),
            ("Save a lookup for later", "defer"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(mode(text), expected)

    def test_only_enabled_queries(self):
        for request in ("Check Canyon in Drive and Gmail in parallel.",
                        "In the background check both Drive and Gmail for Canyon.",
                        "Run a workflow to check Drive, Gmail for Canyon."):
            decision = route(request, ENABLED)
            self.assertEqual(decision.name, "run_workflow")
            steps = json.loads(decision.args["steps"])
            self.assertEqual([s["tool"] for s in steps], ["drive_find","gmail_search"])
            self.assertEqual([s["args"]["query"] for s in steps], ["Canyon"]*2)
            self.assertIsNone(route(request, ENABLED-{"drive_find"}))

    def test_no_reroute_of_ambiguous_copy(self):
        for request in [
            "Copy the first line of the local travel note into a note called file using a workflow.",
            "Do not copy the local travel note into a note called file using a workflow.",
            "In the background copy the local travel note to a new note named file.",
            "In a workflow copy the local travel note to a note named log if it is short.",
            "In one workflow copy the local trip note to a note named new destination.",
        ]:
            self.assertIsNone(route(request, ENABLED))
        decision = route("In a workflow copy the local trip note into a note named log.", ENABLED)
        read, save = json.loads(decision.args["steps"])
        self.assertEqual(read["args"], {"name":"trip"})
        self.assertEqual(save["args"], {"name":"log","text":"$1.text"})
        self.assertEqual(save["when"], {"ref":"$1.found","equals":True})

    def setup_router(self):
        self.text = "In the background check both Drive and Gmail for Canyon."
        self.client = SimpleNamespace(servers={"workspace":SimpleNamespace(workspace=True,tools=ENABLED)},
                                      transcript=AsyncMock(return_value=self.text), turn=Mock(return_value=1))
        self.fn = AsyncMock(return_value=ToolOutcome({"status":"started"}, "Started"))
        tools = [action(self.fn, name, "Do work", {}) for name in ("mcp_call","notify_user")]
        from jarvis.tools.automation import string
        tools.append(action(self.fn,"run_workflow","Run",{"steps":string(6000)},"steps"))
        return WorkspaceRouter(self.client, lambda:False).wrap(tools)

    async def test_competing_calls_and_new_turn(self):
        first, second, _ = self.setup_router()
        results = await asyncio.gather(first.handler({}),second.handler({}))
        self.fn.assert_awaited_once()
        self.assertEqual(results[0].result["routed_tool"],"run_workflow")
        self.assertTrue(results[1].result["duplicate"])
        self.client.turn.return_value = 2
        await second.handler({})
        self.assertEqual(self.fn.await_count,2)

    async def test_stale_and_denied_calls(self):
        first, second, _ = self.setup_router()
        self.client.turn.side_effect = [1,2]
        with self.assertRaises(ToolFailure):
            await first.handler({})
        self.fn.assert_not_called()
        self.client.turn.side_effect = None
        self.fn.side_effect = ToolFailure("Declined")
        with self.assertRaises(ToolFailure):
            await second.handler({})
        self.assertTrue((await first.handler({})).result["duplicate"])
        self.fn.assert_awaited_once()

    def test_field_to_note_and_deferral(self):
        text = "In one workflow check the Delta calendar and save just the location to a note called place."
        steps = json.loads(route(text, ENABLED).args["steps"])
        self.assertEqual(steps[0]["args"],{"query":"delta"})
        self.assertEqual(steps[1]["args"],{"name":"place","text":"$1.events.0.location"})
        self.assertIsNone(route(text+" Unless it is private.", ENABLED))
        self.assertIsNone(route(text, ENABLED-{"note_save"}))
        request = "Defer a lookup of my local weather note for later."
        self.assertIsNone(route(request, ENABLED))
        plan = route(request, ENABLED|{"defer_lookup"})
        self.assertEqual(plan.name,"defer_lookup")
        self.assertEqual(plan.args,{"tool":"note_read","value":"weather"})
