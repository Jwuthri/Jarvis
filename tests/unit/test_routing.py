import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from jarvis.tools.automation import action
from jarvis.tools.routing import WorkspaceRouter, direct_read, mode, route
from jarvis.tools.registry import ToolFailure, ToolOutcome

ENABLED = {"note_read", "note_save", "gmail_search", "drive_find", "notion_search",
           "calendar_agenda", "resume_lookup", "github_repo"}


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def test_direct_lookup_needs_a_complete_request(self):
        workspace = SimpleNamespace(workspace=True, read_only=["note_read", "drive_find", "calendar_agenda"])
        servers = {"workspace": workspace}
        question = "What is my favorite soup from memory?"
        search = "Search my saved memories for my favorite soup."
        for text in (search, question):
            self.assertEqual(direct_read(text, servers), ("recall_memory", {"query": "favorite soup"}))
        bookmark = "Defer a lookup of my local seed note for later."
        self.assertEqual(direct_read(bookmark, servers), ("defer_lookup", {"tool":"note_read","value":"seed"}))
        pair = "In one workflow search Tulip on Drive and Calendar. Give the file title and room."
        self.assertEqual(direct_read(pair, servers)[0], "run_workflow")
        for text in (search + " Send it.", "Never " + bookmark, question.replace(" from memory", ""),
                     "What is my memory usage?", pair + " Then save it.", "Do not " + pair):
            self.assertIsNone(direct_read(text, servers), text)
        workspace.read_only.remove("drive_find")
        self.assertIsNone(direct_read(pair, servers))

    def test_explicit_write_plan_requires_readback_and_no_extra_instructions(self):
        from jarvis.tools.routing import workspace_action
        server = SimpleNamespace(workspace=True, tools=ENABLED, read_only=["note_read"],
                                 verify={"note_save": {"read": "note_read"}})
        servers = {"workspace": server}
        replace = "Replace my local list note with just the word Juice."
        copy = "Copy the entire text of my local list note to a new note named food. Use the workflow."
        self.assertEqual(json.loads(workspace_action(replace, servers)[1]["arguments"]),
                         {"name": "list", "text": "Juice"})
        self.assertEqual(workspace_action(copy, servers)[0], "run_workflow")
        for request in (replace, copy):
            for other in ("Never " + request, request + " Unless it exists.", request + " Email it."):
                self.assertIsNone(workspace_action(other, servers))
        server.verify.clear()
        self.assertIsNone(workspace_action(replace, servers))
        self.assertIsNone(workspace_action(copy, servers))

    def test_draft_label_is_only_removed_for_exact_dictation(self):
        from jarvis.workspace_config import literal_draft
        text = 'Save a draft in the local note called "Trip," saying "Meet at noon. Do not send it."'
        args = {"name": "Trip", "text": "Draft: Meet at noon."}
        self.assertEqual(literal_draft(args, text)["text"], "Meet at noon.")
        for other in (text.replace("Trip", "Plan"), text.replace("noon", "six"),
                      text.replace("Meet", "Draft: Meet"), text + " Add an RSVP."):
            self.assertEqual(literal_draft(args, other), args)

    def test_misheard_deferral_needs_explicit_timing(self):
        enabled = ENABLED | {"defer_lookup"}
        text = "Deferred a lookup of the local travel note for later."
        self.assertEqual(mode(text), "defer")
        self.assertEqual(route(text, enabled).name, "defer_lookup")
        for other in ("I " + text, "Don't " + text, text.replace(" for later", ""), text + " Read it now."):
            self.assertIsNone(route(other, enabled))
        self.assertEqual(mode("Resume my deferred lookup now."), "resume")

    def test_direct_pair_is_read_only_and_exact(self):
        servers = {"workspace": SimpleNamespace(workspace=True, read_only=["note_read"])}
        single = "Look up my local Packing note and tell me the destination."
        self.assertEqual(json.loads(direct_read(single, servers)[1]["arguments"]), {"name": "Packing"})
        self.assertIsNone(direct_read(single + " Delete it.", servers))
        text = "Use a workflow to read my local travel and grocery notes."
        name, args = direct_read(text, servers)
        self.assertEqual(name, "run_workflow")
        self.assertEqual([s["args"]["name"] for s in json.loads(args["steps"])], ["travel", "grocery"])
        self.assertIsNone(direct_read(text + " Then change them.", servers))
        self.assertIsNone(direct_read("Never " + text, servers))
        servers["workspace"].read_only = []
        self.assertIsNone(direct_read(single, servers))
        self.assertIsNone(direct_read(text, servers))

    async def test_missing_arguments_name_the_field_without_echoing_input(self):
        handler = AsyncMock()
        tool = action(handler, "fill", "Fill a form", {"tab": {}, "text": {}}, "tab", "text")
        with self.assertRaisesRegex(ToolFailure, r"^Missing required fields for fill: tab\. Nothing ran\.$"):
            await tool.handler({"text": "private"})
        handler.assert_not_awaited()

    def test_direct_read_requires_an_unambiguous_configured_reader(self):
        server = SimpleNamespace(name="store", read_only=["fetch"],
                                 verify={"save": {"args": ["key"], "read": "fetch"}})
        servers = {"store": server}
        text = "Use the Store M C P server to read the key Foo."
        name, args = direct_read(text, servers)
        self.assertEqual((name, args["tool"], json.loads(args["arguments"])), ("mcp_call", "fetch", {"key": "Foo"}))
        for other in ("Don't " + text, text + " Then delete it.", text.replace("Store", "Another")):
            self.assertIsNone(direct_read(other, servers))
        server.read_only = []
        self.assertIsNone(direct_read(text, servers))
        server.read_only = ["fetch", "scan"]
        server.verify["put"] = {"args": ["key"], "read": "scan"}
        self.assertIsNone(direct_read(text, servers))

    def test_direct_background_reads_require_the_entire_command(self):
        servers = {"workspace": SimpleNamespace(workspace=True, read_only=["drive_find"])}
        text = "Launch a background Drive search for Delta"
        self.assertEqual(direct_read(text, servers)[1]["tool"], "drive_find")
        for other in ("Never " + text, text + " tomorrow", text + " and send it", text.replace("Drive", "Gmail")):
            self.assertIsNone(direct_read(other, servers))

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
