"""Regression checks for speech hints and one-response tool gating."""
import unittest

from jarvis.live import openai_codec as codec
from jarvis.live import openai_realtime as rt
from jarvis.workspace_config import conflicting_destination, workspace_servers
from jarvis.tools.mcp_client import parse_servers
from tests.unit import test_openai_backend as backend
from tests.unit.test_session import SessionTestCase
import json


class ResultTests(backend.BackendTestCase):
    async def test_answer_only_is_scoped_to_one_turn(self):
        transport = self.provider.last
        transport.push(backend.created("r1"), backend.call_done("r1","call_1"), backend.done("r1"))
        await self.wait_for(lambda: self.backend.decoder.has_open_calls and bool(self.of(backend.Idle)))
        result = {"status":"started", "jobs":["lookup-1"], "payload":"untrusted sample"}
        await self.backend.send_tool_result("call_1","mcp_call",result,"when_idle")
        event = transport.after_handshake()[-1]
        self.assertEqual(event["response"]["tool_choice"],"none")
        self.assertNotIn("untrusted sample",str(event))
        transport.push(backend.created("r2"),backend.done("r2"))
        await self.wait_for(lambda: len(self.of(backend.Idle))>=2)
        await self.backend.send_text("Please continue","user")
        self.assertEqual(transport.after_handshake()[-1],codec.response_create())

    async def test_mixed_batch_preserves_more_work(self):
        transport = self.provider.last
        transport.push(backend.created("r1"), backend.call_done("r1","a"), backend.call_done("r1","b"), backend.done("r1"))
        await self.wait_for(lambda: len(self.of(backend.ToolCall))==2 and bool(self.of(backend.Idle)))
        await self.backend.send_tool_result("a","mcp_call",{"status":"started","jobs":["lookup-1"]},"when_idle")
        await self.backend.send_tool_result("b","browser_snapshot",{"elements":[]},"when_idle")
        self.assertEqual(transport.after_handshake()[-1],codec.response_create())

    def test_intermediate_actions_are_not_terminal(self):
        self.assertFalse(rt.terminal_result("browser_fill", {"verified":True}))
        self.assertFalse(rt.terminal_result("mcp_call", {"operation":"read"}))
        self.assertFalse(rt.terminal_result("run_workflow", {"error":"invalid JSON"}))
        self.assertTrue(rt.terminal_result("run_workflow", {"routed_tool":"run_workflow","status":"completed"}))


class VocabularyTests(SessionTestCase):
    async def test_workspace_vocabulary_is_capability_based(self):
        servers = parse_servers(json.dumps({"mcpServers":workspace_servers({})}).encode())
        self.make_session(provider="openai",options={"mcp_servers":servers})
        model = await self.start_live(await self.attach())
        self.assertIn("local note", model.config.vocabulary)
        self.assertNotIn("checkbox", model.config.vocabulary)
        self.assertIn("local note", codec.session_update(model.config)["session"]["audio"]["input"]["transcription"]["prompt"])

    async def test_no_automation_keeps_default(self):
        self.make_session(provider="openai")
        model = await self.start_live(await self.attach())
        self.assertFalse(model.config.vocabulary)


class NoteNameTests(unittest.TestCase):
    def test_literal_read_target_over_abbreviation(self):
        from jarvis.workspace_config import note_read_arguments
        args = {"name": "local_proj"}
        self.assertEqual(note_read_arguments(args, "Look up the local project note and tell me the deadline."),
                         {"name": "project"})
        self.assertEqual(note_read_arguments(args, "Read the local project note and my local budget note."), args)
        self.assertEqual(note_read_arguments(args, "Read the note named local_proj."), args)

    def test_trailing_workflow_qualifier(self):
        text = "Copy the local note named topic to a new note named archive using one workflow."
        self.assertFalse(conflicting_destination({"name":"archive"},text))
        self.assertTrue(conflicting_destination({"name":"topic"},text))
        self.assertTrue(conflicting_destination({"name":"archive"},text.replace("note named archive","node named archive")))


class CheckboxTests(unittest.TestCase):
    def test_only_exact_single_checkbox_requests(self):
        from jarvis.tools.browser import checkbox_only
        from jarvis.tools.registry import ToolFailure
        args = {"checkbox":"Alerts", "state":"on", "expect_text":"Ticked"}
        self.assertTrue(checkbox_only("In browser tab two, tick the Alerts checkbox once and verify it.",args))
        self.assertFalse(checkbox_only("Check the Alerts checkbox and confirm that Saved appears.",args))
        self.assertFalse(checkbox_only("Check the other checkbox.",args))
        self.assertFalse(checkbox_only("Check the Alerts checkbox then visit settings.",args))
        with self.assertRaises(ToolFailure):
            checkbox_only("Uncheck the Alerts checkbox.",args)


class ReplacementTests(unittest.IsolatedAsyncioTestCase):
    async def test_literal_replacement_does_not_share_prior_content(self):
        from unittest.mock import AsyncMock
        from jarvis.tools.mcp_client import MCPClient
        from jarvis.tools.registry import ToolFailure
        from jarvis.tools.verification import Verifier
        servers = parse_servers(json.dumps({"mcpServers":workspace_servers({})}).encode())
        transcript = AsyncMock(return_value="Replace my local status note with ready.")
        client = MCPClient(servers,AsyncMock(),Verifier(),transcript=transcript)
        call = {"server":"workspace","tool":"note_read","arguments":'{"name":"status"}'}
        with self.assertRaises(ToolFailure):
            await client.prepare(call)
        transcript.return_value = "Read my status note and then replace it with ready."
        self.assertEqual(json.loads((await client.prepare(call))["arguments"]),{"name":"status"})
