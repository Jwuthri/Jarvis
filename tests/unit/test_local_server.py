"""What answers at the local server address, and which of its models run on this Mac."""

from __future__ import annotations

import logging
import socket
import unittest
from types import SimpleNamespace
from unittest import mock

from jarvis.providers import local_server
from jarvis.providers.local_http import LocalHttpError
from jarvis.providers.local_server import LocalServer, ServerStatus, is_cloud_id, model_problem, probe, remote_problem

from tests.unit import local_fakes
from tests.unit.local_fakes import FakeLocalServer


def _closed_url() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as spare:
        spare.bind(("127.0.0.1", 0))
        port = spare.getsockname()[1]
    return f"http://127.0.0.1:{port}/v1"


def _status(*, reachable: bool = True, models: tuple[str, ...] = ("qwen3:8b",), refused: tuple[str, ...] = ()) -> ServerStatus:
    return ServerStatus("http://127.0.0.1:11434/v1", reachable, "ollama" if reachable else None, None, models, refused, None, 0.0)


class FakeServerTest(unittest.IsolatedAsyncioTestCase):
    kind = "ollama"

    def start(self, **kwargs: object) -> FakeLocalServer:
        server = FakeLocalServer(**kwargs)  # type: ignore[arg-type]
        server.start()
        self.addCleanup(server.stop)
        return server

    def setUp(self) -> None:
        local_server.forget_remote_checks()
        self.addCleanup(local_server.forget_remote_checks)

    def tags_requests(self, server: FakeLocalServer) -> int:
        return sum(1 for record in server.requests if record["path"] == "/api/tags")


class ProbeTest(FakeServerTest):
    async def test_ollama(self) -> None:
        server = self.start(
            models=("qwen3:8b", "qwen3:4b-instruct-2507", "gpt-oss:120b-cloud"), remote=("deepseek:671b",), version="0.13.5" + "x" * 50
        )
        status = await probe(server.url)
        self.assertTrue(status.reachable)
        self.assertEqual(status.kind, "ollama")
        self.assertEqual(status.version, ("0.13.5" + "x" * 50)[:40])
        self.assertEqual(status.models, ("qwen3:4b-instruct-2507", "qwen3:8b"))
        self.assertEqual(status.refused, ("deepseek:671b", "gpt-oss:120b-cloud"))
        self.assertIsNone(status.reason)
        self.assertEqual(status.server, LocalServer(server.url, "ollama"))

    async def test_lmstudio(self) -> None:
        server = self.start(kind="lmstudio", models=("qwen/qwen3-4b",))
        status = await probe(server.url)
        self.assertEqual((status.kind, status.version, status.models), ("lmstudio", None, ("qwen/qwen3-4b",)))

    async def test_other(self) -> None:
        server = self.start(kind="other", models=("my-model", "big-cloud"))
        status = await probe(server.url)
        self.assertEqual((status.kind, status.models, status.refused), ("other", ("my-model",), ("big-cloud",)))

    async def test_unreachable(self) -> None:
        url = _closed_url()
        status = await probe(url)
        self.assertFalse(status.reachable)
        self.assertIsNone(status.kind)
        host_port = url.removeprefix("http://").removesuffix("/v1")
        self.assertEqual(status.reason, f"no local server answers at {host_port}: start Ollama or LM Studio")
        self.assertEqual(status.server, LocalServer(url, None))

    async def test_an_address_off_this_mac_is_not_probed(self) -> None:
        status = await probe("http://192.0.2.1:11434/v1")
        self.assertFalse(status.reachable)
        self.assertIn("must be on this Mac", status.reason or "")


class ModelProblemTest(unittest.TestCase):
    def test_cloud_ids(self) -> None:
        for model in ("gpt-oss:120b-cloud", "qwen3-coder:480B-CLOUD", "kimi:cloud"):
            self.assertTrue(is_cloud_id(model), model)
        self.assertFalse(is_cloud_id("qwen3:8b"))
        self.assertEqual(
            model_problem(_status(reachable=False), "kimi:cloud"),
            "kimi:cloud is an Ollama cloud model: its prompts go to ollama.com. Choose a model that runs on this Mac.",
        )

    def test_every_branch(self) -> None:
        self.assertEqual(
            model_problem(_status(refused=("deepseek:671b",)), "deepseek:671b"),
            "the model deepseek:671b runs outside this Mac (an Ollama cloud model); choose a local one",
        )
        self.assertEqual(
            model_problem(_status(), "qwen3:4b"),
            "the model qwen3:4b is not on the local server at 127.0.0.1:11434: run ollama pull qwen3:4b, or load it in LM Studio",
        )
        self.assertIsNone(model_problem(_status(), "qwen3:8b"))
        self.assertIsNone(model_problem(_status(reachable=False), "qwen3:4b"))


class RemoteProblemTest(FakeServerTest):
    async def test_server_down_at_build_then_up_with_a_remote_alias(self) -> None:
        server = self.start(models=(), remote=("qwen3:latest",))
        with self.assertLogs("jarvis.providers.local_server", logging.WARNING) as logs:
            problem = await remote_problem(LocalServer(server.url, None), "qwen3")
            await remote_problem(LocalServer(server.url, None), "qwen3")
            local_server.forget_remote_checks()
            await remote_problem(LocalServer(server.url, None), "qwen3")
        self.assertEqual(
            problem,
            "the model qwen3 runs outside this Mac (Ollama sends it to https://ollama.com:443); choose a local one",
        )
        self.assertEqual(logs.output, [
            "WARNING:jarvis.providers.local_server:local model qwen3: refused, Ollama runs it outside this Mac",
            "WARNING:jarvis.providers.local_server:local model qwen3: refused, Ollama runs it outside this Mac",
        ])

    async def test_the_server_given_host_and_version_hold_only_printable_characters(self) -> None:
        with mock.patch.object(local_fakes, "REMOTE_HOST", "https://\x1b]0;title\x07example.com\nnext"):
            server = self.start(models=(), remote=("qwen3:8b",), version="0.13.5\x1b[31m")
            self.assertEqual((await probe(server.url)).version, "0.13.5 [31m")
            with self.assertLogs("jarvis.providers.local_server", logging.WARNING):
                problem = await remote_problem(LocalServer(server.url, "ollama"), "qwen3:8b")
        self.assertEqual(
            problem,
            "the model qwen3:8b runs outside this Mac (Ollama sends it to https:// ]0;title example.com next); choose a local one",
        )

    async def test_a_remote_model_added_later_is_refused_once_the_cache_expires(self) -> None:
        server = self.start(models=("qwen3:8b",))
        local = LocalServer(server.url, "ollama")
        self.assertIsNone(await remote_problem(local, "qwen3:8b"))
        server.set_models((), remote=("qwen3:8b",))
        self.assertIsNone(await remote_problem(local, "qwen3:8b"))
        self.assertEqual(self.tags_requests(server), 1)  # the cache answered the second call
        local_server.forget_remote_checks()
        with self.assertLogs("jarvis.providers.local_server", logging.WARNING):
            self.assertIn("runs outside this Mac", await remote_problem(local, "qwen3:8b") or "")

    async def test_the_cache_expires_after_its_ttl(self) -> None:
        server = self.start(models=("qwen3:8b",))
        local = LocalServer(server.url, "ollama")
        clock = [1000.0]
        with mock.patch.object(local_server, "time", SimpleNamespace(monotonic=lambda: clock[0])):
            await remote_problem(local, "qwen3:8b")
            clock[0] += local_server.REMOTE_CHECK_TTL_S - 1
            await remote_problem(local, "qwen3:8b")
            self.assertEqual(self.tags_requests(server), 1)
            clock[0] += 2
            await remote_problem(local, "qwen3:8b")
        self.assertEqual(self.tags_requests(server), 2)

    async def test_a_plain_name_matches_latest(self) -> None:
        server = self.start(models=("qwen3:latest",))
        self.assertIsNone(await remote_problem(LocalServer(server.url, "ollama"), "qwen3"))

    async def test_a_missing_model(self) -> None:
        server = self.start(models=("qwen3:8b",))
        problem = await remote_problem(LocalServer(server.url, "ollama"), "qwen3:4b")
        self.assertIn("is not on the local server at", problem or "")

    async def test_cloud_ids_are_refused_without_a_request(self) -> None:
        server = self.start(models=("kimi:cloud",))
        self.assertIn("Ollama cloud model", await remote_problem(LocalServer(server.url, "ollama"), "kimi:cloud") or "")
        self.assertEqual(server.requests, [])

    async def test_a_server_that_is_not_ollama(self) -> None:
        server = self.start(kind="lmstudio", models=("qwen/qwen3-4b",))
        local = LocalServer(server.url, "lmstudio")
        self.assertIsNone(await remote_problem(local, "anything"))
        self.assertIsNone(await remote_problem(local, "anything"))
        self.assertEqual(self.tags_requests(server), 1)

    async def test_a_slow_list_from_ollama_stops_the_call(self) -> None:
        server = self.start(models=("qwen3:8b",))
        server.delay(1.0, path="/api/tags")
        with mock.patch.object(local_server, "PROBE_TIMEOUT_S", 0.1):
            problem = await remote_problem(LocalServer(server.url, "ollama"), "qwen3:8b")
        self.assertEqual(
            problem,
            f"Jarvis could not check where the model qwen3:8b runs: the local server at {local_server.where(server.url)} "
            "did not answer within 0.1 s",
        )
        self.assertEqual(local_server._remote_checks, {})

    async def test_a_broken_or_unreadable_list_stops_the_call_unless_the_server_is_not_ollama(self) -> None:
        broken = LocalHttpError("failed", "127.0.0.1:1", "the local server at 127.0.0.1:1 broke off the exchange (ConnectionResetError)")
        cases = [
            ("ollama", broken, "Jarvis could not check where the model m runs: the local server at 127.0.0.1:1 broke off the exchange (ConnectionResetError)"),
            (None, broken, "Jarvis could not check where the model m runs: the local server at 127.0.0.1:1 broke off the exchange (ConnectionResetError)"),
            ("lmstudio", broken, None),
            ("ollama", (200, None), "Jarvis could not check where the model m runs: Ollama's list of models could not be read (HTTP 200)"),
            ("ollama", (404, None), "Jarvis could not check where the model m runs: Ollama's list of models could not be read (HTTP 404)"),
            (None, (404, None), None),
            (None, (200, None), None),
        ]
        for kind, answer, expected in cases:
            with self.subTest(kind=kind, answer=answer):
                local_server.forget_remote_checks()
                effect = {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
                with mock.patch.object(local_server, "get_json", mock.AsyncMock(**effect)):
                    self.assertEqual(await remote_problem(LocalServer("http://127.0.0.1:1/v1", kind), "m"), expected)  # type: ignore[arg-type]
                if expected is not None:
                    self.assertEqual(local_server._remote_checks, {})

    async def test_a_server_found_to_be_ollama_after_the_build(self) -> None:
        server = self.start(models=("qwen3:8b",))
        local = LocalServer(server.url, None)
        self.assertFalse(local_server.is_ollama(local))
        self.assertIsNone(await remote_problem(local, "qwen3:8b"))
        self.assertTrue(local_server.is_ollama(local))
        # Ollama found, a broken list now stops the call.
        local_server._remote_checks.clear()
        server.delay(1.0, path="/api/tags")
        with mock.patch.object(local_server, "PROBE_TIMEOUT_S", 0.1):
            self.assertIn("could not check", await remote_problem(local, "qwen3:8b") or "")

    async def test_no_answer_is_not_cached(self) -> None:
        local = LocalServer(_closed_url(), "ollama")
        self.assertIsNone(await remote_problem(local, "qwen3:8b"))
        self.assertEqual(local_server._remote_checks, {})


if __name__ == "__main__":
    unittest.main()
