"""The model of each role, built for its provider: dispatch, and a role that cannot run here."""

import sys
import types
import unittest
from typing import Any
from unittest import mock

from jarvis.control.guards import ControlLimits
from jarvis.memory import ClaudeSummaryModel
from jarvis.providers import catalog, local_chat, mlx_model, registry, selfjev_mlx
from jarvis.providers.local_server import LocalServer
from jarvis.providers.registry import RoleUnavailable
from jarvis.tools.look import ClaudeVision
from jarvis.worker.agent import CALL_TIMEOUT_S, ClaudeWorkerModel


def fake_module(name: str, calls: list[tuple[Any, ...]]) -> types.ModuleType:
    module = types.ModuleType(name)

    def record(kind: str) -> Any:
        def build(*args: Any, **kwargs: Any) -> tuple[str, tuple[Any, ...], dict[str, Any]]:
            calls.append((kind, args, kwargs))
            return (kind, args, kwargs)

        return build

    module.vision_client = record("vision")  # type: ignore[attr-defined]
    module.worker_model = record("worker")  # type: ignore[attr-defined]
    module.summary_model = record("summary")  # type: ignore[attr-defined]
    return module


def on_usage(model: str, usage: Any) -> None:
    pass


class RegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        modules = {
            "jarvis.providers.openai_chat": fake_module("jarvis.providers.openai_chat", self.calls),
            "jarvis.providers.gemini_chat": fake_module("jarvis.providers.gemini_chat", self.calls),
        }
        for patcher in (
            mock.patch.dict(sys.modules, modules),
            mock.patch.object(catalog.importlib.util, "find_spec", return_value=object()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_anthropic_keeps_its_own_classes(self) -> None:
        vision = registry.vision_client("anthropic", "claude-haiku-5-5", on_usage=on_usage)
        self.assertIsInstance(vision, ClaudeVision)
        self.assertEqual(vision.model, "claude-haiku-5-5")
        worker = registry.worker_model("anthropic", "claude-opus-5-5")
        self.assertIsInstance(worker, ClaudeWorkerModel)
        self.assertEqual((worker.model, worker._timeout_s), ("claude-opus-5-5", CALL_TIMEOUT_S))
        control = registry.control_model("anthropic", "claude-sonnet-5-5")
        self.assertEqual(control._timeout_s, ControlLimits().call_timeout_s)
        self.assertIsInstance(registry.summary_model("anthropic", "claude-haiku-5-5"), ClaudeSummaryModel)
        self.assertEqual(self.calls, [])

    def test_openai_xai_and_openrouter_go_through_openai_chat(self) -> None:
        for provider in ("openai", "xai", "openrouter"):
            with self.subTest(provider=provider):
                self.calls.clear()
                registry.vision_client(provider, "m-vision", on_usage=on_usage)
                registry.worker_model(provider, "m-worker")
                registry.summary_model(provider, "m-summary")
                self.assertEqual(self.calls, [
                    ("vision", (provider, "m-vision"), {"on_usage": on_usage}),
                    ("worker", (provider, "m-worker"), {"timeout_s": CALL_TIMEOUT_S}),
                    ("summary", (provider, "m-summary"), {}),
                ])
        self.calls.clear()
        registry.control_model("openrouter", "anthropic/claude-sonnet-5.5")
        self.assertEqual(self.calls, [("worker", ("openrouter", "anthropic/claude-sonnet-5.5"), {"timeout_s": ControlLimits().call_timeout_s})])

    def test_gemini_goes_through_gemini_chat(self) -> None:
        registry.vision_client("gemini", "gemini-4-hydrogen", on_usage=on_usage)
        registry.worker_model("gemini", "gemini-4-neon")
        registry.control_model("gemini", "gemini-4-hydrogen")
        registry.summary_model("gemini", "gemini-helium")
        self.assertEqual(self.calls, [
            ("vision", ("gemini-4-hydrogen",), {"on_usage": on_usage}),
            ("worker", ("gemini-4-neon",), {"timeout_s": CALL_TIMEOUT_S}),
            ("worker", ("gemini-4-hydrogen",), {"timeout_s": ControlLimits().call_timeout_s}),
            ("summary", ("gemini-helium",), {}),
        ])

    def test_control_on_xai_is_unavailable(self) -> None:
        with self.assertRaises(RoleUnavailable) as raised:
            registry.control_model("xai", "grok-4.7")
        self.assertEqual(raised.exception.reason, catalog.UNAVAILABLE[("control", "xai")])
        self.assertEqual(self.calls, [])

    def test_a_missing_package_names_its_pin(self) -> None:
        cases = {
            "anthropic": "the anthropic package is not installed: pip install anthropic==2.3.0",
            "openai": "the openai package is not installed: pip install openai==3.42.1",
            "openrouter": "the openai package is not installed: pip install openai==3.42.1",
            "gemini": "the google-genai package is not installed: pip install google-genai==3.9.0",
        }
        with mock.patch.object(catalog.importlib.util, "find_spec", return_value=None):
            for provider, reason in cases.items():
                for build in (
                    lambda: registry.vision_client(provider, "m", on_usage=on_usage),
                    lambda: registry.worker_model(provider, "m"),
                    lambda: registry.control_model(provider, "m"),
                    lambda: registry.summary_model(provider, "m"),
                ):
                    with self.subTest(provider=provider), self.assertRaises(RoleUnavailable) as raised:
                        build()
                    self.assertEqual(raised.exception.reason, reason)
        self.assertEqual(self.calls, [])
        with self.assertRaises(ValueError):
            registry.unavailable_reason("voice", "openrouter")

    def test_each_role_on_this_mac_uses_the_given_server(self) -> None:
        server = LocalServer("http://127.0.0.1:1234/v1", "lmstudio")
        vision = registry.vision_client("local", "qwen3-vl:4b-instruct", on_usage=on_usage, local=server)
        worker = registry.worker_model("local", "qwen3:8b", local=server)
        control = registry.control_model("local", "qwen3-vl:8b", local=server)
        summary = registry.summary_model("local", "qwen3:4b-instruct-2507", local=server)
        talk = registry.talk_model("local", "qwen3:4b-instruct-2507", local=server)
        self.assertIsInstance(vision, local_chat.LocalVision)
        self.assertEqual(vision.deadline_s, local_chat.LOCAL_VISION_DEADLINE_S)
        self.assertIsInstance(worker, local_chat.LocalWorkerModel)
        self.assertIsInstance(control, local_chat.LocalWorkerModel)
        self.assertIsInstance(summary, local_chat.LocalSummaryModel)
        self.assertIsInstance(talk, local_chat.LocalTalkModel)
        self.assertEqual(
            [(model._chat.server, model._chat.model, model._chat._timeout_s) for model in (worker, control)],  # type: ignore[attr-defined]
            [(server, "qwen3:8b", local_chat.LOCAL_WORKER_TIMEOUT_S), (server, "qwen3-vl:8b", local_chat.LOCAL_CONTROL_TIMEOUT_S)],
        )
        self.assertEqual((talk.provider, talk.model), ("local", "qwen3:4b-instruct-2507"))
        self.assertEqual(self.calls, [])
        with self.assertRaises(ValueError):
            registry.worker_model("local", "qwen3:8b")

    def test_the_in_process_model_needs_no_server(self) -> None:
        model = mlx_model.CHAT_MODEL
        self.assertIsInstance(registry.vision_client("local", model, on_usage=on_usage), mlx_model.MlxVision)
        self.assertIsInstance(registry.worker_model("local", model), mlx_model.MlxWorkerModel)
        self.assertIsInstance(registry.control_model("local", model), mlx_model.MlxWorkerModel)
        self.assertIsInstance(registry.summary_model("local", model), mlx_model.MlxSummaryModel)
        talk = registry.talk_model("local", model)
        self.assertIsInstance(talk, mlx_model.MlxTalkModel)
        self.assertEqual((talk.provider, talk.model), ("local", model))
        self.assertIs(registry.decision_model("local", mlx_model.DECISION_MODEL), selfjev_mlx.decide)
        for provider, name in (("local", model), ("openai", mlx_model.DECISION_MODEL)):
            with self.subTest(provider=provider, name=name), self.assertRaises(RoleUnavailable):
                registry.decision_model(provider, name)

    def test_the_talk_model_runs_on_this_mac_or_openai_only(self) -> None:
        talk = registry.talk_model("openai", "gpt-6-luna")
        self.assertEqual((type(talk).__name__, talk.provider, talk.model), ("OpenAITalkModel", "openai", "gpt-6-luna"))
        for provider in ("anthropic", "gemini", "xai", "openrouter"):
            with self.subTest(provider=provider), self.assertRaises(RoleUnavailable) as raised:
                registry.talk_model(provider, "m")
            self.assertEqual(raised.exception.reason, "In this version the talk model runs on this Mac or on OpenAI only.")
        with mock.patch.object(catalog.importlib.util, "find_spec", return_value=None), self.assertRaises(RoleUnavailable) as raised:
            registry.talk_model("openai", "gpt-6-luna")
        self.assertEqual(raised.exception.reason, "the openai package is not installed: pip install openai==3.42.1")


if __name__ == "__main__":
    unittest.main()
