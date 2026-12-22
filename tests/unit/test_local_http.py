"""The HTTP client for the servers on this Mac, against the fake local server on 127.0.0.1."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
import unittest
from typing import Any
from unittest import mock

from jarvis.providers import local_http
from jarvis.providers.local_http import LocalHttpError

from tests.unit.local_fakes import FakeLocalServer, chat_answer


def _closed_port() -> int:
    """A loopback port nothing listens on."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class LocalHttpTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.server = FakeLocalServer()
        self.server.start()
        self.addCleanup(self.server.stop)

    async def test_get_json(self) -> None:
        status, body = await local_http.get_json(f"{self.server.url}/models", timeout_s=2)
        self.assertEqual(status, 200)
        self.assertEqual(body["data"], [{"id": "qwen3:4b-instruct-2507", "object": "model"}])
        record = self.server.requests[-1]
        self.assertEqual((record["method"], record["path"]), ("GET", "/v1/models"))

    async def test_events_come_while_the_server_still_sends(self) -> None:
        more = asyncio.Event()

        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b'HTTP/1.1 200 OK\r\nConnection: close\r\n\r\ndata: {"n": 1}\n\n')
            await writer.drain()
            await more.wait()
            writer.write(b'data: {"n": 2}\n\ndata: [DONE]\n\n')
            writer.close()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        seen: list[Any] = []

        def on_event(event: Any) -> None:
            seen.append(event)
            more.set()  # the second event is sent only once the first is here

        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/x"
        answer = await local_http.post_json(url, {}, connect_timeout_s=2, read_timeout_s=2, on_event=on_event)
        self.assertEqual((answer, seen), ((200, None), [{"n": 1}, {"n": 2}]))

    async def test_post_json_and_headers(self) -> None:
        self.server.reply_with(chat_answer("hello"))
        status, body = await local_http.post_json(
            f"{self.server.url}/chat/completions", {"model": "m", "messages": []}, connect_timeout_s=2, read_timeout_s=2
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["choices"][0]["message"]["content"], "hello")
        record = self.server.requests[-1]
        self.assertEqual(record["json"], {"model": "m", "messages": []})
        port = self.server.url.split(":")[2].split("/")[0]
        self.assertEqual(record["headers"]["host"], f"127.0.0.1:{port}")
        self.assertNotIn("authorization", record["headers"])

    async def test_an_error_status_is_returned(self) -> None:
        status, body = await local_http.get_json(f"{self.server.url}/nothing", timeout_s=2)
        self.assertEqual((status, body), (404, {"error": "not found"}))

    async def test_no_authorization_header_can_be_set(self) -> None:
        with self.assertRaises(ValueError):
            await local_http.request(
                "GET", f"{self.server.url}/models", headers={"Authorization": "Bearer x"}, connect_timeout_s=1, read_timeout_s=1
            )
        self.assertEqual(self.server.requests, [])

    async def test_a_url_off_this_mac_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "must be on this Mac"):
            await local_http.get_json("http://192.0.2.1:80/v1/models", timeout_s=1)

    async def test_refused_port(self) -> None:
        port = _closed_port()
        with self.assertRaises(LocalHttpError) as caught:
            await local_http.get_json(f"http://127.0.0.1:{port}/v1/models", timeout_s=2)
        self.assertEqual((caught.exception.kind, caught.exception.where), ("refused", f"127.0.0.1:{port}"))
        self.assertEqual(str(caught.exception), f"no local server answers at 127.0.0.1:{port}")

    async def test_timeout(self) -> None:
        self.server.delay(3)
        started = time.monotonic()
        with self.assertRaises(LocalHttpError) as caught:
            await local_http.request("GET", f"{self.server.url}/models", connect_timeout_s=1, read_timeout_s=0.3)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(caught.exception.kind, "timeout")
        self.assertIn("did not answer within 0.3 s", str(caught.exception))

    async def test_a_redirect_is_not_followed(self) -> None:
        self.server.fail_with(302, "moved")
        with self.assertRaises(LocalHttpError) as caught:
            await local_http.post_json(f"{self.server.url}/chat/completions", {}, connect_timeout_s=2, read_timeout_s=2)
        self.assertEqual(caught.exception.kind, "redirect")
        self.assertIn("which Jarvis does not follow", str(caught.exception))
        self.assertEqual(len(self.server.requests), 1)

    async def test_too_large(self) -> None:
        with self.assertRaises(LocalHttpError) as caught:
            await local_http.request("GET", f"{self.server.url}/models", connect_timeout_s=2, read_timeout_s=2, max_bytes=10)
        self.assertEqual(caught.exception.kind, "too_large")

    async def test_cancel_closes_the_socket_and_returns_at_once(self) -> None:
        self.server.delay(5)
        task = asyncio.create_task(local_http.get_json(f"{self.server.url}/models", timeout_s=10))
        while not self.server.requests:
            await asyncio.sleep(0.01)
        started = time.monotonic()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertLess(time.monotonic() - started, 0.5)
        deadline = time.monotonic() + 2
        while self.server.disconnects == 0 and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        self.assertEqual(self.server.disconnects, 1)

    async def test_tcp_check(self) -> None:
        await local_http.tcp_check(self.server.url)
        port = _closed_port()
        with self.assertRaises(LocalHttpError) as caught:
            await local_http.tcp_check(f"http://127.0.0.1:{port}/v1")
        self.assertEqual(caught.exception.kind, "refused")

    async def test_localhost_tries_each_of_its_addresses(self) -> None:
        # localhost may name ::1 first while the server listens on 127.0.0.1 only.
        port = int(self.server.url.split(":")[2].split("/")[0])
        lookups: list[bool] = []
        original = socket.getaddrinfo

        def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> list[Any]:
            if host != "localhost":
                return original(host, *args, **kwargs)
            lookups.append(threading.current_thread() is threading.main_thread())
            return [
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", port, 0, 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
            ]

        with mock.patch.object(socket, "getaddrinfo", getaddrinfo):
            status, _ = await local_http.get_json(f"http://localhost:{port}/v1/models", timeout_s=2)
            await local_http.tcp_check(f"http://localhost:{port}/v1")
        self.assertEqual(status, 200)
        self.assertEqual(self.server.requests[-1]["headers"]["host"], f"localhost:{port}")
        # The lookup never blocks the event loop: it runs in a worker thread.
        self.assertEqual(lookups, [False, False])

    async def test_multipart_round_trip(self) -> None:
        body, content_type = local_http.multipart(
            {"model": "whisper-1", "language": "fr"}, {"file": ("audio.wav", "audio/wav", b"RIFF\x00\x01--data")}
        )
        self.assertTrue(content_type.startswith("multipart/form-data; boundary="))
        self.server.transcribe_as("bonjour")
        response = await local_http.request(
            "POST", self.server.stt_url, body=body, headers={"Content-Type": content_type}, connect_timeout_s=2, read_timeout_s=2
        )
        self.assertEqual((response.status, response.headers["content-type"]), (200, "application/json"))
        self.assertEqual(response.body, b'{"text": "bonjour"}')
        record = self.server.requests[-1]
        self.assertEqual(record["fields"], {"model": "whisper-1", "language": "fr"})
        self.assertEqual(record["files"], {"file": ("audio.wav", "audio/wav", b"RIFF\x00\x01--data")})

    def test_multipart_refuses_a_quote_in_a_name(self) -> None:
        with self.assertRaises(ValueError):
            local_http.multipart({'a"b': "x"}, {})


if __name__ == "__main__":
    unittest.main()
