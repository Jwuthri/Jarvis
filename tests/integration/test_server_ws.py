"""The real server on an ephemeral port, driven by a real websockets client and raw HTTP requests."""

import asyncio
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

HAVE_WEBSOCKETS = importlib.util.find_spec("websockets") is not None
SKIP_REASON = "needs the websockets package (pinned in pyproject.toml)"

if HAVE_WEBSOCKETS:
    from websockets.asyncio.client import ClientConnection, connect
    from websockets.exceptions import ConnectionClosed

    from jarvis.history import ChatStore
    from jarvis.live.fake import FakeBackend, tone
    from jarvis.server import BrainServer
    from jarvis.session import Session
    from jarvis.wire import Kind, decode_frame, encode_frame

    from tests.unit.test_tools import FakeVision

TOKEN = "integration-test-token"
RATE = 24000
CHUNK_BYTES = 2 * RATE // 50


def hello(**fields: Any) -> str:
    message = {"type": "hello", "v": 1, "token": TOKEN, "client": {"kind": "web", "version": "test", "tools": []}, "mic_rates": [24000]}
    message.update(fields)
    return json.dumps(message)


@unittest.skipUnless(HAVE_WEBSOCKETS, SKIP_REASON)
class ServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.web_root = base / "web"
        self.web_root.mkdir()
        (self.web_root / "index.html").write_text("<!doctype html><title>Jarvis</title>")
        (self.web_root / "app.js").write_text("export const x = 1;\n")
        (self.web_root / "notes.xyz").write_text("not a served type")
        (base / "secret.txt").write_text("outside the web root")
        os.symlink(base, self.web_root / "escape")

        self.session = Session(
            backend_factory=lambda: FakeBackend(ttfa_ms=50, pace=4.0), history=ChatStore(base),
            provider="fake", model="parrot", voice="none", language="en-US", instructions="test", vision=FakeVision(),
        )
        self.server = BrainServer(session=self.session, token=TOKEN, web_root=self.web_root, host="127.0.0.1", port=0)
        await self.server.start()
        self.port = self.server.port
        self.origin = f"http://127.0.0.1:{self.port}"

    async def asyncTearDown(self) -> None:
        await self.server.stop()

    async def http(self, path: str, *, host: str | None = None, method: str = "GET") -> tuple[int, dict[str, str], bytes]:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(f"{method} {path} HTTP/1.1\r\nHost: {host or f'127.0.0.1:{self.port}'}\r\n\r\n".encode())
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        head, _, body = raw.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        headers = dict(line.split(": ", 1) for line in lines[1:])
        return int(lines[0].split()[1]), {k.lower(): v for k, v in headers.items()}, body

    def connect(self, origin: str | None = "same") -> Any:
        return connect(
            f"ws://127.0.0.1:{self.port}/v1/session",
            origin=self.origin if origin == "same" else origin,
            compression=None,
            open_timeout=5,
        )

    async def close_code(self, ws: "ClientConnection", timeout: float = 5.0) -> tuple[int, str]:
        """Read until the server closes; returns the close code and reason it sent."""
        try:
            while True:
                await asyncio.wait_for(ws.recv(), timeout)
        except ConnectionClosed as exc:
            self.assertIsNotNone(exc.rcvd, "the server must send a close frame")
            return exc.rcvd.code, exc.rcvd.reason

    async def recv_until(self, ws: "ClientConnection", predicate: Any, timeout: float = 5.0) -> list[Any]:
        """Every message (JSON decoded, frames decoded) up to and including the first that matches."""
        received = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            raw = await asyncio.wait_for(ws.recv(), deadline - loop.time())
            item = json.loads(raw) if isinstance(raw, str) else decode_frame(raw)
            received.append(item)
            if predicate(item):
                return received

    async def test_mac_chat_can_be_opened_in_a_new_browser_session_without_starting_audio(self) -> None:
        async with self.connect() as mac:
            await mac.send(hello(client={"kind": "mac", "version": "test", "tools": []}))
            welcome = json.loads(await mac.recv())
            self.assertTrue(welcome["caps"]["history"])
            await mac.send(json.dumps({"type": "live.start", "chat": "trip"}))
            await self.recv_until(mac, lambda m: isinstance(m, dict) and m.get("live") == "listening")
            await mac.send(json.dumps({"type": "text", "text": "Winter timetable"}))
            await self.recv_until(mac, lambda m: isinstance(m, dict) and m["type"] == "audio.begin")
            await mac.send(json.dumps({"type": "live.stop"}))
            await self.recv_until(mac, lambda m: isinstance(m, dict) and m.get("live") == "off")

        async with self.connect() as web:
            await web.send(hello())
            self.assertFalse(json.loads(await web.recv())["resumed"])
            await web.send(json.dumps({"type": "history.request", "request": "a", "action": "list", "query": "winter"}))
            results = await self.recv_until(web, lambda m: isinstance(m, dict) and m.get("request") == "a")
            self.assertEqual(results[-1]["items"][0]["id"], "trip")
            await web.send(json.dumps({"type": "history.request", "request": "b", "action": "open", "chat": "trip"}))
            results = await self.recv_until(web, lambda m: isinstance(m, dict) and m.get("action") == "open")
            lines = [m["line"] for m in results if isinstance(m, dict) and m.get("action") == "line"]
            self.assertEqual((lines[0]["role"], lines[0]["text"]), ("typed", "Winter timetable"))
            self.assertFalse(any(not isinstance(m, dict) or m["type"] == "audio.begin" for m in results))

    async def test_static_files(self) -> None:
        status, headers, body = await self.http("/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(body, b"<!doctype html><title>Jarvis</title>")
        status, headers, body = await self.http("/app.js?v=3")
        self.assertEqual((status, headers["content-type"]), (200, "text/javascript; charset=utf-8"))
        self.assertEqual(body, b"export const x = 1;\n")
        for path in ("/missing.js", "/notes.xyz", "/v1/session/", "/index.html/"):
            with self.subTest(path):
                self.assertEqual((await self.http(path))[0], 404)
        self.assertEqual((await self.http("/", method="POST"))[0], 405)

    async def test_path_traversal_is_blocked(self) -> None:
        for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/a/../../secret.txt", "/escape/secret.txt", "/%2fetc/passwd", "/..%5csecret.txt"):
            with self.subTest(path):
                status, _, body = await self.http(path)
                self.assertEqual(status, 404)
                self.assertNotIn(b"outside", body)

    async def test_host_must_be_loopback(self) -> None:
        self.assertEqual((await self.http("/", host="evil.example"))[0], 403)
        self.assertEqual((await self.http("/", host="localhost.evil.example"))[0], 403)
        self.assertEqual((await self.http("/v1/session", host="evil.example:80"))[0], 403)
        for host in ("localhost:9999", "127.0.0.1", "[::1]:1234"):
            with self.subTest(host):
                self.assertEqual((await self.http("/", host=host))[0], 200)

    async def test_origin_must_match_host(self) -> None:
        for origin in ("http://evil.example", f"https://127.0.0.1:{self.port}", None):
            with self.subTest(origin):
                async with self.connect(origin) as ws:
                    code, reason = await self.close_code(ws)
                self.assertEqual(code, 4403)
                self.assertIn("Origin", reason)

    async def test_bad_or_missing_token_closes_4401(self) -> None:
        for first in (hello(token="wrong"), json.dumps({"type": "hello", "v": 1}), json.dumps({"type": "ping", "t_us": 1})):
            with self.subTest(first):
                async with self.connect() as ws:
                    await ws.send(first)
                    self.assertEqual((await self.close_code(ws))[0], 4401)

    async def test_hello_timeout_closes_4401(self) -> None:
        loop = asyncio.get_running_loop()
        async with self.connect() as ws:
            start = loop.time()
            code, reason = await self.close_code(ws, timeout=5)
        self.assertEqual(code, 4401)
        self.assertIn("hello", reason)
        self.assertGreaterEqual(loop.time() - start, 1.8)

    async def test_version_mismatch_sends_error_then_closes_4400(self) -> None:
        async with self.connect() as ws:
            await ws.send(hello(v=2))
            error = json.loads(await asyncio.wait_for(ws.recv(), 5))
            self.assertEqual((error["type"], error["code"], error["fatal"]), ("error", "protocol_version", True))
            self.assertEqual((await self.close_code(ws))[0], 4400)

    async def test_takeover_closes_the_old_client_4409(self) -> None:
        async with self.connect() as first:
            await first.send(hello())
            welcome = json.loads(await first.recv())
            async with self.connect() as second:
                await second.send(hello(session_id=welcome["session_id"]))
                resumed = json.loads(await second.recv())
                self.assertTrue(resumed["resumed"])
                self.assertEqual((await self.close_code(first))[0], 4409)
                await second.send(json.dumps({"type": "ping", "t_us": 7}))
                pong = await self.recv_until(second, lambda m: isinstance(m, dict) and m["type"] == "pong")
                self.assertEqual(pong[-1]["t_us"], 7)

    async def test_a_failing_message_handler_does_not_close_the_connection(self) -> None:
        real = self.session.handle_text

        async def failing(link: Any, raw: str) -> None:
            if json.loads(raw)["type"] == "text":
                raise RuntimeError("handler bug")
            await real(link, raw)

        self.session.handle_text = failing
        async with self.connect() as ws:
            await ws.send(hello())
            await self.recv_until(ws, lambda m: isinstance(m, dict) and m["type"] == "state")
            with self.assertLogs("jarvis.server", "ERROR"):
                await ws.send(json.dumps({"type": "text", "text": "boom"}))
                error = await self.recv_until(ws, lambda m: isinstance(m, dict) and m["type"] == "error")
            self.assertEqual((error[-1]["code"], error[-1]["fatal"]), ("internal_error", False))
            await ws.send(json.dumps({"type": "ping", "t_us": 9}))
            pong = await self.recv_until(ws, lambda m: isinstance(m, dict) and m["type"] == "pong")
            self.assertEqual(pong[-1]["t_us"], 9)

    async def test_a_client_whose_attach_fails_is_detached(self) -> None:
        # Otherwise the session keeps the dead link as its client and no grace period starts.
        real_attach, real_detach = self.session.attach, self.session.detach
        detached: list[Any] = []

        async def failing_attach(link: Any, message: dict[str, Any]) -> None:
            await real_attach(link, message)
            raise RuntimeError("attach bug")

        async def recording_detach(link: Any) -> None:
            detached.append(link)
            await real_detach(link)

        self.session.attach = failing_attach
        self.session.detach = recording_detach
        async with self.connect() as ws:
            await ws.send(hello())
            await self.close_code(ws)
        await asyncio.wait_for(self._until(lambda: detached), 5)
        self.assertIsNone(self.session._link)

    async def _until(self, probe: Any) -> None:
        while not probe():
            await asyncio.sleep(0.01)

    async def test_full_parrot_turn_with_real_time_audio(self) -> None:
        async with self.connect() as ws:
            await ws.send(hello())
            welcome = json.loads(await ws.recv())
            self.assertEqual(welcome["audio"]["in_rate"], RATE)
            await ws.send(json.dumps({"type": "media.state", "mic": "on", "screen": "off", "camera": "off"}))
            await ws.send(json.dumps({"type": "live.start"}))
            await self.recv_until(ws, lambda m: isinstance(m, dict) and m.get("live") == "listening")

            utterance = tone(RATE, 600, 300.0)
            pcm = utterance + bytes(2 * RATE * 600 // 1000)
            loop = asyncio.get_running_loop()
            start = loop.time()
            for seq, offset in enumerate(range(0, len(pcm), CHUNK_BYTES)):
                await ws.send(encode_frame(Kind.MIC, pcm[offset : offset + CHUNK_BYTES], seq=seq, t_us=seq * 20_000))
                await asyncio.sleep(max(0.0, start + (seq + 1) * 0.02 - loop.time()))

            received = await self.recv_until(ws, lambda m: isinstance(m, dict) and m["type"] == "audio.end", timeout=10)
            types = [m["type"] if isinstance(m, dict) else "frame" for m in received]
            frames = [m for m in received if not isinstance(m, dict)]
            self.assertLess(types.index("audio.begin"), types.index("frame"))
            self.assertTrue(all(f.kind is Kind.VOICE and f.stream == 1 for f in frames))
            total_bytes = sum(len(f.payload) for f in frames)
            self.assertEqual(total_bytes, len(utterance))
            self.assertEqual(received[-1], {"type": "audio.end", "response": 1, "total_samples": total_bytes // 2})
            states = [m["live"] for m in received if isinstance(m, dict) and m["type"] == "state"]
            self.assertEqual(states, ["hearing", "thinking", "speaking"])

            await ws.send(json.dumps({"type": "playback", "response": 1, "played_ms": 600, "state": "done", "underruns": 0}))
            final = await self.recv_until(ws, lambda m: isinstance(m, dict) and m["type"] == "state")
            self.assertEqual(final[-1]["live"], "listening")


if __name__ == "__main__":
    unittest.main()
