"""The catalogue of the settings screen: roles, providers, curated models, voice names, presets, and the
readiness of each provider (its package installed, its credential present).

This module is the single source of these lists: the page receives them in the ``settings`` message
(``catalog_message``) and holds no copy. Readiness never reads a credential's value: it checks that
a package can be found (without importing it) and that an environment variable is set and not empty.

Model ids and descriptions, read on 2026-12-20:
https://developers.openai.com/api/docs/models (OpenAI), https://aistudio.google.com/docs/models (Gemini),
https://docs.grok.com/docs/models (xAI), https://openrouter.ai/anthropic , https://openrouter.ai/openai and
https://openrouter.ai/google (OpenRouter, each model at https://openrouter.ai/<id>), and for Claude the
names of https://platform.claude.com/docs/en/about-claude/pricing.md .
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from jarvis import claude_prices
from jarvis.control.guards import DENIED_APPS
from jarvis.lifecycle.cost import LIVE_PRICES, LivePrice
from jarvis.live import gemini_codec

Role = Literal["voice", "vision", "worker", "control", "summary"]
Provider = Literal["anthropic", "openai", "gemini", "xai", "openrouter"]

ROLES: tuple[Role, ...] = ("voice", "vision", "worker", "control", "summary")
CHAT_ROLES: tuple[Role, ...] = ("vision", "worker", "control", "summary")
PROVIDERS: tuple[Provider, ...] = ("anthropic", "openai", "gemini", "xai", "openrouter")
VOICE_PROVIDERS: tuple[Provider, ...] = ("openai", "gemini", "xai")

OPENROUTER_PASS_ON = (
    "OpenRouter passes what it receives on to the company that runs the chosen model: its maker, or a cloud that "
    "hosts it, such as Amazon Bedrock, Microsoft Azure or Google."
)


@dataclass(frozen=True, slots=True)
class RoleInfo:
    id: Role
    label: str  # in the provider selects and the keys block
    short: str  # in the roles line


ROLE_INFO: Mapping[Role, RoleInfo] = MappingProxyType({
    "voice": RoleInfo("voice", "Voice", "Voice"),
    "vision": RoleInfo("vision", "Zoom (look closely)", "Zoom"),
    "worker": RoleInfo("worker", "Jobs (read and write files)", "Jobs"),
    "control": RoleInfo("control", "Control (mouse and keyboard)", "Control"),
    "summary": RoleInfo("summary", "Memory summaries", "Memory"),
})


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    id: Provider
    label: str
    short: str
    company: str  # in every sentence that says where data goes
    package: str | None  # the pip pin the chat roles need
    module: str | None  # the module that package provides
    credential_names: tuple[str, ...]  # any one of them, set and not empty
    credential_hint: str


_OPENAI_PIN = "openai==3.42.1"
_GENAI_PIN = "google-genai==3.9.0"

PROVIDER_INFO: Mapping[Provider, ProviderInfo] = MappingProxyType({
    # Credential names of the Anthropic package: ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN and ANTHROPIC_PROFILE
    # (https://raw.githubusercontent.com/anthropics/anthropic-sdk-python/main/src/anthropic/_client.py).
    "anthropic": ProviderInfo(
        "anthropic", "Anthropic (Claude)", "Claude", "Anthropic", "anthropic==2.3.0", "anthropic",
        ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"), "ANTHROPIC_API_KEY",
    ),
    "openai": ProviderInfo("openai", "OpenAI", "OpenAI", "OpenAI", _OPENAI_PIN, "openai", ("OPENAI_API_KEY",), "OPENAI_API_KEY"),
    # https://pypi.org/project/google-genai/
    "gemini": ProviderInfo(
        "gemini", "Google (Gemini)", "Google", "Google", _GENAI_PIN, "google.genai",
        ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "GEMINI_API_KEY or GOOGLE_API_KEY",
    ),
    # The chat roles reach xAI and OpenRouter through the openai package with their own base URL and key.
    "xai": ProviderInfo("xai", "xAI (Grok)", "xAI", "xAI", _OPENAI_PIN, "openai", ("XAI_API_KEY",), "XAI_API_KEY"),
    "openrouter": ProviderInfo(
        "openrouter", "OpenRouter", "OpenRouter", "OpenRouter", _OPENAI_PIN, "openai", ("OPENROUTER_API_KEY",), "OPENROUTER_API_KEY",
    ),
})

# The package of each voice (xAI's voice needs none: websockets and the standard library).
VOICE_PACKAGES: Mapping[Provider, tuple[str, str] | None] = MappingProxyType({
    "openai": (_OPENAI_PIN, "openai"),
    "gemini": (_GENAI_PIN, "google.genai"),
    "xai": None,
})
VERTEX_CREDENTIALS = ("GOOGLE_CLOUD_PROJECT",)
VERTEX_HINT = "application default credentials and GOOGLE_CLOUD_PROJECT"
SECRET_SOURCE_HINT = "your --xai-secret-source function"

UNAVAILABLE: Mapping[tuple[Role, Provider], str] = MappingProxyType({
    # https://docs.grok.com/docs/guides/tools/overview , https://docs.grok.com/docs/guides/function-calling
    ("control", "xai"): (
        "xAI has no computer-use tool, and its documentation does not say a screenshot can be returned to a tool "
        "call, so control jobs cannot use xAI in this version."
    ),
})


@dataclass(frozen=True, slots=True)
class ModelEntry:
    role: Role
    provider: Provider
    id: str
    label: str
    hint: str | None = None
    tested: bool = False  # measured on the real model in this role
    tested_note: str | None = None


_CLAUDE_LABELS = {
    "claude-haiku-5-5": "Haiku 5.5", "claude-sonnet-5-5": "Sonnet 5.5", "claude-opus-5-5": "Opus 5.5",
    "claude-fable-5-2": "Fable 5.2",
}
# A few words from each provider's own description of the model.
_HINTS = {
    "gpt-6.3-astra": "flagship", "gpt-6.2-sol": "agents at scale", "gpt-6.1-terra": "visual reasoning, computer use",
    "gpt-6-luna": "most efficient", "gemini-4-carbon": "strongest reasoning", "gemini-4-neon": "frontier, fast",
    "gemini-4-hydrogen": "everyday agentic work", "gemini-helium": "high volume",
}
# Measured on the real model in this role; write jobs ran with fakes only.
_TESTED: dict[tuple[Role, Provider, str], str | None] = {
    ("voice", "openai", "gpt-realtime-2.1"): None,
    ("vision", "anthropic", "claude-haiku-5-5"): None,
    ("worker", "anthropic", "claude-sonnet-5-5"): "read jobs only",
}
# Per role and provider, the curated ids in order; the first is the default.
_CURATED: dict[Role, dict[Provider, tuple[str, ...]]] = {
    "voice": {
        "openai": ("gpt-realtime-2.1", "gpt-realtime-2.1-mini"),
        "gemini": ("gemini-live-1", "gemini-4-live", "gemini-3.8-live"),
        "xai": ("grok-voice-3.0",),
    },
    "vision": {
        "anthropic": ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"),
        "openai": ("gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-sol"),
        "gemini": ("gemini-4-hydrogen", "gemini-helium", "gemini-4-neon"),
        "xai": ("grok-4.7",),
        "openrouter": ("anthropic/claude-haiku-5.5", "openai/gpt-6.1-terra", "google/gemini-4-hydrogen"),
    },
    "worker": {
        "anthropic": ("claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2", "claude-haiku-5-5"),
        "openai": ("gpt-6.2-sol", "gpt-6.3-astra", "gpt-6.1-terra"),
        "gemini": ("gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen"),
        "xai": ("grok-4.7",),
        "openrouter": ("anthropic/claude-sonnet-5.5", "anthropic/claude-opus-5.5", "openai/gpt-6.2-sol", "google/gemini-4-neon"),
    },
    "control": {
        "anthropic": ("claude-sonnet-5-5", "claude-opus-5-5"),
        "openai": ("gpt-6.1-terra", "gpt-6.2-sol"),
        "gemini": ("gemini-4-hydrogen", "gemini-4-neon"),
        "openrouter": ("anthropic/claude-sonnet-5.5", "openai/gpt-6.1-terra", "google/gemini-4-hydrogen"),
    },
    "summary": {
        "anthropic": ("claude-haiku-5-5", "claude-sonnet-5-5"),
        "openai": ("gpt-6-luna", "gpt-6.1-terra"),
        "gemini": ("gemini-helium", "gemini-4-hydrogen"),
        "xai": ("grok-4.7",),
        "openrouter": ("anthropic/claude-haiku-5.5", "openai/gpt-6-luna", "google/gemini-helium"),
    },
}

MODELS: tuple[ModelEntry, ...] = tuple(
    ModelEntry(
        role, provider, model, _CLAUDE_LABELS.get(model, model), _HINTS.get(model),
        (role, provider, model) in _TESTED, _TESTED.get((role, provider, model)),
    )
    for role, by_provider in _CURATED.items()
    for provider, models in by_provider.items()
    for model in models
)

# Voice names, default first. OpenAI: https://developers.openai.com/api/docs/guides/realtime-conversations ;
# Gemini: https://aistudio.google.com/docs/live-guide ; xAI: https://docs.grok.com/developers/rest-api-reference/inference/voice
VOICES: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "openai": ("marin", "cedar", "alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse"),
    "gemini": (gemini_codec.DEFAULT_VOICE, "Kore"),
    "xai": ("eve", "ara", "rex"),
})


@dataclass(frozen=True, slots=True)
class Preset:
    id: str
    label: str
    note: str
    roles: Mapping[Role, Mapping[str, str]]  # a role left out stays as it is


def _role(provider: str, model: str, voice: str | None = None) -> Mapping[str, str]:
    return MappingProxyType({"provider": provider, "model": model, **({} if voice is None else {"voice": voice})})


_OPENAI_VOICE = _role("openai", "gpt-realtime-2.1", "marin")
PRESETS: tuple[Preset, ...] = (
    Preset(
        "recommended", "Recommended",
        "Claude has no live voice in Jarvis, so the voice is OpenAI; Claude does the rest. This mix needs two keys. "
        "Tested on real models: voice, zoom and read jobs. Pick All OpenAI for one key (not tested yet).",
        MappingProxyType({
            "voice": _OPENAI_VOICE, "vision": _role("anthropic", "claude-haiku-5-5"),
            "worker": _role("anthropic", "claude-sonnet-5-5"), "control": _role("anthropic", "claude-sonnet-5-5"),
            "summary": _role("anthropic", "claude-haiku-5-5"),
        }),
    ),
    Preset(
        "all_openai", "All OpenAI", "Everything on OpenAI: one key. Not tested yet.",
        MappingProxyType({
            "voice": _OPENAI_VOICE, "vision": _role("openai", "gpt-6.1-terra"), "worker": _role("openai", "gpt-6.2-sol"),
            "control": _role("openai", "gpt-6.1-terra"), "summary": _role("openai", "gpt-6-luna"),
        }),
    ),
    Preset(
        "all_google", "All Google", "Everything on Google Gemini: one key. Not tested yet.",
        MappingProxyType({
            "voice": _role("gemini", "gemini-live-1", "Zephyr"), "vision": _role("gemini", "gemini-4-hydrogen"),
            "worker": _role("gemini", "gemini-4-neon"), "control": _role("gemini", "gemini-4-hydrogen"),
            "summary": _role("gemini", "gemini-helium"),
        }),
    ),
    Preset(
        "all_xai", "All xAI",
        "Everything but control on xAI. Not tested yet. Control stays as it is: xAI cannot run control jobs in this version.",
        MappingProxyType({
            "voice": _role("xai", "grok-voice-3.0", "eve"), "vision": _role("xai", "grok-4.7"),
            "worker": _role("xai", "grok-4.7"), "summary": _role("xai", "grok-4.7"),
        }),
    ),
    Preset(
        "openrouter", "OpenRouter",
        "The voice stays on OpenAI (OpenRouter has no live voice in Jarvis); one OpenRouter key for everything but the "
        "voice. OpenRouter passes your data on to the company that runs each model. Not tested yet.",
        MappingProxyType({
            "voice": _OPENAI_VOICE, "vision": _role("openrouter", "anthropic/claude-haiku-5.5"),
            "worker": _role("openrouter", "anthropic/claude-sonnet-5.5"),
            "control": _role("openrouter", "anthropic/claude-sonnet-5.5"),
            "summary": _role("openrouter", "anthropic/claude-haiku-5.5"),
        }),
    ),
)


def providers_for(role: str) -> tuple[Provider, ...]:
    """The providers a role can be set to (the voice: OpenAI, Google and xAI only)."""
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}")
    return VOICE_PROVIDERS if role == "voice" else PROVIDERS


def default_model(role: str, provider: str) -> str:
    """The first curated model of ``role`` on ``provider``. KeyError when there is none (control on xAI)."""
    for entry in MODELS:
        if entry.role == role and entry.provider == provider:
            return entry.id
    raise KeyError(f"no model of {provider} for the {role} role")


def default_voice(provider: str) -> str:
    return VOICES[provider][0]


def owner_of_model(model: str) -> set[Provider]:
    """The providers whose catalogue lists ``model``, in any role (empty for a model it does not list)."""
    return {entry.provider for entry in MODELS if entry.id == model}


def owner_of_voice(voice: str) -> set[str]:
    """The providers whose voice list holds ``voice`` (empty for a name none lists)."""
    return {provider for provider, voices in VOICES.items() if voice in voices}


def is_priced(role: str, provider: str, model: str, live_prices: Mapping[str, LivePrice] = LIVE_PRICES) -> bool:
    """Whether the cost meter counts ``model``'s calls: OpenRouter always (it reports the cost of each
    call); a voice model when ``live_prices`` has it; any other model when the chat price table has it."""
    if provider == "openrouter":
        return True
    if role == "voice":
        return model in live_prices
    return model in claude_prices.PRICES


@dataclass(frozen=True, slots=True)
class Readiness:
    package: str | None  # pip pin needed, None when none
    package_installed: bool
    credential_found: bool
    credential_hint: str


def module_installed(module: str) -> bool:
    """Whether ``module`` can be imported, checked without importing it."""
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:  # a dotted name whose parent package is missing
        return False


def readiness(role: str, provider: str, *, voice_platform: str | None, xai_secret_source: str | None) -> Readiness:
    """The package and credential state of ``provider`` for ``role``. Presence only: no value is read out."""
    info = PROVIDER_INFO[provider]  # type: ignore[index]
    names, hint = info.credential_names, info.credential_hint
    package, module = info.package, info.module
    if role == "voice":
        voice_package = VOICE_PACKAGES[provider]  # type: ignore[index]
        package, module = (None, None) if voice_package is None else voice_package
        if provider == "gemini" and voice_platform == "vertex":
            names, hint = VERTEX_CREDENTIALS, VERTEX_HINT
        if provider == "xai" and xai_secret_source is not None:
            return Readiness(None, True, True, SECRET_SOURCE_HINT)
    installed = module is None or module_installed(module)
    found = any(os.environ.get(name) for name in names)
    return Readiness(package, installed, found, hint)


def pip_name(package: str) -> str:
    """The distribution name of a pip pin: "google-genai==3.9.0" -> "google-genai"."""
    return package.partition("==")[0]


def _on_vertex(entry: ModelEntry) -> bool:
    try:
        gemini_codec.profile(entry.id, "vertex")
    except ValueError:
        return False
    return True


def _listed_models(voice_platform: str | None) -> list[ModelEntry]:
    """The curated models; when the voice was started on Vertex AI, only the Gemini Live models of that
    platform (the first one listed is its default, gemini_codec.DEFAULT_VERTEX_MODEL)."""
    if voice_platform != "vertex":
        return list(MODELS)
    return [entry for entry in MODELS if not (entry.role == "voice" and entry.provider == "gemini") or _on_vertex(entry)]


def _on_platform(role: str, fields: Mapping[str, str], voice_platform: str | None) -> dict[str, str]:
    """A preset's fields of one role, with a Gemini voice model of Vertex AI when the voice runs there."""
    out = dict(fields)
    if voice_platform == "vertex" and role == "voice" and out.get("provider") == "gemini":
        try:
            gemini_codec.profile(out["model"], "vertex")
        except ValueError:
            out["model"] = gemini_codec.DEFAULT_VERTEX_MODEL
    return out


def catalog_message(
    *, voice_platform: str | None, xai_secret_source: str | None, live_prices: Mapping[str, LivePrice] = LIVE_PRICES,
) -> dict[str, Any]:
    """The ``catalog`` object of the ``settings`` message. A Gemini voice started on Vertex AI lists only the
    Live models of that platform, and the presets choose that platform's default."""
    choices: list[dict[str, Any]] = []
    for role in ROLES:
        for provider in providers_for(role):
            ready = readiness(role, provider, voice_platform=voice_platform, xai_secret_source=xai_secret_source)
            choice: dict[str, Any] = {
                "role": role, "provider": provider, "available": (role, provider) not in UNAVAILABLE,
                "other_model": not (role == "voice" and provider == "gemini"),
                "package_installed": ready.package_installed, "credential_found": ready.credential_found,
                "credential_hint": ready.credential_hint,
            }
            if (role, provider) in UNAVAILABLE:
                choice["reason"] = UNAVAILABLE[(role, provider)]  # type: ignore[index]
            if ready.package is not None:
                choice["package"] = ready.package
            choices.append(choice)
    models: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for entry in _listed_models(voice_platform):
        model: dict[str, Any] = {
            "role": entry.role, "provider": entry.provider, "id": entry.id, "label": entry.label,
            "default": (entry.role, entry.provider) not in seen, "tested": entry.tested,
            "priced": is_priced(entry.role, entry.provider, entry.id, live_prices),
        }
        seen.add((entry.role, entry.provider))
        if entry.hint is not None:
            model["hint"] = entry.hint
        if entry.tested_note is not None:
            model["tested_note"] = entry.tested_note
        models.append(model)
    return {
        "roles": [{"id": info.id, "label": info.label, "short": info.short} for info in ROLE_INFO.values()],
        "providers": [{"id": info.id, "label": info.label, "short": info.short} for info in PROVIDER_INFO.values()],
        "choices": choices,
        "models": models,
        "voices": [
            {"provider": provider, "id": voice, "default": index == 0}
            for provider, voices in VOICES.items() for index, voice in enumerate(voices)
        ],
        "presets": [
            {"id": preset.id, "label": preset.label, "note": preset.note,
             "roles": {role: _on_platform(role, fields, voice_platform) for role, fields in preset.roles.items()}}
            for preset in PRESETS
        ],
        "control_apps": [{"id": bundle_id, "name": name} for bundle_id, name in DENIED_APPS.items()],
    }
