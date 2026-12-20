"""Minting the xAI voice's client secret from XAI_API_KEY: the request, the answer, every error, and that
neither the key nor the secret appears in an error. The request goes to a stand-in ``urlopen``; the
redirect rule is checked against a server on 127.0.0.1."""

from __future__ import annotations

import http.client
import http.server
import io
import json
import os
import socketserver
import threading
import traceback
import unittest
import urllib.error
import urllib.request
from typing import Any
from unittest import mock

from jarvis.live.openai_realtime import ProviderConnectError
from jarvis.providers import xai_secret
from jarvis.providers.xai_secret import CLIENT_SECRETS_URL, SECRET_TTL_S, mint_client_secret

SENTINEL = "sentinel-credential-value-0001"
SECRET = "ephemeral-secret-value-0002"


class Answer(io.BytesIO):
    """A urlopen answer: a context manager whose body is ``read``."""

    def __enter__(self) -> Answer:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class FakeUrlopen:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.calls: list[tuple[urllib.request.Request, float]] = []

    def __call__(self, request: urllib.request.Request, *, timeout: float) -> Any:
        self.calls.append((request, timeout))
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return Answer(self.outcome)


def http_error(code: int) -> urllib.error.HTTPError:
    body = io.BytesIO(json.dumps({"error": f"bad key {SENTINEL}"}).encode())
    return urllib.error.HTTPError(CLIENT_SECRETS_URL, code, "error", http.client.HTTPMessage(), body)


class MintTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ["XAI_API_KEY"] = SENTINEL

    async def mint(self, outcome: Any, **kwargs: Any) -> tuple[str, FakeUrlopen]:
        urlopen = FakeUrlopen(outcome)
        return await mint_client_secret(urlopen=urlopen, **kwargs), urlopen

    async def refusal(self, outcome: Any) -> ProviderConnectError:
        with self.assertRaises(ProviderConnectError) as caught:
            await self.mint(outcome)
        exc = caught.exception
        shown = str(exc) + repr(exc) + "".join(traceback.format_exception(exc))
        self.assertNotIn(SENTINEL, shown)
        self.assertNotIn(SECRET, shown)
        return exc

    async def test_the_request_and_the_secret(self) -> None:
        secret, urlopen = await self.mint(json.dumps({"value": SECRET, "expires_at": 1766000600}).encode(), timeout_s=4.0)
        self.assertEqual(secret, SECRET)
        ((request, timeout),) = urlopen.calls
        self.assertEqual((request.full_url, request.get_method(), timeout), ("https://api.grok.com/v1/realtime/client_secrets", "POST", 4.0))
        self.assertEqual(request.get_header("Authorization"), f"Bearer {SENTINEL}")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(json.loads(request.data), {"expires_after": {"seconds": 600}})
        self.assertEqual(SECRET_TTL_S, 600)

    async def test_the_key_is_read_at_each_call(self) -> None:
        answer = json.dumps({"value": SECRET, "expires_at": 1}).encode()
        await self.mint(answer)
        os.environ["XAI_API_KEY"] = "another-test-value"
        _, urlopen = await self.mint(answer)
        self.assertEqual(urlopen.calls[0][0].get_header("Authorization"), "Bearer another-test-value")

    async def test_without_a_key_nothing_is_sent(self) -> None:
        os.environ["OPENAI_API_KEY"] = SENTINEL
        for value in (None, ""):
            with self.subTest(value=value):
                if value is None:
                    os.environ.pop("XAI_API_KEY", None)
                else:
                    os.environ["XAI_API_KEY"] = value
                urlopen = FakeUrlopen(b"{}")
                with self.assertRaises(ProviderConnectError) as caught:
                    await mint_client_secret(urlopen=urlopen)
                self.assertEqual(str(caught.exception), "XAI_API_KEY is not set in the brain's environment")
                self.assertEqual(urlopen.calls, [])

    async def test_http_errors(self) -> None:
        for code, text in ((401, "xAI refused the key (HTTP 401)"), (403, "xAI refused the key (HTTP 403)"),
                           (429, "xAI could not mint a voice secret (HTTP 429)"), (500, "xAI could not mint a voice secret (HTTP 500)"),
                           (302, "xAI could not mint a voice secret (HTTP 302)")):
            with self.subTest(code):
                self.assertEqual(str(await self.refusal(http_error(code))), text)

    async def test_network_errors(self) -> None:
        for error in (urllib.error.URLError("no route"), TimeoutError("timed out"), ConnectionResetError(),
                      http.client.RemoteDisconnected("closed"), http.client.IncompleteRead(b"")):
            with self.subTest(type(error).__name__):
                self.assertEqual(str(await self.refusal(error)), "xAI could not be reached to mint a voice secret")

    async def test_an_answer_without_a_secret(self) -> None:
        answers = [
            b"not json", b"\xff\xfe", b"[]", b"{}", json.dumps({"value": ""}).encode(), json.dumps({"value": 7}).encode(),
            json.dumps({"value": SECRET, "pad": "x" * 70_000}).encode(),
        ]
        for answer in answers:
            with self.subTest(answer[:20]):
                self.assertEqual(str(await self.refusal(answer)), "xAI answered the secret request without a secret")


class RedirectTest(unittest.TestCase):
    """The default opener answers a redirect with an error, so the Authorization header goes nowhere else."""

    def test_a_redirect_is_not_followed(self) -> None:
        paths: list[str] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                paths.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                paths.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args: Any) -> None:
                pass

        server = socketserver.TCPServer(("127.0.0.1", 0), Handler)  # no host name lookup, unlike HTTPServer
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/secrets", data=b"{}", method="POST", headers={"Authorization": "Bearer test-value"}
        )
        with mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"}), self.assertRaises(urllib.error.HTTPError) as caught:
            xai_secret._OPENER.open(request, timeout=5)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 302)
        self.assertEqual(paths, ["/secrets"])


if __name__ == "__main__":
    unittest.main()
