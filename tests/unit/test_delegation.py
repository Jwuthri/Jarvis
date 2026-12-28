import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from jarvis.memory import MemoryStore
from jarvis.tools.delegation import Delegation, PREFIX
from jarvis.tools.mcp_client import MCPClient, parse_servers
from jarvis.tools.registry import ToolFailure, ToolOutcome
from jarvis.tools.verification import Verifier
from jarvis.tools.workflow import Workflow
from jarvis.workspace_config import workspace_servers


class DelegationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.memory = MemoryStore(self.path)
        self.approve, self.notice = AsyncMock(return_value=True), AsyncMock(return_value=True)
        servers = parse_servers(json.dumps({"mcpServers": workspace_servers({}, notes=self.path)}).encode())
        self.client = MCPClient(servers, self.approve, Verifier(), transcript=AsyncMock(return_value="In the background read a note"))
        self.plan = Workflow(self.client, [], lambda: True)
        self.worker = Delegation(self.plan, self.memory, self.notice, AsyncMock())
        self.addAsyncCleanup(self.worker.close)
        self.call = {"server":"workspace", "tool":"note_read", "arguments":'{"name":"test"}'}
        self.output = ToolOutcome({"operation":"read","untrusted_data":'{"found":true,"text":"mint"}'}, "Read")

    async def test_concurrent_delivery_and_stop(self):
        gate = asyncio.Event()
        started = []
        async def hold(call):
            started.append(call)
            await gate.wait()
            return self.output
        with patch.object(self.client, "approved_read", hold):
            for value in ("one","two","three"):
                await self.worker.run("start_lookup", {"tool":"note_read","value":value})
            await asyncio.sleep(0)
            self.assertEqual(len(started), 3)
            with self.assertRaises(ToolFailure):
                await self.worker.run("start_lookup", {"tool":"note_read","value":"four"})
            status = await self.worker.run("lookup_status", {})
            self.assertEqual(len(status.result["running"]),3)
            stopped = await self.worker.run("cancel_lookup", {"job":"lookup-1"})
            self.assertTrue(stopped.result["cancelled"])
            await self.worker.close()
            self.notice.assert_not_called()
            self.assertFalse(self.worker.jobs)

    async def test_foreground_and_negative_requests(self):
        for request in ("Read my note", "Do not run in the background"):
            self.client.transcript.return_value = request
            self.assertIsNone(await self.worker.route(self.call))
        self.approve.assert_not_called()

    async def test_resume_restart_and_denial(self):
        self.client.transcript.return_value = "Save the lookup for later."
        await self.worker.run("defer_lookup", {"tool":"workspace/note_read","value":"local test note"})
        self.worker.memory = MemoryStore(self.path)
        self.assertEqual(self.worker.memory.facts()[0].text, PREFIX+"note_read | test")
        self.approve.return_value = False
        with self.assertRaises(ToolFailure):
            await self.worker.run("resume_lookup", {})
        self.approve.return_value = True
        with patch.object(self.client, "approved_read", AsyncMock(return_value=self.output)):
            await self.worker.run("resume_lookup", {})
            await asyncio.gather(*self.worker.jobs.values())
        self.assertIn("mint", self.notice.await_args.args[0])
        self.assertFalse(MemoryStore(self.path).facts())
        self.assertEqual(self.approve.await_count, 3)

    async def test_failed_delivery_preserves_checkpoint(self):
        self.memory.add(PREFIX+"note_read | test")
        self.notice.return_value = False
        with patch.object(self.client, "approved_read", AsyncMock(return_value=self.output)):
            await self.worker.run("resume_lookup", {})
            await asyncio.gather(*self.worker.jobs.values())
        self.assertEqual(len(self.memory.facts()), 1)

    async def test_no_write_or_fresh_memory_access(self):
        with self.assertRaises(ToolFailure):
            await self.client.approved_read({"tool":"note_save", "server":"workspace"})
        self.memory.add(PREFIX+"note_save | test")
        with self.assertRaises(ToolFailure):
            await self.worker.run("resume_lookup", {})
        self.worker.fresh = lambda: True
        with self.assertRaises(ToolFailure):
            await self.worker.run("recall_memory", {"query":"test"})
        self.approve.assert_not_called()

    async def test_search_excludes_deleted_records(self):
        fact = self.memory.add("Falcon is yellow")
        self.memory.add_summary(["Falcon moved to Rome"])
        self.memory.delete(fact.memory_id)
        found = MemoryStore(self.path).search("Falcon")
        self.assertEqual([x["text"] for x in found], ["Falcon moved to Rome"])

    async def test_preflight_prevents_partial_changes(self):
        step = {"tool":"note_save","args":{"name":"hello","text":"test"}}
        for bad in (step, {"tool":"note_read","args":{}}, {"tool":"note_save","args":{"name":"$1.text","text":"test"}}):
            with self.assertRaises(ToolFailure):
                await self.plan.run("run_workflow", {"steps":json.dumps([step,bad])})
        self.approve.assert_not_called()

    async def test_retry_only_before_dispatch(self):
        with patch.object(self.client, "_run", AsyncMock(side_effect=[ToolFailure("MCP connection failed"),self.output])) as call:
            self.assertEqual(await self.client.approved_read(self.call), self.output)
            self.assertEqual(call.await_count,2)
        with patch.object(self.client, "_run", AsyncMock(side_effect=ToolFailure("declined"))) as call:
            with self.assertRaises(ToolFailure):
                await self.client.approved_read(self.call)
            call.assert_awaited_once()

    async def test_background_group_has_one_approval_and_two_jobs(self):
        self.client.turn = lambda: 10
        args = {"steps":json.dumps([{"tool":"note_read","args":{"name":v}} for v in ("a","b")])}
        with patch.object(self.client, "approved_read", AsyncMock(return_value=self.output)):
            result = await self.plan.run("run_workflow", args)
            self.assertEqual(len(result.result["jobs"]),2)
            await asyncio.gather(*self.worker.jobs.values())
            self.assertEqual(self.notice.await_count,2)
            with self.assertRaises(ToolFailure):
                await self.plan.run("run_workflow", args)
            self.approve.assert_awaited_once()

    async def test_named_note_does_not_become_a_fact(self):
        from jarvis.tools.memory import remember_tool
        tool = remember_tool(self.memory, AsyncMock(), transcript=AsyncMock(return_value="Save a local note named weather"))
        with self.assertRaises(ToolFailure):
            await tool.handler({"fact":"Sunny"})
        self.assertFalse(self.memory.facts())

    def test_conditional_destination(self):
        from jarvis.workspace_config import conflicting_destination
        text = "Copy the source to the note named backup only if found."
        self.assertFalse(conflicting_destination({"name":"backup"},text))
        self.assertTrue(conflicting_destination({"name":"other"},text))

    async def test_misheard_node_or_unrequested_checkpoint_blocks(self):
        text = "Save mint to the local node called erb, then read the venue node."
        self.client.transcript.return_value = text
        with self.assertRaises(ToolFailure):
            await self.client.run("mcp_call", {**self.call, "tool":"note_save",
                                               "arguments":'{"name":"venue","text":"mint"}'})
        self.client.transcript.return_value = "In the background check a note."
        with self.assertRaises(ToolFailure):
            await self.worker.run("defer_lookup", {"tool":"note_read","value":"test"})
        self.approve.assert_not_called()

    def test_copy_field_uses_source_text(self):
        steps = self.plan.parse(json.dumps([{"tool":"note_read","args":{"name":"source"}},
                                            {"tool":"note_save","args":{"name":"copy","text":"$1.field"}}]))
        self.assertEqual(steps[1].args["text"],"$1.text")

    async def test_turn_changed_before_approval(self):
        self.client.turn = lambda: 1
        async def late(*args):
            self.client.turn = lambda: 2
            return True
        self.approve.side_effect = late
        with self.assertRaises(ToolFailure):
            await self.worker.run("start_lookup", {"tool":"note_read","value":"new"})
        self.assertFalse(self.worker.jobs)

    async def test_notification_failure_is_not_a_second_lookup(self):
        self.notice.side_effect = OSError("connection lost")
        self.memory.add(PREFIX+"note_read | test")
        with patch.object(self.client, "approved_read", AsyncMock(return_value=self.output)) as read:
            await self.worker.run("resume_lookup", {})
            await asyncio.gather(*self.worker.jobs.values())
        self.assertEqual(self.worker.finished["lookup-1"],"undelivered")
        self.assertEqual(len(self.memory.facts()),1)
        self.notice.assert_awaited_once()
        read.assert_awaited_once()
