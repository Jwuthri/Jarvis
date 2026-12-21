"""The model of each role other than the voice, built for the provider the settings choose.

Anthropic keeps its own classes (ClaudeVision, ClaudeWorkerModel, the control model, ClaudeSummaryModel).
OpenAI, xAI and OpenRouter go through ``jarvis.providers.openai_chat``, Gemini through
``jarvis.providers.gemini_chat``; those modules are imported only when chosen. A model server on this Mac
goes through ``jarvis.providers.local_chat``, which needs only the standard library, except the model id
``mlx_model.CHAT_MODEL``: that one runs inside the brain with MLX (``jarvis.providers.mlx_model``, its
package imported at the first call), as does the decision model ``mlx_model.DECISION_MODEL``. The talk model (the
chat model of the local voice) runs on this Mac or on OpenAI (``jarvis.providers.openai_talk``, imported
only when chosen). A role that cannot run on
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
from jarvis.live.local_voice.base import TalkModel
from jarvis.memory import ClaudeSummaryModel, SummaryModel
from jarvis.providers import catalog, local_chat, mlx_model
from jarvis.providers.local_chat import LOCAL_CONTROL_TIMEOUT_S, LOCAL_WORKER_TIMEOUT_S
from jarvis.providers.local_server import LocalServer
from jarvis.tools.look import ClaudeVision, VisionClient
from jarvis.worker.agent import CALL_TIMEOUT_S, ClaudeWorkerModel, WorkerModel

OnUsage = Callable[[str, claude_prices.Usage], None]  # (model id to price the call by, usage)

_OPENAI_CHAT = "jarvis.providers.openai_chat"  # OpenAI, xAI and OpenRouter
_GEMINI_CHAT = "jarvis.providers.gemini_chat"
_OPENAI_TALK = "jarvis.providers.openai_talk"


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


def _server(local: LocalServer | None) -> LocalServer:
    """The model server of a role on this Mac. ValueError when none was given (a bug)."""
    if local is None:
        raise ValueError("a role on this Mac needs the local server")
    return local


def vision_client(provider: str, model: str, *, on_usage: OnUsage, local: LocalServer | None = None) -> VisionClient:
    """The client behind look_closely. ``local``: the model server on this Mac, for the provider "local"."""
    _check("vision", provider)
    if provider == "local" and model == mlx_model.CHAT_MODEL:
        return mlx_model.MlxVision(model, on_usage=on_usage)
    if provider == "local":
        return local_chat.vision_client(_server(local), model, on_usage=on_usage)
    if provider == "anthropic":
        return ClaudeVision(model, on_usage=on_usage)
    if provider == "gemini":
        return _module(provider).vision_client(model, on_usage=on_usage)
    return _module(provider).vision_client(provider, model, on_usage=on_usage)


def _chat_worker(role: str, provider: str, model: str, timeout_s: float, local: LocalServer | None) -> WorkerModel:
    _check(role, provider)
    if provider == "local" and model == mlx_model.CHAT_MODEL:
        return mlx_model.MlxWorkerModel(model)
    if provider == "local":
        return local_chat.worker_model(_server(local), model, timeout_s=timeout_s)
    if provider == "gemini":
        return _module(provider).worker_model(model, timeout_s=timeout_s)
    return _module(provider).worker_model(provider, model, timeout_s=timeout_s)


def worker_model(provider: str, model: str, *, local: LocalServer | None = None) -> WorkerModel:
    """The model of file jobs (run_task); a model on this Mac gets a longer call timeout."""
    if provider == "anthropic":
        _check("worker", provider)
        return ClaudeWorkerModel(model)
    timeout_s = LOCAL_WORKER_TIMEOUT_S if provider == "local" else CALL_TIMEOUT_S
    return _chat_worker("worker", provider, model, timeout_s, local)


def control_model(provider: str, model: str, *, local: LocalServer | None = None) -> WorkerModel:
    """The model of control jobs, with the control call timeout (a turn carries every screenshot)."""
    if provider == "anthropic":
        _check("control", provider)
        return claude_control_model(model)
    timeout_s = LOCAL_CONTROL_TIMEOUT_S if provider == "local" else ControlLimits().call_timeout_s
    return _chat_worker("control", provider, model, timeout_s, local)


def summary_model(provider: str, model: str, *, local: LocalServer | None = None) -> SummaryModel:
    """The model that writes the summary of a live run for memory."""
    _check("summary", provider)
    if provider == "local" and model == mlx_model.CHAT_MODEL:
        return mlx_model.MlxSummaryModel(model)
    if provider == "local":
        return local_chat.summary_model(_server(local), model)
    if provider == "anthropic":
        return ClaudeSummaryModel(model)
    if provider == "gemini":
        return _module(provider).summary_model(model)
    return _module(provider).summary_model(provider, model)


def talk_model(provider: str, model: str, *, local: LocalServer | None = None) -> TalkModel:
    """The chat model that answers when the voice is on this Mac: on this Mac, or on OpenAI."""
    _check("talk", provider)  # refuses every provider but these two
    if provider == "local" and model == mlx_model.CHAT_MODEL:
        return mlx_model.MlxTalkModel(model)
    if provider == "local":
        return local_chat.talk_model(_server(local), model)
    return importlib.import_module(_OPENAI_TALK).talk_model(model)


def decision_model(provider: str, model: str) -> Callable[..., Any]:
    """``decide(state, questions)`` of the decision model (``selfjev_mlx.decide``): only the SelfJev adapter
    on this Mac so far. Raises RoleUnavailable for anything else."""
    if provider != "local" or model != mlx_model.DECISION_MODEL:
        raise RoleUnavailable(f"decisions run only on this Mac with {mlx_model.DECISION_MODEL}")
    return importlib.import_module("jarvis.providers.selfjev_mlx").decide
