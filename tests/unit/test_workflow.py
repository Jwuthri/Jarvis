import asyncio
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from jarvis.tools.mcp_client import MCPClient, parse_servers
from jarvis.tools.registry import ToolFailure, ToolOutcome
from jarvis.tools.verification import Verifier
from jarvis.tools.workflow import Workflow
from jarvis.workspace_config import workspace_servers

MCP = importlib.util.find_spec("mcp")
READ = {"tool": "note_read", "args": {"name": "source"}}
SAVE = {"tool": "note_save", "args": {"name": "target", "text": "$1.text"}}


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.approve = AsyncMock(return_value=True)
        servers = parse_servers(json.dumps({"mcpServers": workspace_servers({}, notes=self.path)}).encode())
        self.client = MCPClient(servers, self.approve, Verifier())
        self.workflow = Workflow(self.client, [], lambda: True)

    async def plan(self, *steps):
        return (await self.workflow.tools()[0].handler({"steps": json.dumps(steps)})).result

    async def test_invalid_plan_rejected_before_dispatch(self):
        for last in ({"tool": "shell"}, {"tool": "note_save", "args": {"text": "$3.name"}},
                     {"tool": "run_workflow"}, {"tool": "note_read", "server": "other"}):
            with self.assertRaises(ToolFailure):
                await self.plan(READ, last)
        self.approve.assert_not_called()

    async def test_no_mutation_in_read_group(self):
        with self.assertRaises(ToolFailure):
            await self.client.parallel_reads([{"server": "workspace", "tool": "note_save"}]*2)
        self.approve.assert_not_called()

    async def test_parallel_read_approval_and_cancellation(self):
        started = asyncio.Event()
        count = 0
        stopped = []

        async def block(name, call, *, group_read):
            nonlocal count
            self.assertTrue(group_read)
            count += 1
            if count == 2:
                started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.append(call["tool"])

        with patch.object(self.client, "_run", block):
            job = asyncio.create_task(self.plan(READ, {**READ, "args": {"name": "other"}}, SAVE))
            await asyncio.wait_for(started.wait(), 2)
            self.approve.assert_awaited_once()
            job.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await job
            self.assertEqual(stopped, ["note_read"]*2)

    async def test_stopped_workflow_identifies_verified_changes(self):
        saved = ToolOutcome({"verified": True, "verification": {"status": "verified"}}, "Saved")
        with patch.object(self.client, "run", AsyncMock(side_effect=[saved, ToolFailure("Read declined")])):
            result = await self.plan({"tool": "note_save", "args": {"name": "draft", "text": "hello"}}, READ)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["verified_changes"], ["note_save"])
        self.assertEqual(result["stopped_tool"], "note_read")
        self.assertIn("not rolled back", result["guidance"])

    async def test_stop_on_mismatch_missing_data_and_condition(self):
        with patch.object(self.client, "run", AsyncMock(return_value=ToolOutcome(
                {"operation": "read", "untrusted_data": '{"found":false}'}, "Read"))) as call:
            outcome = await self.plan(READ, {**SAVE, "when": {"ref": "$1.found", "equals": True}})
            self.assertEqual(outcome["status"], "condition_not_met")
            self.assertEqual((await self.plan(READ, SAVE))["status"], "stopped")
            self.assertEqual(call.await_count, 2)
            call.return_value = ToolOutcome({"verified": False}, "Mismatch")
            self.assertEqual((await self.plan(READ, SAVE))["status"], "stopped")
            self.assertEqual(call.await_count, 3)

    @unittest.skipUnless(MCP, "Install the mcp extra")
    async def test_real_workspace_copy_readback_and_refusal(self):
        (self.path/"source.txt").write_text("blue")
        result = await self.plan(READ, SAVE)
        self.assertEqual(result["status"], "completed", result)
        self.assertTrue(result["steps"][1]["ok"])
        self.assertIn("blue", self.approve.await_args.args[1])
        self.assertEqual((self.path/"target.txt").read_text(), "blue")
        (self.path/"source.txt").write_text("green")
        self.approve.side_effect = [True, False]
        self.assertEqual((await self.plan(READ, SAVE))["status"], "stopped")
        self.assertEqual((self.path/"target.txt").read_text(), "blue")

    @unittest.skipUnless(MCP, "Install the mcp extra")
    async def test_file_boundary(self):
        from jarvis import workspace_mcp as ws
        with patch.object(ws, "NOTES", self.path):
            with self.assertRaises(ValueError):
                ws.note_save("../outside", "bad")
            (self.path / "link.txt").symlink_to(self.path / "source.txt")
            with self.assertRaises(OSError):
                ws.note_read("link")
            with self.assertRaises(ValueError):
                ws.note_save("link", "blocked")

    @unittest.skipUnless(MCP, "Install the mcp extra")
    async def test_service_auth_and_read_retry(self):
        import httpx
        from jarvis import workspace_mcp as ws
        calls = []

        def reply(request):
            calls.append(request)
            return httpx.Response(503 if len(calls) == 1 else 200, json={"items":[]})

        factory = httpx.AsyncClient
        with patch.dict(os.environ, {"JARVIS_GOOGLE_TOKEN":"demo"}), patch.object(
                ws.httpx, "AsyncClient", lambda **kw: factory(transport=httpx.MockTransport(reply), **kw)):
            self.assertEqual(await ws.calendar_agenda("test"), {"events":[]})
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0].headers["authorization"], "Bearer demo")
            self.assertEqual(calls[0].url.host, "www.googleapis.com")

    async def test_transcript_before_approval(self):
        from jarvis.workspace_config import conflicting_destination
        self.client.transcript = AsyncMock(return_value="On GitHub check Acme slash Project.")
        request = {"server": "workspace", "tool": "github_repo", "arguments": '{"repo":"acme/other"}'}
        prepared = await self.client.prepare(request)
        self.assertEqual(json.loads(prepared["arguments"]), {"repo": "acme/project"})
        self.client.transcript.return_value = "Read my local weather note."
        request.update(tool="note_read", arguments='{"name":"local_weather"}')
        self.assertEqual(json.loads((await self.client.prepare(request))["arguments"]), {"name":"weather"})
        self.client.transcript.return_value = "Save tea to a note called beverage, then read the weather note."
        request.update(tool="note_save", arguments='{"name":"weather","text":"tea"}')
        with self.assertRaises(ToolFailure):
            await self.client.run("mcp_call", request)
        self.approve.assert_not_called()
        self.assertFalse(conflicting_destination({"name": "beverage"}, self.client.transcript.return_value))
        self.assertFalse(conflicting_destination({"name": "next week"}, "Save a note called next week with lunch."))

    async def test_workspace_routing_and_duplicate_reads(self):
        from jarvis.workspace_config import SERVICES
        servers = workspace_servers({key: True for key in SERVICES}, notes=self.path)
        client = MCPClient(parse_servers(json.dumps({"mcpServers": servers}).encode()), self.approve, Verifier(),
                           transcript=AsyncMock(return_value="Check OpenAI docs for images."), turn=lambda: 4)
        request = {"server": "workspace", "tool": "notion_search", "arguments": '{"query":"images"}'}
        with self.assertRaisesRegex(ToolFailure, "private service"):
            await client.run("mcp_call", request)
        client.transcript.return_value = "Search Notion for images."
        client._last_search = (4, "workspace", "notion_search", "images")
        with self.assertRaisesRegex(ToolFailure, "Duplicate"):
            await client.run("mcp_call", request)
        with self.assertRaisesRegex(ToolFailure, "Wrong server"):
            await client.run("mcp_call", {**request, "tool":"search_openai_docs"})
        self.approve.assert_not_called()

    @unittest.skipUnless(MCP, "Install the mcp extra")
    async def test_redirect_stays_on_github(self):
        import httpx
        from jarvis import workspace_mcp as ws
        calls = []
        location = "https://api.github.com/repositories/12"

        def reply(request):
            calls.append(request)
            if request.url.path.startswith("/repos/"):
                return httpx.Response(301, headers={"location":location})
            return httpx.Response(200, json={"language":"Python"})

        factory = httpx.AsyncClient
        with patch.dict(os.environ, {"JARVIS_GITHUB_TOKEN":"demo"}), patch.object(
                ws.httpx, "AsyncClient", lambda **kw: factory(transport=httpx.MockTransport(reply), **kw)):
            self.assertEqual((await ws.github_repo("example/project"))["language"], "Python")
            self.assertEqual(len(calls), 2)
            location = "https://api.github.com.example.org/repositories/12"
            with self.assertRaises(ValueError):
                await ws.github_repo("example/project")
            self.assertEqual(len(calls), 3)
            self.assertTrue(all(r.url.host == "api.github.com" for r in calls))

    async def test_disabled_mid_plan(self):
        self.workflow.ready = lambda: False
        with self.assertRaises(ToolFailure):
            await self.plan(READ, SAVE)
        self.approve.assert_not_called()

    async def test_repeated_read_keeps_both_positions(self):
        result = ToolOutcome({"operation":"read", "untrusted_data": '{"text":"one"}'}, "Read")
        with patch.object(self.client, "_run", AsyncMock(return_value=result)) as call:
            plan = await self.plan(READ, READ)
        call.assert_awaited_once()
        self.assertEqual(len(plan["steps"]), 2)
        self.assertEqual(plan["steps"][1]["data"], {"text":"one"})
        self.assertTrue(plan["steps"][1]["reused_read"])
