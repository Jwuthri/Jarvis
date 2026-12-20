"""The model of each role, built for its provider: dispatch, and a role that cannot run here."""

import sys
import types
import unittest
from typing import Any
from unittest import mock

from jarvis.control.guards import ControlLimits
from jarvis.memory import ClaudeSummaryModel
from jarvis.providers import catalog, registry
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


if __name__ == "__main__":
    unittest.main()
