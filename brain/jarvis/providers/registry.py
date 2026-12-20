"""The model of each role other than the voice, built for the provider the settings choose.

Anthropic keeps its own classes (ClaudeVision, ClaudeWorkerModel, the control model, ClaudeSummaryModel).
OpenAI, xAI and OpenRouter go through ``jarvis.providers.openai_chat``, Gemini through
``jarvis.providers.gemini_chat``; those modules are imported only when chosen. A role that cannot run on
its provider here (its package is missing, or this version does not support the pair) raises
RoleUnavailable with a short reason that is safe to show. Credentials are never checked here: a missing
key makes the first call fail with the provider's own error.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

from jarvis import claude_prices
from jarvis.control.guards import ControlLimits
from jarvis.control.loop import claude_control_model
from jarvis.memory import ClaudeSummaryModel, SummaryModel
from jarvis.providers import catalog
from jarvis.tools.look import ClaudeVision, VisionClient
from jarvis.worker.agent import CALL_TIMEOUT_S, ClaudeWorkerModel, WorkerModel

OnUsage = Callable[[str, claude_prices.Usage], None]  # (model id to price the call by, usage)

_OPENAI_CHAT = "jarvis.providers.openai_chat"  # OpenAI, xAI and OpenRouter
_GEMINI_CHAT = "jarvis.providers.gemini_chat"


class RoleUnavailable(Exception):
    """The role cannot run on this provider here; ``reason`` is short and safe to show."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def unavailable_reason(role: str, provider: str) -> str | None:
    """Why ``role`` cannot run on ``provider`` here, or None when it can (the credential is not checked)."""
    if provider not in catalog.providers_for(role):
        raise ValueError(f"{provider!r} is not a provider of the {role} role")
    reason = catalog.UNAVAILABLE.get((role, provider))  # type: ignore[call-overload]
    if reason is not None:
        return reason
    ready = catalog.readiness(role, provider, voice_platform=None, xai_secret_source=None)
    if not ready.package_installed:
        assert ready.package is not None  # a choice without a package is always installed
        return f"the {catalog.pip_name(ready.package)} package is not installed: pip install {ready.package}"
    return None


def _check(role: str, provider: str) -> None:
    reason = unavailable_reason(role, provider)
    if reason is not None:
        raise RoleUnavailable(reason)


def _module(provider: str) -> Any:
    return importlib.import_module(_GEMINI_CHAT if provider == "gemini" else _OPENAI_CHAT)


def vision_client(provider: str, model: str, *, on_usage: OnUsage) -> VisionClient:
    """The client behind look_closely."""
    _check("vision", provider)
    if provider == "anthropic":
        return ClaudeVision(model, on_usage=on_usage)
    if provider == "gemini":
        return _module(provider).vision_client(model, on_usage=on_usage)
    return _module(provider).vision_client(provider, model, on_usage=on_usage)


def _chat_worker(role: str, provider: str, model: str, timeout_s: float) -> WorkerModel:
    _check(role, provider)
    if provider == "gemini":
        return _module(provider).worker_model(model, timeout_s=timeout_s)
    return _module(provider).worker_model(provider, model, timeout_s=timeout_s)


def worker_model(provider: str, model: str) -> WorkerModel:
    """The model of file jobs (run_task)."""
    if provider == "anthropic":
        _check("worker", provider)
        return ClaudeWorkerModel(model)
    return _chat_worker("worker", provider, model, CALL_TIMEOUT_S)


def control_model(provider: str, model: str) -> WorkerModel:
    """The model of control jobs, with the control call timeout (a turn carries every screenshot)."""
    if provider == "anthropic":
        _check("control", provider)
        return claude_control_model(model)
    return _chat_worker("control", provider, model, ControlLimits().call_timeout_s)


def summary_model(provider: str, model: str) -> SummaryModel:
    """The model that writes the summary of a live run for memory."""
    _check("summary", provider)
    if provider == "anthropic":
        return ClaudeSummaryModel(model)
    if provider == "gemini":
        return _module(provider).summary_model(model)
    return _module(provider).summary_model(provider, model)
