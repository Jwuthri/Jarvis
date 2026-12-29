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

import asyncio
import importlib.util
import json
import logging
import os
import re
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from jarvis import claude_prices
from jarvis.control.guards import DENIED_APPS
from jarvis.lifecycle.cost import LIVE_PRICES, LivePrice
from jarvis.live import gemini_codec
from jarvis.live.local_voice import tts_mlx, turn
from jarvis.live.local_voice.engines import DEFAULT_VOICE, SPEECH_ENGINES, SPEECH_MODELS, TTS_MODELS
from jarvis.providers import mlx_model
from jarvis.providers.local_server import ServerStatus

log = logging.getLogger(__name__)

Role = Literal["voice", "vision", "worker", "control", "summary", "talk", "decision"]
Provider = Literal["anthropic", "openai", "gemini", "xai", "openrouter", "local"]

ROLES: tuple[Role, ...] = ("voice", "vision", "worker", "control", "summary", "talk", "decision")
CHAT_ROLES: tuple[Role, ...] = ("vision", "worker", "control", "summary")
PROVIDERS: tuple[Provider, ...] = ("anthropic", "openai", "gemini", "xai", "openrouter", "local")
VOICE_PROVIDERS: tuple[Provider, ...] = ("openai", "gemini", "xai", "local")
# The decision model answers typed questions (jarvis.decide): the Decisions APIs of OpenAI, Google and OpenRouter, or
# SelfJev here. It is a choice of its own: no other role changes it.
DECISION_PROVIDERS: tuple[Provider, ...] = ("openai", "gemini", "openrouter", "local")
# The roles that answer through a chat model: the work roles and the talk model.
TEXT_ROLES: tuple[Role, ...] = ("vision", "worker", "control", "summary", "talk")

# A model id as the settings accept it.
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}")
MODEL_LABEL_CHARS = 64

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
    "talk": RoleInfo("talk", "Talk (answers when the voice is on this Mac)", "Talk"),
    "decision": RoleInfo("decision", "Decision model (quick checks while Jarvis acts in apps)", "Decisions"),
})


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    id: Provider
    label: str
    short: str
    company: str  # in every sentence that says where data goes
    package: str | None  # the pip pin the chat roles need
    module: str | None  # the module that package provides
    credential_names: tuple[str, ...]  # any one of them, set and not empty; none: no key is needed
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
    # A model server on this Mac, reached through the standard library: no package and no key.
    "local": ProviderInfo("local", "On this Mac (Ollama, LM Studio)", "This Mac", "a model on this Mac", None, None, (), "no key needed"),
})

# The package of each voice (xAI's voice needs none: websockets and the standard library).
VOICE_PACKAGES: Mapping[Provider, tuple[str, str] | None] = MappingProxyType({
    "openai": (_OPENAI_PIN, "openai"),
    "gemini": (_GENAI_PIN, "google.genai"),
    "xai": None,
    "local": None,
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
    **{("talk", provider): "In this version the talk model runs on this Mac or on OpenAI only." for provider in ("anthropic", "gemini", "xai", "openrouter")},
})
# A few words shown under the provider select of a role.
CHOICE_NOTES: Mapping[tuple[Role, Provider], str] = MappingProxyType({
    ("control", "local"): (
        "Not tested. Small local models often miss clicks: start with Dry run, and use a vision model with tool calling, "
        "such as qwen3-vl:8b."
    ),
    ("talk", "local"): (
        "A small model mishears and starts jobs you did not ask for more often: keep job approval on Ask every time."
    ),
    ("worker", "local"): (
        "Not tested. Small models follow text inside files more easily; the sandbox, the folders and the Allow click still apply."
    ),
    ("decision", "local"): (
        "SelfJev (Qwen3.5-4B with the SelfJev adapter) on this Mac. Until it is installed, a simple offline check answers, "
        "which asks you before more actions."
    ),
    ("decision", "openrouter"): "Jev on OpenRouter's Decisions endpoint.",
    ("decision", "gemini"): "Google's Decisions API. Not tested yet.",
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
    ("voice", "openai", "gpt-realtime-2.1-mini"): "100 voice commands",
    ("voice", "local", "qwen3-asr-0.6b"): "with Qwen3-TTS Ryan",
    ("talk", "openai", "gpt-6-luna"): "hybrid voice",
    ("talk", "local", mlx_model.CHAT_MODEL): "local voice",
    ("vision", "anthropic", "claude-haiku-5-5"): None,
    ("worker", "anthropic", "claude-sonnet-5-5"): "read jobs only",
}
# Model tags of Ollama's library (https://ollama.com/library/qwen3/tags ,
# https://ollama.com/library/qwen3-vl/tags). The talk model is an instruct model, which answers without
# thinking first: only Ollama can turn a thinking model's thinking off.
_QWEN_SMALL = "qwen3:4b-instruct-2507"
_QWEN = "qwen3:8b"
_QWEN_VL_SMALL = "qwen3-vl:4b-instruct"
_QWEN_VL = "qwen3-vl:8b"
# The default model of every role on this Mac: Qwen3.5-4B in the brain through MLX, with the SelfJev adapter
# for decisions (docs/offline-models.md, "The models we propose"). Settings marks it Recommended and the
# "All on this Mac" preset uses it for every text role but control, which keeps its vision model.
# ponytail: listed last per role, so default_model stays an Ollama model: the engine needs mlx_vlm and its pinned
# weights, and without them a role defaulting to it is unavailable. Move it first when that trade is wanted.
LOCAL_LLM = mlx_model.CHAT_MODEL
LOCAL_DECISION = mlx_model.DECISION_MODEL  # the SelfJev adapter on that model, for jarvis.decide
# The speech-to-text models we propose come first in SPEECH_ENGINES (engines.SPEECH_MODELS), default first.
_LOCAL_SPEECH = SPEECH_ENGINES
LOCAL_HINT = "suggested, not tested"
SERVER_HINT = "on your server"
# Per role and provider, the curated ids in order; the first is the default. The voice "models" of this Mac
# are its speech-to-text engines.
_CURATED: dict[Role, dict[Provider, tuple[str, ...]]] = {
    "voice": {
        "openai": ("gpt-realtime-2.1", "gpt-realtime-2.1-mini"),
        "gemini": ("gemini-live-1", "gemini-4-live", "gemini-3.8-live"),
        "xai": ("grok-voice-3.0",),
        "local": _LOCAL_SPEECH,
    },
    "vision": {
        "anthropic": ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"),
        "openai": ("gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-sol"),
        "gemini": ("gemini-4-hydrogen", "gemini-helium", "gemini-4-neon"),
        "xai": ("grok-4.7",),
        "openrouter": ("anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.5", "openai/gpt-6.1-terra", "google/gemini-4-hydrogen"),
        "local": (_QWEN_VL_SMALL, _QWEN_VL, LOCAL_LLM),
    },
    "worker": {
        "anthropic": ("claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2", "claude-haiku-5-5"),
        "openai": ("gpt-6.2-sol", "gpt-6.3-astra", "gpt-6.1-terra"),
        "gemini": ("gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen"),
        "xai": ("grok-4.7",),
        "openrouter": ("anthropic/claude-sonnet-5.5", "anthropic/claude-opus-5.5", "openai/gpt-6.2-sol", "google/gemini-4-neon"),
        "local": (_QWEN, "qwen3:30b-a3b-instruct-2507", _QWEN_SMALL, LOCAL_LLM),
    },
    "control": {
        "anthropic": ("claude-sonnet-5-5", "claude-opus-5-5"),
        "openai": ("gpt-6.1-terra", "gpt-6.2-sol"),
        "gemini": ("gemini-4-hydrogen", "gemini-4-neon"),
        "openrouter": ("anthropic/claude-sonnet-5.5", "openai/gpt-6.1-terra", "google/gemini-4-hydrogen"),
        "local": (_QWEN_VL, _QWEN_VL_SMALL),
    },
    "summary": {
        "anthropic": ("claude-haiku-5-5", "claude-sonnet-5-5"),
        "openai": ("gpt-6-luna", "gpt-6.1-terra"),
        "gemini": ("gemini-helium", "gemini-4-hydrogen"),
        "xai": ("grok-4.7",),
        "openrouter": ("anthropic/claude-haiku-5.5", "openai/gpt-6-luna", "google/gemini-helium"),
        "local": (_QWEN_SMALL, _QWEN, LOCAL_LLM),
    },
    "talk": {
        "openai": ("gpt-6-luna", "gpt-6.1-terra"),
        "local": (_QWEN_SMALL, LOCAL_LLM),
    },
    # The OpenAI Decisions API serves gpt-6-luna only (API reference, 2026-12-21).
    "decision": {
        "openai": ("gpt-6-luna",),
        "gemini": ("gemini-decision-2",),  # https://aistudio.google.com/docs/decisions
        "openrouter": ("typesafe/jev-1.14",),
        "local": (LOCAL_DECISION,),
    },
}


def _hint(role: str, provider: str, model: str) -> str | None:
    if provider == "local":
        return None if role == "voice" or (role, provider, model) in _TESTED else LOCAL_HINT
    return _HINTS.get(model)


MODELS: tuple[ModelEntry, ...] = tuple(
    ModelEntry(
        role, provider, model, _CLAUDE_LABELS.get(model, model), _hint(role, provider, model),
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
    # The system voice of this Mac (no -v option for say), then the voices of mlx-audio; catalog_message adds the
    # voices say lists. ponytail: say stays the default (it needs no download); Settings recommends Qwen3-TTS and the
    # "All on this Mac" preset uses it.
    "local": ("default", DEFAULT_VOICE, *(v for v in tts_mlx.DEFAULT_VOICES.values() if v != DEFAULT_VOICE)),
})


@dataclass(frozen=True, slots=True)
class Preset:
    id: str
    label: str
    note: str
    roles: Mapping[Role, Mapping[str, str]]  # a role left out stays as it is
    offline: bool = False  # the value the preset gives limits.offline
    approval: str | None = None  # "each": the client takes approvals back so every job asks (approval.revoke)


def _role(provider: str, model: str, voice: str | None = None) -> Mapping[str, str]:
    return MappingProxyType({"provider": provider, "model": model, **({} if voice is None else {"voice": voice})})


_OPENAI_VOICE = _role("openai", "gpt-realtime-2.1", "marin")
_DECISION = _role("openai", "gpt-6-luna")
_QWEN_VOICE = _role("local", "qwen3-asr-0.6b", DEFAULT_VOICE)
HYBRID = MappingProxyType({"voice": _QWEN_VOICE, "talk": _role("openai", "gpt-6-luna")})
# The agent is one model: a preset gives jobs, control and zoom the same one where the provider can do all three.
PRESETS: tuple[Preset, ...] = (
    Preset(
        "recommended", "Hybrid · Recommended",
        "Qwen3-ASR and Qwen3-TTS Ryan run on this Mac. GPT-6 Luna receives transcripts and tool context on OpenAI. "
        "93/100 tasks · 2.71 s median · about $0.012 per 100 commands.",
        HYBRID,
    ),
    Preset(
        "cloud_voice", "Cloud voice",
        "OpenAI processes audio with GPT Realtime 2.1 Mini and Marin. "
        "94/100 tasks · 1.73 s median · about $0.42 per 100 commands.",
        MappingProxyType({"voice": _role("openai", "gpt-realtime-2.1-mini", "marin")}),
    ),
    Preset(
        "local_voice", "Local voice",
        "Qwen3-ASR, Qwen3.5-4B and Qwen3-TTS Ryan run on this Mac. Other tools can still go online. "
        "89/100 tasks · 4.73 s median · $0 metered inference.",
        MappingProxyType({"voice": _QWEN_VOICE, "talk": _role("local", LOCAL_LLM)}),
    ),
    Preset(
        "claude_voice", "OpenAI + Claude",
        "Claude has no live voice in Jarvis, so the voice is OpenAI; Claude does the rest. This mix needs two keys. "
        "Tested on real models: voice and read jobs. Pick All OpenAI for one key (not tested yet).",
        MappingProxyType({
            "voice": _OPENAI_VOICE, "vision": _role("anthropic", "claude-sonnet-5-5"),
            "worker": _role("anthropic", "claude-sonnet-5-5"), "control": _role("anthropic", "claude-sonnet-5-5"),
            "summary": _role("anthropic", "claude-haiku-5-5"), "decision": _DECISION,
        }),
    ),
    Preset(
        "all_openai", "All OpenAI", "Everything on OpenAI: one key. Not tested yet.",
        MappingProxyType({
            "voice": _OPENAI_VOICE, "vision": _role("openai", "gpt-6.2-sol"), "worker": _role("openai", "gpt-6.2-sol"),
            "control": _role("openai", "gpt-6.2-sol"), "summary": _role("openai", "gpt-6-luna"), "decision": _DECISION,
        }),
    ),
    Preset(
        "all_google", "All Google", "Everything on Google Gemini: one key. Not tested yet.",
        MappingProxyType({
            "voice": _role("gemini", "gemini-live-1", "Zephyr"), "vision": _role("gemini", "gemini-4-neon"),
            "worker": _role("gemini", "gemini-4-neon"), "control": _role("gemini", "gemini-4-neon"),
            "summary": _role("gemini", "gemini-helium"), "decision": _role("gemini", "gemini-decision-2"),
        }),
    ),
    Preset(
        "all_xai", "All xAI",
        "Everything but control and decisions on xAI. Not tested yet. Those two stay as they are: xAI cannot run control "
        "jobs in this version and has no decision model.",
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
            "voice": _OPENAI_VOICE, "vision": _role("openrouter", "anthropic/claude-sonnet-5.5"),
            "worker": _role("openrouter", "anthropic/claude-sonnet-5.5"),
            "control": _role("openrouter", "anthropic/claude-sonnet-5.5"),
            "summary": _role("openrouter", "anthropic/claude-haiku-5.5"), "decision": _role("openrouter", "typesafe/jev-1.14"),
        }),
    ),
    Preset(
        "on_this_mac", "All on this Mac",
        "Every model runs on this Mac and Jarvis refuses other connections. Answers, images and jobs: Qwen3.5-4B in the "
        "brain (about 3.3 GB of disk, 3 to 4 GB of memory). Every job asks first: small models start jobs you did not ask "
        "for. Download the models first. Not tested yet.",
        MappingProxyType({
            "voice": _role("local", _LOCAL_SPEECH[0], DEFAULT_VOICE), "talk": _role("local", LOCAL_LLM),
            "vision": _role("local", LOCAL_LLM), "worker": _role("local", LOCAL_LLM),
            "control": _role("local", _QWEN_VL_SMALL), "summary": _role("local", LOCAL_LLM),
            "decision": _role("local", LOCAL_DECISION),
        }),
        offline=True, approval="each",
    ),
)


# The models of this Mac that Settings lists for download, per list, default first (docs/offline-models.md,
# "The models we propose"; sizes are the files of each Hugging Face repo, read on 2026-12-21).
OfflineKind = Literal["speech", "voice", "llm", "decision"]
HF_QWEN35_4B, HF_SELFJEV = mlx_model.BASE[0], mlx_model.ADAPTER[0]
# The revisions the engine loads: a download fetches exactly these.
REVISIONS: Mapping[str, str] = MappingProxyType({**dict((mlx_model.BASE, mlx_model.ADAPTER)), **turn.REVISIONS})


@dataclass(frozen=True, slots=True)
class OfflineModel:
    kind: OfflineKind
    id: str  # speech: voice.model; voice: voice.voice; llm: a role's model
    label: str
    mb: int  # on disk; 0: nothing to download
    note: str  # one line of trade-offs
    repos: tuple[str, ...] = ()  # the Hugging Face repos it downloads
    ollama: bool = False  # downloaded with ollama pull
    extras: tuple[str, ...] = ()  # small repos that come with the download; the model counts as there without them


# One line of trade-offs per speech model of engines.SPEECH_MODELS and TTS_MODELS (their ids, labels, repos and
# sizes come from there).
_NOTES = {
    "qwen3-asr-0.6b": "Accurate, 30 languages and 22 Chinese dialects.",
    "parakeet-tdt-0.6b-v3": "Accurate and quick, 25 European languages.",
    "whisper-small": "Smallest, 99 languages; weak on single words.",
    "whisper-large-v3-turbo": "Accurate, 99 languages; slow without a recent Mac.",
    tts_mlx.QWEN3_TTS: "Natural, about 10 languages; can clone a voice.",
    tts_mlx.KOKORO: "Small and quick, 8 languages and 54 voices.",
    "say": "No download: the voices of say. Flatter than the others.",
}
OFFLINE_MODELS: tuple[OfflineModel, ...] = (
    *(OfflineModel("speech", m.id, m.label, m.size_mb, _NOTES[m.id], (m.repo,) if m.repo else (),
                   extras=tuple(turn.REVISIONS)) for m in SPEECH_MODELS),
    OfflineModel("speech", "apple-speech", "Apple speech", 0, "No download here: macOS keeps its own model, in the languages it offers."),
    OfflineModel("speech", "whisper-server", "Your whisper server", 0, "A whisper.cpp server you run on this Mac."),
    *(OfflineModel("voice", tts_mlx.DEFAULT_VOICES.get(m.id, "default"), m.label, m.size_mb, _NOTES[m.id], (m.repo,) if m.repo else ())
      for m in TTS_MODELS),
    OfflineModel("llm", LOCAL_LLM, "Qwen3.5-4B with SelfJev", 3291,
                 "Answers, images and decisions from one model in the brain; 3 to 4 GB of memory.", (HF_QWEN35_4B, HF_SELFJEV)),
    OfflineModel("decision", LOCAL_DECISION, "SelfJev-4B Vision", 230,
                 "Quick checks while Jarvis acts in apps: a 230 MB adapter on the Qwen3.5-4B above (downloaded too if missing).",
                 (HF_QWEN35_4B, HF_SELFJEV)),
    OfflineModel("llm", _QWEN_SMALL, "Qwen3 4B (Ollama)", 2500, "Quick text answers; no images.", ollama=True),
    OfflineModel("llm", _QWEN, "Qwen3 8B (Ollama)", 5200, "Better text answers, slower; no images.", ollama=True),
    OfflineModel("llm", _QWEN_VL_SMALL, "Qwen3-VL 4B (Ollama)", 3300, "Reads images.", ollama=True),
    OfflineModel("llm", _QWEN_VL, "Qwen3-VL 8B (Ollama)", 6100, "Reads images better; needs more memory.", ollama=True),
)
OFFLINE_BY_ID: Mapping[str, OfflineModel] = MappingProxyType({m.id: m for m in OFFLINE_MODELS})
DOWNLOAD_OFFLINE = "Offline mode is on, so Jarvis downloads nothing. Turn offline mode off to download this model."


def hf_cache() -> Path:
    """The Hugging Face hub cache, as huggingface_hub finds it: HF_HUB_CACHE, else HF_HOME/hub, else ~/.cache/huggingface/hub."""
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"]).expanduser()
    return Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface").expanduser() / "hub"


def _repo_dir(repo: str) -> Path:
    return hf_cache() / ("models--" + repo.replace("/", "--"))


def _unfinished(repo: str) -> Path:
    """A file that is there from the start of Jarvis's download of ``repo`` to its end: a stopped one leaves some
    files of the snapshot, which must not look like the whole model."""
    return _repo_dir(repo) / ".jarvis-unfinished"


def repo_downloaded(repo: str) -> bool:
    """Whether a snapshot of ``repo`` is in the cache (a folder with files under snapshots/; for a pinned repo,
    the folder of its revision)."""
    if _unfinished(repo).exists():
        return False
    snapshots = _repo_dir(repo) / "snapshots"
    try:
        return any(
            any(snapshot.iterdir()) for snapshot in snapshots.iterdir()
            if snapshot.is_dir() and snapshot.name in (REVISIONS.get(repo, snapshot.name),)
        )
    except OSError:
        return False


def _repo_bytes(repo: str) -> int:
    """Bytes in the cache for ``repo``, finished files and parts (.incomplete) alike."""
    try:
        return sum(f.stat().st_size for f in (_repo_dir(repo) / "blobs").iterdir() if f.is_file())
    except OSError:
        return 0


def download_command(entry: OfflineModel) -> str | None:
    """The command that downloads ``entry`` in Terminal, or None when there is nothing to download."""
    if entry.ollama:
        return f"ollama pull {entry.id}"
    return " && ".join(
        f"hf download {repo}" + (f" --revision {REVISIONS[repo]}" if repo in REVISIONS else "") for repo in entry.repos
    ) or None


def offline_state(entry: OfflineModel, server_models: Sequence[str]) -> str:
    """builtin (nothing to download), downloading, installed or missing."""
    if entry.id in _downloads:
        return "downloading"
    if entry.ollama:
        return "installed" if entry.id in server_models else "missing"
    if not entry.repos:
        return "builtin"
    return "installed" if all(repo_downloaded(repo) for repo in entry.repos) else "missing"


def _selectable(entry: OfflineModel) -> bool:
    """Whether settings accept this model now (a speech model once its engine knows it)."""
    if entry.kind == "speech":
        return entry.id in SPEECH_ENGINES
    if entry.kind == "voice":
        return entry.id in VOICES["local"]
    return True


def local_decision() -> dict[str, Any]:
    """What SelfJev on this Mac lacks, for the decision line of Settings: problem (the engine cannot load, so the
    heuristic answers; mlx_model's own sentence) or adapter false (it runs on the base model without SelfJev)."""
    try:
        problem = mlx_model.engine().problem()
    except Exception as exc:  # never silent: the reason is the line
        problem = f"its engine could not be checked ({type(exc).__name__})"
    out: dict[str, Any] = {"adapter": repo_downloaded(HF_SELFJEV)}
    if problem is not None:
        out["problem"] = settings_text(problem)
    return out


def settings_text(text: str, limit: int = 300) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _offline_models(server_models: Sequence[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in OFFLINE_MODELS:
        row: dict[str, Any] = {
            "kind": entry.kind, "id": entry.id, "label": entry.label, "size_mb": entry.mb, "note": entry.note,
            "default": entry.kind not in seen, "state": offline_state(entry, server_models), "selectable": _selectable(entry),
        }
        seen.add(entry.kind)
        command = download_command(entry)
        if command is not None:
            row["command"] = command
        if entry.id in _downloads:
            row["bytes"] = _downloads[entry.id]
        out.append(row)
    return out


# The downloads under way in this brain process: model id -> bytes so far. One per model at a time.
_downloads: dict[str, int] = {}
_download_tasks: dict[str, asyncio.Task[None]] = {}
Send = Callable[[dict[str, Any]], Awaitable[Any]]
OLLAMA_ADDRESS = ("127.0.0.1", 11434)


async def _hf_fetch(repo: str) -> None:
    """Download ``repo`` in a process of its own: it can be stopped at once, and it does not inherit the offline
    switch the speech engines set in the brain. A stopped download leaves its parts, which the next one goes on from."""
    env = {name: value for name, value in os.environ.items() if name != "HF_HUB_OFFLINE"}
    code = "import sys; from huggingface_hub import snapshot_download; snapshot_download(sys.argv[1], revision=sys.argv[2] or None)"
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", code, repo, REVISIONS.get(repo) or "", env=env,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, err = await proc.communicate()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode != 0:
        raise RuntimeError((err.decode(errors="replace").strip().splitlines() or [f"it ended with {proc.returncode}"])[-1])


async def _ollama_pull(model: str, progress: Callable[[int], None], address: tuple[str, int] = OLLAMA_ADDRESS) -> None:
    """Pull ``model`` through Ollama's API, which reports bytes per layer. Closing the connection stops the pull.
    ponytail: Ollama at its usual port, as ``ollama pull`` has it; take the address from the settings if someone moves it."""
    try:
        reader, writer = await asyncio.open_connection(*address)
    except OSError as exc:
        raise RuntimeError("Ollama is not running: open it, or get it from ollama.com") from exc
    try:
        body = json.dumps({"model": model}).encode()
        # HTTP/1.0: the answer is plain lines of JSON until the server closes, without chunks.
        writer.write(b"POST /api/pull HTTP/1.0\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        await writer.drain()
        while (await reader.readline()).strip():  # the status line and headers; an error is in the body too
            pass
        layers: dict[str, int] = {}
        status = ""
        while line := await reader.readline():
            event = json.loads(line)
            if "error" in event:
                raise RuntimeError(str(event["error"]))
            status = event.get("status", status)
            if "digest" in event:
                layers[event["digest"]] = event.get("completed", 0)
                progress(sum(layers.values()))
        if status != "success":
            raise RuntimeError("Ollama stopped before the model was complete")
    finally:
        writer.close()


async def start_download(
    model_id: str, send: Send, *, offline: bool, fetch: Callable[[str], Awaitable[None]] = _hf_fetch,
    pull: Callable[[str, Callable[[int], None]], Awaitable[None]] = _ollama_pull, every_s: float = 1.0,
) -> asyncio.Task[None] | None:
    """Start downloading ``model_id`` after the user's click and report it with model.progress messages.
    Refused, with one failed message, in offline mode, for an unknown id and for a model with nothing to
    download. A second click while it downloads starts nothing. None when nothing started."""
    entry = OFFLINE_BY_ID.get(model_id)
    refusal = (
        "Jarvis does not offer this model." if entry is None
        else DOWNLOAD_OFFLINE if offline
        else "There is nothing to download for this one." if not entry.ollama and not entry.repos
        else None
    )
    if refusal is not None:
        await send({"type": "model.progress", "id": model_id, "state": "failed", "message": refusal})
        return None
    assert entry is not None
    if model_id in _downloads:
        return None
    _downloads[model_id] = 0
    total = entry.mb * 1_000_000

    async def report(state: str, **extra: Any) -> None:
        try:
            await send({"type": "model.progress", "id": model_id, "state": state, "bytes": _downloads.get(model_id, 0),
                        "total_bytes": total, **extra})
        except Exception:  # the session that asked may be gone; the next settings message shows the state
            log.debug("model.progress not sent", exc_info=True)

    def count(done: int) -> None:
        _downloads[model_id] = done

    async def tick() -> None:
        while True:
            await asyncio.sleep(every_s)
            if not entry.ollama:
                count(sum(_repo_bytes(repo) for repo in entry.repos))
            await report("downloading")

    async def run() -> None:
        ticker = asyncio.create_task(tick())
        try:
            await report("downloading")
            if entry.ollama:
                await pull(model_id, count)
            else:
                for repo in (*entry.repos, *entry.extras):
                    if not repo_downloaded(repo):
                        _repo_dir(repo).mkdir(parents=True, exist_ok=True)
                        _unfinished(repo).touch()
                        await fetch(repo)
                        _unfinished(repo).unlink()
            ticker.cancel()
            count(total)
            log.info("downloaded %s", model_id)
            await report("done")
        except asyncio.CancelledError:
            ticker.cancel()
            log.info("download of %s cancelled", model_id)
            await report("cancelled")
            raise
        except Exception as exc:
            ticker.cancel()
            log.warning("download of %s failed: %s", model_id, exc)
            await report("failed", message=settings_text(f"The download failed: {exc}"))
        finally:
            _downloads.pop(model_id, None)
            _download_tasks.pop(model_id, None)

    task = asyncio.get_running_loop().create_task(run(), name=f"download-{model_id}")
    _download_tasks[model_id] = task
    return task


async def cancel_download(model_id: str, send: Send) -> None:
    """Stop the download of ``model_id`` (the user's Cancel click). The answer goes to who cancels too: the
    session that started the download may be gone."""
    task = _download_tasks.get(model_id)
    if task is not None:
        task.cancel()
        await asyncio.wait([task])
    await send({"type": "model.progress", "id": model_id, "state": "cancelled"})


def providers_for(role: str) -> tuple[Provider, ...]:
    """The providers a role can be set to (the voice: OpenAI, Google, xAI and this Mac only)."""
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}")
    return VOICE_PROVIDERS if role == "voice" else DECISION_PROVIDERS if role == "decision" else PROVIDERS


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
    call); a model on this Mac always (it costs nothing); a voice model when ``live_prices`` has it; any
    other model when the chat price table has it."""
    if provider in ("openrouter", "local"):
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
    found = not names or any(os.environ.get(name) for name in names)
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


@dataclass(frozen=True)
class LocalCatalog:
    """What the catalogue says about this Mac: the model server as last probed, the readiness of each
    speech-to-text engine, and the voices ``say`` lists."""

    status: ServerStatus
    speech: tuple[tuple[str, str | None], ...]  # (engine, reason it cannot run or None), every engine
    say_voices: tuple[str, ...]


_left_out_logged: set[float] = set()  # checked_at of each probe whose left-out ids were logged


def server_ids(status: ServerStatus) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The ids of the server's usable and refused models that Jarvis can name (MODEL_ID). The others are
    left out; their count is logged once per probe."""
    usable = tuple(model for model in status.models if MODEL_ID.fullmatch(model))
    refused = tuple(model for model in status.refused if MODEL_ID.fullmatch(model))
    left_out = len(status.models) + len(status.refused) - len(usable) - len(refused)
    if left_out and status.checked_at not in _left_out_logged:
        _left_out_logged.add(status.checked_at)
        log.info("local server at %s: left out %d model ids that Jarvis cannot use", status.url, left_out)
    return usable, refused


def _label(model: str) -> str:
    return model if len(model) <= MODEL_LABEL_CHARS else model[: MODEL_LABEL_CHARS - 1] + "…"


def _local_object(local: LocalCatalog, usable: Sequence[str], refused: Sequence[str]) -> dict[str, Any]:
    status = local.status
    speech: list[dict[str, Any]] = []
    for engine, reason in local.speech:
        speech.append({"engine": engine, "ready": reason is None, **({} if reason is None else {"reason": reason})})
    return {
        "server": {
            "url": status.url, "reachable": status.reachable, "kind": status.kind, "version": status.version,
            "models": list(usable), "refused": list(refused), "reason": status.reason,
        },
        "speech": speech,
    }


def catalog_message(
    *, voice_platform: str | None, xai_secret_source: str | None, live_prices: Mapping[str, LivePrice] = LIVE_PRICES,
    local: LocalCatalog,
) -> dict[str, Any]:
    """The ``catalog`` object of the ``settings`` message. A Gemini voice started on Vertex AI lists only the
    Live models of that platform, and the presets choose that platform's default. The roles on this Mac list
    the curated models and then every other model of the local server; ``local`` adds the server, the
    speech engines and the voices of ``say``."""
    choices: list[dict[str, Any]] = []
    for role in ROLES:
        for provider in providers_for(role):
            ready = readiness(role, provider, voice_platform=voice_platform, xai_secret_source=xai_secret_source)
            choice: dict[str, Any] = {
                "role": role, "provider": provider, "available": (role, provider) not in UNAVAILABLE,
                "other_model": not (role == "voice" and provider in ("gemini", "local")),
                "package_installed": ready.package_installed, "credential_found": ready.credential_found,
                "credential_hint": ready.credential_hint,
            }
            if (role, provider) in UNAVAILABLE:
                choice["reason"] = UNAVAILABLE[(role, provider)]  # type: ignore[index]
            if ready.package is not None:
                choice["package"] = ready.package
            if (role, provider) in CHOICE_NOTES:
                choice["note"] = CHOICE_NOTES[(role, provider)]  # type: ignore[index]
            choices.append(choice)
    usable, refused = server_ids(local.status)
    on_server = set(usable)
    models: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for entry in _listed_models(voice_platform):
        model: dict[str, Any] = {
            "role": entry.role, "provider": entry.provider, "id": entry.id, "label": entry.label,
            "default": (entry.role, entry.provider) not in seen, "tested": entry.tested,
            "priced": is_priced(entry.role, entry.provider, entry.id, live_prices),
        }
        seen.add((entry.role, entry.provider))
        hint = SERVER_HINT if entry.provider == "local" and entry.role != "voice" and entry.id in on_server else entry.hint
        if hint is not None:
            model["hint"] = hint
        if entry.tested_note is not None:
            model["tested_note"] = entry.tested_note
        models.append(model)
    for role in TEXT_ROLES:
        curated = set(_CURATED[role].get("local", ()))
        models.extend(
            {"role": role, "provider": "local", "id": model_id, "label": _label(model_id), "default": False,
             "tested": False, "priced": True, "hint": SERVER_HINT}
            for model_id in usable if model_id not in curated
        )
    voices = {provider: list(names) for provider, names in VOICES.items()}
    voices["local"] += [name for name in local.say_voices if name not in voices["local"]]
    return {
        "roles": [{"id": info.id, "label": info.label, "short": info.short} for info in ROLE_INFO.values()],
        "providers": [{"id": info.id, "label": info.label, "short": info.short} for info in PROVIDER_INFO.values()],
        "choices": choices,
        "models": models,
        "voices": [
            {"provider": provider, "id": voice, "default": index == 0}
            for provider, names in voices.items() for index, voice in enumerate(names)
        ],
        "presets": [
            {"id": preset.id, "label": preset.label, "note": preset.note,
             "roles": {role: _on_platform(role, fields, voice_platform) for role, fields in preset.roles.items()},
             "limits": {"offline": preset.offline}, **({"approval": preset.approval} if preset.approval else {})}
            for preset in PRESETS
        ],
        "control_apps": [{"id": bundle_id, "name": name} for bundle_id, name in DENIED_APPS.items()],
        "local": {**_local_object(local, usable, refused), "models": _offline_models(usable), "decision": local_decision()},
    }
