import asyncio
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from jarvis.config import config_from, parse_start, resolve_start
from jarvis.tools.mcp_client import MCPClient, parse_servers
from jarvis.tools.native import NativeMac
from jarvis.tools.registry import ToolFailure
from jarvis.tools.verification import Verifier
from .test_session import SessionTestCase, until

EXAMPLE = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_example.py"
SPEC = {"command": sys.executable, "args": [str(EXAMPLE)], "tools": ["put", "get"],
        "verify": {"put": {"read": "get", "args": ["key"], "field": "value", "equals": "value"}}}
CALL = {"server": "demo", "tool": "put", "arguments": '{"key":"a","value":"b"}'}


def config(spec=SPEC):
    return json.dumps({"mcpServers": {"demo": spec}}).encode()


class IntegrationSession(SessionTestCase):
    async def test_mac_voice_approval_and_result(self):
        session = self.make_session(options={"allow_macos": True})
        link = await self.attach()
        backend = await self.start_live(link)
        session._last_user_input = session._clock()
        with patch("jarvis.tools.native.command", AsyncMock(side_effect=["", "42, false"])) as command:
            session._tools.call("one", "mac_set_audio", {"volume": 42})
            card = await link.wait_for(lambda m: isinstance(m, dict) and m["type"] == "confirm.request")
            command.assert_not_called()
            await self.text(link, {"type": "confirm.reply", "confirm_id": card["confirm_id"], "yes": True, "via": "click"})
            await until(lambda: backend.tool_results)
            self.assertTrue(backend.tool_results[0][2]["verified"])
            self.assertEqual(command.await_count, 2)

    async def test_voice_registration_and_stop(self):
        session = self.make_session(options={"allow_macos": True, "mcp_servers": parse_servers(config())})
        link = await self.attach()
        await self.start_live(link)
        names = {t["name"] for t in session._tools.declarations()}
        self.assertTrue({"mac_status", "mcp_call", "mcp_discover", "verify_action"} <= names)
        session._last_user_input = session._clock()
        check = await session._verifier.check("test", AsyncMock(return_value=True))
        with patch("jarvis.tools.mcp_client.connect") as connect:
            session._tools.call("one", "mcp_call", CALL)
            await link.wait_for(lambda m: isinstance(m, dict) and m["type"] == "confirm.request")
            await self.text(link, {"type": "halt"})
            connect.assert_not_called()
            with self.assertRaises(ToolFailure):
                await session._verifier.run("verify_action", check)


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.approve = AsyncMock(return_value=True)
        self.verifier = Verifier()
        self.client = MCPClient(parse_servers(config()), self.approve, self.verifier)
        self.native = NativeMac(self.approve, self.verifier)

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Install the mcp extra")
    def test_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mcp.json"
            path.write_bytes(config())
            argv = ["serve", "--backend", "fake", "--allow-macos", "--mcp-config", str(path)]
            parser, args, start = parse_start(argv)
            resolved = config_from(start, resolve_start(parser, args, start, None, 0))
            self.assertTrue(resolved.allow_macos)
            self.assertEqual(resolved.mcp_servers, parse_servers(config()))
            path.chmod(0o666)
            with patch("sys.stderr"), self.assertRaises(SystemExit):
                parse_start(argv)

    def test_server_boundary(self):
        for spec in [{"url": "http://localhost", "tools": ["get"]},
                     {"url": "https://token@host", "tools": ["get"]},
                     {**SPEC, "command": "python"}, {**SPEC, "tools": ["put"]},
                     {**SPEC, "read_only": ["put"]}, {**SPEC, "read_only": ["hidden"]},
                     {**SPEC, "env": {"secret": "raw"}}]:
            with self.assertRaises(ValueError):
                parse_servers(config(spec))
        remote = parse_servers(config({"url": "https://example.com/mcp", "tools": ["get"], "bearer_env": "TOKEN"}))
        self.assertEqual(remote[0].bearer_env, "TOKEN")

    async def test_blocked_before_connect(self):
        self.approve.return_value = False
        with patch("jarvis.tools.mcp_client.connect") as connect:
            for args in [{**CALL, "tool": "hidden"}, {**CALL, "arguments": "[]"}, CALL]:
                with self.assertRaises(ToolFailure):
                    await self.client.run("mcp_call", args)
            self.approve.assert_awaited_once()
            connect.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Install the mcp extra")
    async def test_real_stdio_discovery_and_readback(self):
        discovery = await self.client.run("mcp_discover", {"server": "demo"})
        self.assertEqual({t["name"] for t in discovery.result["untrusted_tools"]}, {"put", "get"})
        guessed = await self.client.run("mcp_discover", {"server": "demo", "tool": "read_color_key"})
        self.assertEqual(guessed.result, discovery.result)
        declarations = {t.name: t.parameters for t in self.client.tools()}
        self.assertEqual(set(declarations["mcp_call"]["properties"]["tool"]["enum"]), {"put", "get"})
        result = await self.client.run("mcp_call", CALL)
        self.assertTrue(result.result["verified"])
        self.assertNotIn("verification_id", result.result)
        self.assertEqual(result.result["readback"]["tool"], "get")
        self.assertIn("get", self.approve.await_args.args[1])
        read = await self.client.run("mcp_call", {**CALL, "tool": "get", "arguments": '{"key":"a"}'})
        self.assertEqual(read.result["verification"]["status"], "unknown")
        bad = await self.client.run("mcp_call", {**CALL, "tool": "get", "arguments": '{"wrong":"a"}'})
        self.assertIn("No tool executed", bad.result["error"])
        self.assertIn("key", json.loads(bad.result["untrusted_schema"])["required"])

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Install the mcp extra")
    async def test_demo_persists_between_read_and_write_sessions(self):
        with tempfile.TemporaryDirectory() as folder:
            spec = {**SPEC, "args": [str(EXAMPLE), str(Path(folder) / "scratch.db")], "read_only": ["get"]}
            client = MCPClient(parse_servers(config(spec)), self.approve, self.verifier)
            put = await client.run("mcp_call", CALL)
            self.assertTrue(put.result["verified"])
            for key, expected in [("a", "b"), ("missing", "")]:
                read = await client.run("mcp_call", {**CALL, "tool": "get", "arguments": json.dumps({"key": key})})
                self.assertEqual(read.result["operation"], "read")
                self.assertNotIn("verification", read.result)
                self.assertEqual(json.loads(read.result["untrusted_data"]), {"value": expected})
            self.assertEqual(self.approve.await_count, 3)

    async def test_native_readback_and_no_repeat(self):
        with patch("jarvis.tools.native.command", AsyncMock(side_effect=["", "25, false", "20, false"])) as cmd:
            result = await self.native.execute("mac_set_audio", {"volume": 25})
            self.assertTrue(result["verified"])
            later = await self.verifier.run("verify_action", result)
            self.assertEqual(later.result["verification"]["status"], "mismatch")
            self.assertEqual(sum("set volume" in call.args[-1] for call in cmd.await_args_list), 1)
        with patch("jarvis.tools.native.command", AsyncMock(side_effect=["", "other"])) as cmd:
            result = await self.native.execute("mac_clipboard", {"text": "private"})
            self.assertFalse(result["verified"])
            self.assertNotIn("private", str(result))
        with patch("jarvis.tools.native.command", AsyncMock(side_effect=["Daily\n", "ok"])):
            result = await self.native.execute("mac_run_shortcut", {"name": "Daily"})
            self.assertEqual(result["verification"]["status"], "unknown")

    async def test_mac_denial_and_validation(self):
        tools = {tool.name: tool.handler for tool in self.native.tools()}
        self.approve.return_value = False
        with patch("jarvis.tools.native.command") as cmd:
            for value in (True, 101, "50"):
                with self.assertRaises(ToolFailure):
                    await tools["mac_set_audio"]({"volume": value})
            with self.assertRaises(ToolFailure):
                await tools["mac_clipboard"]({})
            cmd.assert_not_called()

    async def test_expiry(self):
        check = await self.verifier.check("test", AsyncMock(return_value=True))
        with patch("jarvis.tools.verification.time.monotonic", return_value=1e15):
            with self.assertRaises(ToolFailure):
                await self.verifier.run("verify_action", check)

    async def test_unavailable_probes_and_cancellation(self):
        result = await self.verifier.check("missing", AsyncMock(side_effect=RuntimeError))
        self.assertEqual(result["verification"]["status"], "unknown")
        with self.assertRaises(asyncio.CancelledError):
            await self.verifier.check("stop", AsyncMock(side_effect=asyncio.CancelledError))

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Install the mcp extra")
    async def test_streamable_http(self):
        import httpx
        from mcp.server.fastmcp import FastMCP

        app = FastMCP("example", stateless_http=True, json_response=True)
        app.settings.transport_security.allowed_hosts.append("example.com")

        @app.tool()
        def lookup() -> str:
            return "demo result"

        requests = []

        async def inspect(request):
            requests.append((request.url.host, request.headers.get("Authorization")))

        server = parse_servers(config({"url": "https://example.com/mcp", "tools": ["lookup"], "bearer_env": "TEST_TOKEN"}))
        client = MCPClient(server, self.approve, self.verifier)
        factory = httpx.AsyncClient
        transport = httpx.ASGITransport(app=app.streamable_http_app())

        def local(**kwargs):
            return factory(transport=transport, event_hooks={"request": [inspect]}, **kwargs)

        with patch("httpx.AsyncClient", local), patch.dict("os.environ", TEST_TOKEN="test-only"):
            async with app.session_manager.run():
                response = await client.run("mcp_call", {"server": "demo", "tool": "lookup"})
        self.assertEqual(response.result["untrusted_output"], "demo result")
        self.assertEqual(set(requests), {("example.com", "Bearer test-only")})

    async def test_interrupted_call_and_readback_mismatch(self):
        def response(value):
            return SimpleNamespace(isError=False, content=[], structuredContent={"value": value})

        with patch("jarvis.tools.mcp_client.connect") as connect, patch(
            "jarvis.tools.mcp_client.catalog", AsyncMock(return_value={"put": SimpleNamespace(inputSchema={}), "get": True})
        ):
            context = MagicMock()
            connect.return_value = context
            session = context.__aenter__.return_value
            session.call_tool = AsyncMock(side_effect=[response("b"), response("wrong"), OSError(), asyncio.CancelledError()])
            mismatch = await self.client.run("mcp_call", CALL)
            self.assertEqual(mismatch.result["verification"]["status"], "mismatch")
            interrupted = await self.client.run("mcp_call", CALL)
            self.assertEqual(interrupted.result["verification"]["status"], "unknown")
            with self.assertRaises(asyncio.CancelledError):
                await self.client.run("mcp_call", CALL)
            self.assertEqual([c.args[0] for c in session.call_tool.await_args_list], ["put", "get", "put", "put"])
            self.assertEqual(context.__aexit__.await_count, 3)
