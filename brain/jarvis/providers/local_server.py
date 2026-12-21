"""The model server on this Mac (Ollama, LM Studio or another OpenAI-compatible server): what it is,
which models it has, and which of them run somewhere else.

Both servers list their models at ``GET /v1/models`` (https://docs.ollama.com/api/openai-compatibility ,
https://lmstudio.ai/docs/developer/openai-compat). Ollama also answers ``/api/tags`` and
``/api/version``; LM Studio answers ``/api/v0/models`` (https://lmstudio.ai/docs/developer/rest/endpoints).

Ollama can forward a model to another computer: its cloud models (ids ending in ``:cloud`` or
``-cloud``) go to ollama.com, and ``/api/tags`` marks every forwarded model with ``remote_host`` or
``remote_model`` (https://docs.ollama.com/api/tags). Jarvis refuses both, at build and, through
``remote_problem``, before every call. LM Studio and other servers do not say where a model runs.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Literal

from jarvis.net_guard import check_local_url, shown_text
from jarvis.providers.local_http import LocalHttpError, get_json

log = logging.getLogger(__name__)

Kind = Literal["ollama", "lmstudio", "other"]
DEFAULT_LOCAL_URL = "http://127.0.0.1:11434/v1"
REMOTE_CHECK_TTL_S = 60.0
PROBE_TIMEOUT_S = 2.0
VERSION_MAX_CHARS = 40
HOST_MAX_CHARS = 100
_CLOUD_SUFFIXES = (":cloud", "-cloud")


@dataclass(frozen=True, slots=True)
class LocalServer:
    url: str  # the base, for example http://127.0.0.1:11434/v1
    kind: Kind | None  # None: unknown (no answer at build)


@dataclass(frozen=True, slots=True)
class ServerStatus:
    url: str
    reachable: bool
    kind: Kind | None
    version: str | None  # Ollama's /api/version, cut to 40 characters; None otherwise
    models: tuple[str, ...]  # usable ids, sorted, refused ones left out
    refused: tuple[str, ...]  # cloud or remote ids, sorted
    reason: str | None  # set when not reachable
    checked_at: float  # time.monotonic() of the probe

    @property
    def server(self) -> LocalServer:
        return LocalServer(self.url, self.kind)


def where(url: str) -> str:
    """``host:port`` of a local URL, for messages; no name is looked up."""
    return check_local_url(url, resolve=False).where


def _root(url: str) -> str:
    """The server's root: the base URL without a trailing ``/v1``."""
    base = url.rstrip("/")
    return base[: -len("/v1")] if base.endswith("/v1") else base


def is_cloud_id(model: str) -> bool:
    """Whether ``model`` names an Ollama cloud model, whose prompts go to ollama.com."""
    return model.lower().endswith(_CLOUD_SUFFIXES)


def cloud_sentence(model: str) -> str:
    return f"{model} is an Ollama cloud model: its prompts go to ollama.com. Choose a model that runs on this Mac."


def missing_sentence(model: str, url: str) -> str:
    return f"the model {model} is not on the local server at {where(url)}: run ollama pull {model}, or load it in LM Studio"


def _no_server_sentence(url: str) -> str:
    return f"no local server answers at {where(url)}: start Ollama or LM Studio"


def _tag_entries(body: Any) -> list[dict[str, Any]] | None:
    """The model entries of an /api/tags answer, or None when it is not one."""
    if not isinstance(body, dict) or not isinstance(body.get("models"), list):
        return None
    return [entry for entry in body["models"] if isinstance(entry, dict)]


def _names(entry: dict[str, Any]) -> set[str]:
    return {value for value in (entry.get("name"), entry.get("model")) if isinstance(value, str)}


def _matches(entry: dict[str, Any], model: str) -> bool:
    """Whether a tags entry is ``model``; a name without a tag also matches ``<name>:latest``."""
    names = _names(entry)
    return model in names or (":" not in model and f"{model}:latest" in names)


def _is_remote(entry: dict[str, Any]) -> bool:
    return "remote_host" in entry or "remote_model" in entry


async def _get(url: str, timeout_s: float) -> tuple[int, Any] | None:
    try:
        return await get_json(url, timeout_s=timeout_s)
    except LocalHttpError:
        return None


async def probe(url: str, *, timeout_s: float = PROBE_TIMEOUT_S) -> ServerStatus:
    """What answers at ``url``: its kind, version and models. Never raises for a missing server."""
    now = time.monotonic()
    try:
        check_local_url(url)
    except ValueError as exc:
        return ServerStatus(url, False, None, None, (), (), str(exc), now)
    base = url.rstrip("/")
    listed = await _get(f"{base}/models", timeout_s)
    data = listed[1].get("data") if listed is not None and listed[0] == 200 and isinstance(listed[1], dict) else None
    if not isinstance(data, list):
        return ServerStatus(url, False, None, None, (), (), _no_server_sentence(url), now)
    ids = {item["id"] for item in data if isinstance(item, dict) and isinstance(item.get("id"), str)}
    root = _root(url)
    kind: Kind = "other"
    version: str | None = None
    remote: set[str] = set()
    tags = await _get(f"{root}/api/tags", timeout_s)
    entries = _tag_entries(tags[1]) if tags is not None and tags[0] == 200 else None
    if entries is not None:
        kind = "ollama"
        for entry in entries:
            if _is_remote(entry):
                remote |= _names(entry)
        remote |= {model for model in ids if any(_is_remote(entry) and _matches(entry, model) for entry in entries)}
        answer = await _get(f"{root}/api/version", timeout_s)
        if answer is not None and answer[0] == 200 and isinstance(answer[1], dict) and isinstance(answer[1].get("version"), str):
            version = shown_text(answer[1]["version"], VERSION_MAX_CHARS) or None
    else:
        studio = await _get(f"{root}/api/v0/models", timeout_s)
        if studio is not None and studio[0] == 200:
            kind = "lmstudio"
    refused = {model for model in ids if is_cloud_id(model)} | remote
    return ServerStatus(
        url=url,
        reachable=True,
        kind=kind,
        version=version,
        models=tuple(sorted(ids - refused)),
        refused=tuple(sorted(refused)),
        reason=None,
        checked_at=now,
    )


def model_problem(status: ServerStatus, model: str) -> str | None:
    """Why ``model`` cannot run on the probed server, or None (also when it did not answer: each call checks again)."""
    if is_cloud_id(model):
        return cloud_sentence(model)
    if not status.reachable:
        return None
    if model in status.refused:
        return f"the model {model} runs outside this Mac (an Ollama cloud model); choose a local one"
    if model not in status.models:
        return missing_sentence(model, status.url)
    return None


# The per-call check: (server url, model) -> (time.monotonic() of the check, its answer).
_remote_checks: dict[tuple[str, str], tuple[float, str | None]] = {}
_warned_remote: set[str] = set()
# Server URLs whose /api/tags answered as Ollama's does, though the build saw no Ollama there.
_ollama_found: set[str] = set()


def forget_remote_checks() -> None:
    """Drop every cached answer of ``remote_problem`` (for tests)."""
    _remote_checks.clear()
    _warned_remote.clear()
    _ollama_found.clear()


def is_ollama(server: LocalServer) -> bool:
    """Whether ``server`` is Ollama: as the build saw it, or as a later ``remote_problem`` check found it."""
    return server.kind == "ollama" or server.url in _ollama_found


def _unchecked(model: str, why: str) -> str:
    return f"Jarvis could not check where the model {model} runs: {why}"


async def remote_problem(server: LocalServer, model: str) -> str | None:
    """Why ``model`` may not be called now, read from Ollama's /api/tags, or None.

    Runs before every chat call of every local role. An answer is cached for REMOTE_CHECK_TTL_S. A
    server that refuses the connection is not there: None, not cached, and the call then fails with its
    own sentence. When the server is Ollama, or Jarvis does not know what it is, a list that is slow,
    broken off or unreadable is a problem (not cached): the call is not sent unchecked. A server that
    answers /api/tags with something else is not Ollama and cannot say where its models run: None.
    """
    if is_cloud_id(model):
        return cloud_sentence(model)
    key = (server.url, model)
    cached = _remote_checks.get(key)
    now = time.monotonic()
    if cached is not None and now - cached[0] < REMOTE_CHECK_TTL_S:
        return cached[1]
    ollama = is_ollama(server)
    try:
        status, body = await get_json(f"{_root(server.url)}/api/tags", timeout_s=PROBE_TIMEOUT_S)
    except LocalHttpError as exc:
        if exc.kind == "refused" or not (ollama or server.kind is None):
            return None
        return _unchecked(model, str(exc))
    entries = _tag_entries(body) if status == 200 else None
    if entries is None and ollama:
        return _unchecked(model, f"Ollama's list of models could not be read (HTTP {status})")
    problem: str | None = None
    if entries is not None:
        _ollama_found.add(server.url)
        entry = next((entry for entry in entries if _matches(entry, model)), None)
        if entry is None:
            problem = missing_sentence(model, server.url)
        elif _is_remote(entry):
            target = shown_text(entry.get("remote_host"), HOST_MAX_CHARS) or "another computer"
            problem = f"the model {model} runs outside this Mac (Ollama sends it to {target}); choose a local one"
            if model not in _warned_remote:
                _warned_remote.add(model)
                log.warning("local model %s: refused, Ollama runs it outside this Mac", model)
    _remote_checks[key] = (now, problem)
    return problem
