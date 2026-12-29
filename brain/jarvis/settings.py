"""The settings of the settings screen: their defaults, the file ``settings.json``, their checks, and the
start flags that fix some of them.

The values (``default_values`` shows their shape) are the provider and model of each role, the voice
name, the language, what Jarvis may touch (``access``) and the limits. They come, per field, from a
start flag when one was given, else from ``<state dir>/settings.json`` when it exists, else from the
defaults. The access fields form two groups: the folders (read and write folders, the network) and control
jobs (on or off, the mode, the extra apps). When any flag of a group is given, every field of that group
comes from the flags and the defaults, never from the file; the other group still comes from the file. A
field a flag sets is locked: the screen shows it read-only, and a flag value is never written to the file.

The file is written only by the brain, after a successful Apply (folder 0700, file 0600, written to a
temporary file and renamed). It holds model ids, voice names, paths, numbers and booleans, never a
secret. At start it is read without following a symbolic link, from a regular file of this user that no
one else can write, of at most 64 KiB, and every field is checked; any problem stops the brain with
one line that names the entry. A folder of the file that no longer exists is the one exception: it is
kept, listed as missing, and its access is off until it is back.

``validate`` is the one check of a whole values object, at start (flags and the whole file) and at
Apply. Text that looks like an API key is refused in every text field, and no message repeats it.
"""

from __future__ import annotations

import copy
import errno
import hashlib
import json
import math
import os
import re
import stat
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jarvis.control.dry_run import CONTROL_MODES, DEFAULT_CONTROL_MODE, MODE_NAMES, ControlMode
from jarvis.control.guards import DENIED_APPS
from jarvis.lifecycle.cost import DEFAULT_CAP_DAY_USD, DEFAULT_CAP_HOUR_USD, LIVE_PRICES, LivePrice
from jarvis.lifecycle.echo_guard import DEFAULT_ECHO_GUARD
from jarvis.live import gemini_codec
from jarvis.live.local_voice.engines import DEFAULT_STT_URL, SPEECH_ENGINES
from jarvis.live.local_voice.tts_say import LOCAL_VOICE_NAME
from jarvis.net_guard import check_local_url
from jarvis.providers import catalog
from jarvis.providers.catalog import MODEL_ID
from jarvis.providers.local_server import DEFAULT_LOCAL_URL, ServerStatus, cloud_sentence, is_cloud_id, where
from jarvis.session import STANDBY_AFTER_S
from jarvis.tools.mcp_client import Server
from jarvis.worker.approval import DEFAULT_APPROVAL, DEFAULT_PERMISSION_MODE, Approval, control_refusal
from jarvis.worker.policy import ReadPolicy, WritePolicy, _overlaps, write_protected

SETTINGS_FILE = "settings.json"
SETTINGS_VERSION = 2
MAX_FILE_BYTES = 65536
MAX_LIST = 32
MAX_PATH_CHARS = 4096
MAX_APP_CHARS = 255
SHORT_PATH_CHARS = 120
MESSAGE_MAX_CHARS = 300
DEFAULT_LANGUAGE = "en-US"
LIMITS_MAX = {"cap_hour_usd": 1000.0, "cap_day_usd": 10000.0, "standby_after_s": 86400.0}
URL_MAX_CHARS = 300
SPEECH_RATE_MIN, SPEECH_RATE_MAX = 90, 360  # words per minute of say -r; 0 is the system's rate
LOCAL = "local"
THIS_MAC = "this Mac"

VOICE_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")
LANGUAGE = re.compile(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8}){0,4}")
_KEY_PREFIXES = ("sk-", "sk-ant-", "xai-", "AIza")
_KEY_RUN = re.compile(r"[A-Za-z0-9_]{32,}")
_FIELD_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,30}")
GENERIC_KEY_ENV = "the key's environment variable"
KEY_MESSAGE = (
    "This looks like an API key. Keys are never entered here. Set {env} where Jarvis is started: in the "
    "terminal, or in the Keys section of the desktop app."
)
STALE_REVISION = "The settings changed since this page loaded them. Your edits are kept: check them and apply again."
STALE_FILE = "settings.json was changed outside Jarvis. Restart Jarvis to load it, then apply again."
_ADVICE_ENTRY = "Fix or remove that entry, or delete the file (Jarvis then starts with the defaults)."
_ADVICE_FILE = "Fix it, or delete the file (Jarvis then starts with the defaults)."
LOCAL_VOICE_WHAT = (
    "a voice name of this Mac (it starts with a letter or digit; then letters, digits, spaces and . _ ( ) ' -, at most 64), "
    "or qwen3-tts:<speaker> or kokoro:<voice>"
)
OFFLINE_ROLE = "offline mode allows only models on this Mac: choose On this Mac"
HELPER_IN_WRITE_ROOT = "the speech helper may not lie in a folder Jarvis can write: a write job could replace it"

ROLE_KEYS: Mapping[str, tuple[str, ...]] = {
    role: ("provider", "model", "voice") if role == "voice" else ("provider", "model") for role in catalog.ROLES
}
ACCESS_KEYS = ("read_roots", "write_roots", "worker_network", "control", "control_mode", "control_allow_apps")
LIMIT_KEYS = ("cap_hour_usd", "cap_day_usd", "standby_after_s", "wake_on_voice", "memory", "offline")
LOCAL_KEYS = ("server_url", "stt_url", "stt_model", "speech_helper", "speech_rate")
TOP_KEYS = ("roles", "language", "access", "limits", "local")
# Every field a flag can set, as a path into the values.
FIELDS: tuple[str, ...] = (
    *(f"roles.{role}.{key}" for role in catalog.ROLES for key in ROLE_KEYS[role]),
    "language",
    *(f"access.{key}" for key in ACCESS_KEYS),
    *(f"limits.{key}" for key in LIMIT_KEYS),
    *(f"local.{key}" for key in LOCAL_KEYS),
)

# Flags (option string, argparse dest) that set one field, in the order their locks are listed.
ROLE_PROVIDER_FLAGS = (
    ("vision", "--look-provider", "look_provider"), ("worker", "--worker-provider", "worker_provider"),
    ("control", "--control-provider", "control_provider"), ("summary", "--summary-provider", "summary_provider"),
    ("talk", "--talk-provider", "talk_provider"),
)
VALUE_FLAGS: tuple[tuple[str, str, str], ...] = (
    ("--model", "model", "roles.voice.model"),
    ("--voice", "voice", "roles.voice.voice"),
    ("--look-provider", "look_provider", "roles.vision.provider"),
    ("--look-model", "look_model", "roles.vision.model"),
    ("--worker-provider", "worker_provider", "roles.worker.provider"),
    ("--worker-model", "worker_model", "roles.worker.model"),
    ("--control-provider", "control_provider", "roles.control.provider"),
    ("--control-model", "control_model", "roles.control.model"),
    ("--summary-provider", "summary_provider", "roles.summary.provider"),
    ("--summary-model", "summary_model", "roles.summary.model"),
    ("--language", "language", "language"),
    ("--cap-hour-usd", "cap_hour_usd", "limits.cap_hour_usd"),
    ("--cap-day-usd", "cap_day_usd", "limits.cap_day_usd"),
    ("--standby-after-s", "standby_after_s", "limits.standby_after_s"),
    ("--no-wake-on-voice", "wake_on_voice", "limits.wake_on_voice"),
    ("--no-memory", "memory", "limits.memory"),
    ("--talk-provider", "talk_provider", "roles.talk.provider"),
    ("--talk-model", "talk_model", "roles.talk.model"),
    ("--local-url", "local_url", "local.server_url"),
    ("--stt-url", "stt_url", "local.stt_url"),
    ("--stt-model", "stt_model", "local.stt_model"),
    ("--speech-helper", "speech_helper", "local.speech_helper"),
    ("--speech-rate", "speech_rate", "local.speech_rate"),
    ("--offline", "offline", "limits.offline"),
)
# The flags that lock nothing under --voice-from-app.
APP_FLAGS = ("--backend", "--model", "--speech-helper", "--offline")
# The flags that tune one voice provider: each locks the voice provider.
VOICE_TUNING_FLAGS = (
    ("--turn-detection", "turn_detection"), ("--vad-silence-ms", "vad_silence_ms"), ("--vad-eagerness", "vad_eagerness"),
    ("--vad-threshold", "vad_threshold"), ("--noise-reduction", "noise_reduction"),
    ("--transcription-model", "transcription_model"), ("--gemini-platform", "gemini_platform"),
    ("--gemini-start-sensitivity", "gemini_start_sensitivity"), ("--gemini-end-sensitivity", "gemini_end_sensitivity"),
    ("--gemini-media-resolution", "gemini_media_resolution"), ("--xai-reasoning-effort", "xai_reasoning_effort"),
    ("--xai-secret-source", "xai_secret_source"),
)
# The two groups of access fields. A flag of one group fixes every field of its group and none of the other.
FOLDER_KEYS = ("read_roots", "write_roots", "worker_network")
CONTROL_KEYS = ("control", "control_mode", "control_allow_apps")
# The access flags of each group (option string, argparse dest, the access field it sets), in the order that
# picks the one named as the reason of the lock of a field of the group that no given flag sets.
# --allow-control and --no-control set the same field.
FOLDER_FLAGS = (
    ("--read-root", "read_roots", "read_roots"), ("--write-root", "write_roots", "write_roots"),
    ("--worker-network", "worker_network", "worker_network"),
)
CONTROL_FLAGS = (
    ("--allow-control", "allow_control", "control"), ("--no-control", "no_control", "control"),
    ("--control-mode", "control_mode", "control_mode"), ("--control-allow-app", "control_allow_apps", "control_allow_apps"),
)
ACCESS_GROUPS = ((FOLDER_KEYS, FOLDER_FLAGS), (CONTROL_KEYS, CONTROL_FLAGS))
# Where the folders and where control jobs come from: "settings.json", "defaults", or the start flags given.
AccessSource = tuple[str, str]


class SettingsFileError(Exception):
    """settings.json cannot be used; the message is the whole reason, naming the file and the entry."""


@dataclass(frozen=True, slots=True)
class FieldError:
    field: str  # a path into the values, such as access.write_roots[1]; "" for the whole object
    message: str  # never repeats text that looks like a key


@dataclass(frozen=True, slots=True, kw_only=True)
class StartOptions:
    """What Jarvis was started with that the settings screen never changes."""

    home: Path
    state_dir: Path
    audit_dir: Path
    web_root: Path
    port: int
    client_grace_s: float
    live_prices: Mapping[str, LivePrice]
    fake: bool  # --backend fake: the voice is the fake backend whatever the settings say
    fake_script: Path | None
    tool_paths: tuple[Path, ...]
    # --write-approval and --control-approval: whether write and control jobs ask for a click each time, once
    # per session, or never (worker.approval). They need the access they belong to in the settings in force.
    write_approval: Approval = DEFAULT_APPROVAL
    control_approval: Approval = DEFAULT_APPROVAL
    permission_mode: str = DEFAULT_PERMISSION_MODE
    # --echo-guard: how the mic is kept from passing on Jarvis's own voice while it speaks (lifecycle/echo_guard.py).
    echo_guard: str = DEFAULT_ECHO_GUARD
    # --control-loop: control jobs on the old screenshot loop instead of live control (config.Config.control_loop).
    control_loop: bool = False
    allow_browser: bool = False
    allow_macos: bool = False
    mcp_servers: tuple[Server, ...] = ()
    proactive: bool = False
    assistant: bool = False
    # --control-route and --control-fast-steps (config.Config.control_route, control_fast_steps).
    control_route: str = "auto"
    control_fast_steps: int = 8
    # The voice tuning flags, as given (None: not given).
    turn_detection: str | None = None
    vad_silence_ms: int | None = None
    vad_eagerness: str | None = None
    vad_threshold: float | None = None
    noise_reduction: str | None = None
    transcription_model: str | None = None
    gemini_platform: str | None = None
    gemini_start_sensitivity: str | None = None
    gemini_end_sensitivity: str | None = None
    gemini_media_resolution: str | None = None
    xai_reasoning_effort: str | None = None
    xai_secret_source: str | None = None

    @property
    def platform(self) -> gemini_codec.Platform:
        """The Google service of a Gemini voice."""
        return "vertex" if self.gemini_platform == "vertex" else "developer"


@dataclass(frozen=True, slots=True)
class Resolved:
    """The settings in force: ``values`` (normalised; a locked field holds its flag's value), the file's own
    values (None when there is no file), its revision (0: no file), the locks and the missing folders."""

    values: dict[str, Any]
    file_values: dict[str, Any] | None
    revision: int
    locks: tuple[dict[str, Any], ...]  # the settings.locked entries
    missing: tuple[str, ...]  # field paths of folders that no longer exist
    access_source: AccessSource  # where each access group comes from, for the start-up line


# Texts.


def looks_like_key(text: str) -> bool:
    """Whether ``text`` looks like an API key: a known key prefix, or a run of at least 32 letters, digits
    and underscores. The run rule does not apply to a path (text that starts with / or ~)."""
    if text.startswith(_KEY_PREFIXES):
        return True
    return not text.startswith(("/", "~")) and _KEY_RUN.search(text) is not None


def key_message(env: str = GENERIC_KEY_ENV) -> str:
    return KEY_MESSAGE.format(env=env)


def short_path(path: str) -> str:
    """``path`` cut to at most 120 characters, keeping its end after a leading ellipsis."""
    return path if len(path) <= SHORT_PATH_CHARS else "…" + path[-(SHORT_PATH_CHARS - 1):]


def display_path(path: Path) -> str:
    """``path`` with the home folder written as ~."""
    home = str(Path.home())
    text = str(path)
    if text == home or text.startswith(home + os.sep):
        return "~" + text[len(home):]
    return text


def cap_message(text: str, limit: int = MESSAGE_MAX_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _article(company: str) -> str:
    return f"an {company}" if company[0].lower() in "aeiox" else f"a {company}"


def _company(provider: str) -> str:
    return catalog.PROVIDER_INFO[provider].company  # type: ignore[index]


def _owner_message(model: str, owner: str, provider: str) -> str:
    """The error of a model id that belongs to another provider than the role's."""
    if provider == LOCAL:
        return f"{model} is {_article(_company(owner))} model; choose a model on this Mac"
    if owner == LOCAL:
        return f"{model} is a model for this Mac; choose {_article(_company(provider))} model"
    return f"{model} is {_article(_company(owner))} model; choose {_article(_company(provider))} model"


# Paths into the values.


_STEP = re.compile(r"([^.\[\]]+)|\[(\d+)\]")


def _steps(path: str) -> list[str | int]:
    return [name if name else int(index) for name, index in _STEP.findall(path)]


def get_field(values: Any, path: str) -> Any:
    """The value at ``path`` (such as access.read_roots[0]); KeyError, IndexError or TypeError when absent."""
    for step in _steps(path):
        values = values[step]
    return values


def set_field(values: dict[str, Any], path: str, value: Any) -> None:
    *parents, last = _steps(path)
    for step in parents:
        values = values[step]  # type: ignore[index]
    values[last] = value  # type: ignore[index]


def leaf_of(path: str) -> str:
    """The field of FIELDS that ``path`` is in (access.read_roots[2] -> access.read_roots), or ``path``."""
    for field in FIELDS:
        if path == field or path.startswith(field + "["):
            return field
    return path


def changed_fields(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """The fields of FIELDS whose values differ."""
    return [field for field in FIELDS if get_field(old, field) != get_field(new, field)]


def path_entries(values: Any) -> frozenset[str]:
    """Every folder of ``values`` (read and write roots), normalised; values not yet checked may hold anything."""
    try:
        lists = [values["access"][key] for key in ("read_roots", "write_roots")]
    except (KeyError, TypeError):
        return frozenset()
    return frozenset(
        _normal_path(path) for entries in lists if isinstance(entries, list) for path in entries if isinstance(path, str) and path
    )


# Defaults and the start flags.


def default_values(home: Path) -> dict[str, Any]:
    roles: dict[str, Any] = {
        role: dict(fields) for role, fields in catalog.HYBRID.items()
    }
    for role in catalog.CHAT_ROLES:
        roles[role] = {"provider": "anthropic", "model": catalog.default_model(role, "anthropic")}
    roles["decision"] = _default_decision(offline=False)
    return {
        "roles": roles,
        "language": DEFAULT_LANGUAGE,
        "access": {
            "read_roots": [os.path.realpath(home)], "write_roots": [], "worker_network": False, "control": False,
            "control_mode": DEFAULT_CONTROL_MODE, "control_allow_apps": [],
        },
        "limits": {
            "cap_hour_usd": DEFAULT_CAP_HOUR_USD, "cap_day_usd": DEFAULT_CAP_DAY_USD, "standby_after_s": STANDBY_AFTER_S,
            "wake_on_voice": True, "memory": True, "offline": False,
        },
        "local": _default_local(),
    }


def _default_talk() -> dict[str, str]:
    return {"provider": LOCAL, "model": catalog.default_model("talk", LOCAL)}


def _default_decision(*, offline: bool) -> dict[str, str]:
    """The decision model: gpt-6-luna on OpenAI, or SelfJev on this Mac in offline mode."""
    provider = LOCAL if offline else "openai"
    return {"provider": provider, "model": catalog.default_model("decision", provider)}


def add_decision(values: Any) -> Any:
    """Values saved before the decision role existed get it at its default (SelfJev when offline)."""
    if not (isinstance(values, dict) and isinstance(values.get("roles"), dict)) or "decision" in values["roles"]:
        return values
    added = copy.deepcopy(values)
    limits = added.get("limits")
    added["roles"]["decision"] = _default_decision(offline=isinstance(limits, dict) and limits.get("offline") is True)
    return added


def _default_local() -> dict[str, Any]:
    return {"server_url": DEFAULT_LOCAL_URL, "stt_url": DEFAULT_STT_URL, "stt_model": "", "speech_helper": "", "speech_rate": 0}


def migrate_v1(values: Any) -> Any:
    """The values of a version 1 file with the fields version 2 added, at their defaults: the talk model,
    offline mode and the settings of this Mac. Anything malformed is left as it is, for ``validate``."""
    if not (isinstance(values, dict) and isinstance(values.get("roles"), dict) and isinstance(values.get("limits"), dict)):
        return values
    migrated = copy.deepcopy(values)
    migrated["roles"].setdefault("talk", _default_talk())
    migrated["limits"].setdefault("offline", False)
    migrated.setdefault("local", _default_local())
    return migrated


def voice_default_model(provider: str, start: StartOptions) -> str:
    """The voice model a provider change selects: on Vertex AI, its own default Gemini model."""
    if provider == "gemini" and start.platform == "vertex":
        return gemini_codec.DEFAULT_VERTEX_MODEL
    return catalog.default_model("voice", provider)


def _given(args: Any, dest: str) -> bool:
    return getattr(args, dest) is not None


def _given_flags(args: Any, flags: Sequence[tuple[str, str, str]]) -> list[tuple[str, str]]:
    """(flag, field) for each flag of ``flags`` that was given, in their order."""
    return [(flag, field) for flag, dest, field in flags if _given(args, dest)]


def _access_flags(args: Any) -> dict[str, str]:
    """The flag behind each access field the start flags fix. A group is fixed when one of its flags is given;
    each of its fields is then named after the given flag that sets it, else the first given flag of the group.
    The fields of a group with no given flag are left out."""
    flags: dict[str, str] = {}
    for keys, group in ACCESS_GROUPS:
        given = _given_flags(args, group)
        if given:
            for key in keys:
                flags[key] = next((flag for flag, field in given if field == key), given[0][0])
    return flags


def flag_locks(args: Any) -> list[tuple[str, str]]:
    """(field, flag) for every field a start flag fixes; the first flag wins when two fix one field."""
    locks: dict[str, str] = {}
    if args.backend is not None:
        locks.setdefault("roles.voice.provider", "--backend")
        if args.backend == "fake":
            locks.setdefault("roles.voice.model", "--backend")
            locks.setdefault("roles.voice.voice", "--backend")
    for flag, dest, field in VALUE_FLAGS[:2]:
        if _given(args, dest):
            locks.setdefault(field, flag)
    for flag, dest in VOICE_TUNING_FLAGS:
        if _given(args, dest):
            locks.setdefault("roles.voice.provider", flag)
    for flag, dest, field in VALUE_FLAGS[2:]:
        if _given(args, dest):
            locks.setdefault(field, flag)
    for key, flag in _access_flags(args).items():
        locks.setdefault(f"access.{key}", flag)
    if args.voice_from_app and args.backend != "fake":
        return [(field, flag) for field, flag in locks.items() if flag not in APP_FLAGS]
    return list(locks.items())


def with_saved(locks: Iterable[tuple[str, str]], file_values: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """The settings.locked entries: each lock with ``saved``, the file's value of its field (when there is a file)."""
    entries = []
    for field, flag in locks:
        entry: dict[str, Any] = {"field": field, "flag": flag}
        if file_values is not None:
            entry["saved"] = copy.deepcopy(get_field(file_values, field))
        entries.append(entry)
    return entries


def locks_from_args(args: Any, file_values: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """The settings.locked entries of these start arguments, with the file's values as ``saved``."""
    return with_saved(flag_locks(args), file_values)


def apply_flags(args: Any, start: StartOptions, file_values: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, str]]:
    """The values with every start flag applied over the file (or the defaults when there is none), and the
    source of each field of FIELDS: its flag, "file" or "default". The source of an access field of a group with
    a given flag is the flag that sets that field, else the group's first given flag, so an error names the flag
    behind it.

    A provider flag that changes a role's provider also selects that provider's default model (and voice),
    unless a model flag gives one: the file's model belongs to the file's provider. A folder flag takes the
    read and write folders and the network choice from the flags and the defaults; a control flag takes control
    jobs, their mode and their extra apps from the flags and the defaults, so control jobs are on only with
    --allow-control. A flag of one group leaves the other group as the file (or the defaults) has it.
    """
    base = file_values if file_values is not None else default_values(start.home)
    values = copy.deepcopy(base)
    origin = "file" if file_values is not None else "default"
    sources = dict.fromkeys(FIELDS, origin)

    def set_provider(role: str, provider: str, flag: str) -> None:
        current = values["roles"][role]
        if current["provider"] != provider and (role, provider) not in catalog.UNAVAILABLE:
            current["model"] = voice_default_model(provider, start) if role == "voice" else catalog.default_model(role, provider)
            sources[f"roles.{role}.model"] = "default"
            if role == "voice":
                current["voice"] = catalog.default_voice(provider)
                sources["roles.voice.voice"] = "default"
        current["provider"] = provider
        sources[f"roles.{role}.provider"] = flag

    if args.backend is not None and args.backend != "fake":
        set_provider("voice", args.backend, "--backend")
    for role, flag, dest in ROLE_PROVIDER_FLAGS:
        if _given(args, dest):
            set_provider(role, getattr(args, dest), flag)
    for flag, dest, field in VALUE_FLAGS:
        if _given(args, dest) and not field.endswith(".provider"):
            set_field(values, field, getattr(args, dest))
            sources[field] = flag
    if values["limits"].get("offline") is True and sources.get("limits.offline") == "--offline":
        if file_values is None and not _given(args, "talk_provider") and not _given(args, "talk_model"):
            set_provider("talk", LOCAL, "--offline")
        set_provider("decision", LOCAL, "--offline")  # no flag of its own: offline means SelfJev on this Mac
    defaults = default_values(start.home)["access"]
    if _given_flags(args, FOLDER_FLAGS):
        values["access"].update(
            read_roots=_flag_paths(args.read_roots) if args.read_roots else defaults["read_roots"],
            write_roots=_flag_paths(args.write_roots or []),
            worker_network=bool(args.worker_network),
        )
    if _given_flags(args, CONTROL_FLAGS):
        values["access"].update(
            control=bool(args.allow_control),
            control_mode=args.control_mode or defaults["control_mode"],
            control_allow_apps=list(args.control_allow_apps or []),
        )
    for key, flag in _access_flags(args).items():
        sources[f"access.{key}"] = flag
    return values, sources


def _flag_paths(paths: Sequence[Path]) -> list[str]:
    """Folders given on the command line, made absolute (a relative one is read from the current folder); a
    folder given twice, also through a link, counts once."""
    folders: list[str] = []
    for path in paths:
        folder = os.path.abspath(os.path.expanduser(path))
        if os.path.realpath(folder) not in (os.path.realpath(seen) for seen in folders):
            folders.append(folder)
    return folders


def access_source(args: Any, file_values: Mapping[str, Any] | None) -> AccessSource:
    """Where the folders and where control jobs come from: the start flags of the group that were given, else
    settings.json, else the defaults."""
    stored = "settings.json" if file_values is not None else "defaults"

    def source(flags: Sequence[tuple[str, str, str]]) -> str:
        given = [flag for flag, _ in _given_flags(args, flags)]
        return f"start flags {' '.join(given)}" if given else stored

    return source(FOLDER_FLAGS), source(CONTROL_FLAGS)


def saved_access_source(source: AccessSource) -> AccessSource:
    """The access source once Apply has written settings.json: the defaults are the file's values now."""
    folders, control = source
    return ("settings.json" if folders == "defaults" else folders), ("settings.json" if control == "defaults" else control)


def access_line(source: AccessSource, access: Mapping[str, Any]) -> str:
    """The start-up line that names the access in force and, per group, where it comes from."""
    control = MODE_NAMES[access["control_mode"]] if access["control"] else "off"
    return (
        f"access: folders from {source[0]}: read {', '.join(access['read_roots'])}; "
        f"write {', '.join(access['write_roots']) or 'none'}; network {'on' if access['worker_network'] else 'off'}. "
        f"Control jobs from {source[1]}: {control}; apps {', '.join(access['control_allow_apps']) or 'none'}"
    )


def values_for_file(values: dict[str, Any], base: dict[str, Any], locks: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """What Apply writes to the file: ``values`` with each locked field kept at its ``base`` value (the file's,
    or the default). A role whose provider is locked to another provider than ``base``'s is kept whole, so
    a model is never saved under a provider it does not belong to."""
    saved = copy.deepcopy(values)
    for lock in locks:
        set_field(saved, lock["field"], copy.deepcopy(get_field(base, lock["field"])))
    for role in catalog.ROLES:
        if saved["roles"][role]["provider"] != values["roles"][role]["provider"]:
            saved["roles"][role] = copy.deepcopy(base["roles"][role])
    return saved


# Validation.


def _safe_name(key: Any) -> str:
    return key if isinstance(key, str) and _FIELD_NAME.fullmatch(key) and not looks_like_key(key) else "(unnamed)"


def _join(path: str, key: Any) -> str:
    return f"{path}.{_safe_name(key)}" if path else _safe_name(key)


class _Check:
    def __init__(self, start: StartOptions, kept_missing: frozenset[str], stored: bool) -> None:
        self.start = start
        self.kept_missing = kept_missing
        self.stored = stored
        self.errors: list[FieldError] = []
        self.missing: list[str] = []

    def error(self, field: str, message: str) -> None:
        self.errors.append(FieldError(field, cap_message(message)))

    def obj(self, value: Any, path: str, keys: Sequence[str]) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            self.error(path, "must be an object")
            return None
        for key in value:
            if key not in keys:
                self.error(_join(path, key), "unknown field")
        present = True
        for key in keys:
            if key not in value:
                self.error(_join(path, key), "this field is missing")
                present = False
        return value if present else None

    def text(self, value: Any, path: str, pattern: re.Pattern[str], what: str, env: str) -> str | None:
        if not isinstance(value, str):
            self.error(path, "must be text")
            return None
        if looks_like_key(value):
            self.error(path, key_message(env))
            return None
        if not pattern.fullmatch(value):
            self.error(path, f"is not {what}")
            return None
        return value

    def boolean(self, value: Any, path: str) -> bool | None:
        if not isinstance(value, bool):
            self.error(path, "must be true or false")
            return None
        return value

    def number(self, value: Any, path: str, maximum: float) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= maximum:
            self.error(path, f"must be a number from 0 to {maximum:g}")

    def items(self, value: Any, path: str, minimum: int) -> list[Any] | None:
        if not isinstance(value, list):
            self.error(path, "must be a list")
            return None
        if len(value) > MAX_LIST:
            self.error(path, f"must have at most {MAX_LIST} entries")
            return None
        if len(value) < minimum:
            self.error(path, "needs at least one folder")
            return None
        return value

    # The parts.

    def roles(self, value: Any) -> None:
        roles = self.obj(value, "roles", catalog.ROLES)
        if roles is None:
            return
        for role in catalog.ROLES:
            self.role(role, roles[role])

    def role(self, role: str, value: Any) -> None:
        path = f"roles.{role}"
        fields = self.obj(value, path, ROLE_KEYS[role])
        if fields is None:
            return
        allowed = catalog.providers_for(role)
        provider = fields["provider"]
        known = isinstance(provider, str) and provider in allowed
        if not known:
            self.error(f"{path}.provider", f"must be one of {', '.join(allowed)}")
        elif (role, provider) in catalog.UNAVAILABLE:
            self.error(f"{path}.provider", catalog.UNAVAILABLE[(role, provider)])  # type: ignore[index]
        env = catalog.PROVIDER_INFO[provider].credential_hint if known else GENERIC_KEY_ENV
        model = self.text(fields["model"], f"{path}.model", MODEL_ID, "a model id (letters, digits and . _ : / @ -, at most 128)", env)
        if model is not None and known:
            owners = catalog.owner_of_model(model)
            if owners and provider not in owners:
                owner = next(p for p in catalog.PROVIDERS if p in owners)
                self.error(f"{path}.model", _owner_message(model, owner, provider))
            elif role == "voice" and provider == "gemini":
                try:
                    gemini_codec.profile(model, self.start.platform)
                except ValueError as exc:
                    # A stored Live model of another Google platform is checked against the start's platform
                    # only when it is in force.
                    if not (self.stored and model in gemini_codec.MODELS):
                        self.error(f"{path}.model", str(exc))
            elif role == "voice" and provider == LOCAL and model not in SPEECH_ENGINES:
                self.error(f"{path}.model", f"must be one of {', '.join(SPEECH_ENGINES)}")
            elif provider == LOCAL and is_cloud_id(model):
                self.error(f"{path}.model", cloud_sentence(model))
        if role == "voice":
            if known and provider == LOCAL:
                # Any name say may list; whether this Mac has the voice is checked when the voice starts.
                self.text(fields["voice"], f"{path}.voice", LOCAL_VOICE_NAME, LOCAL_VOICE_WHAT, env)
                return
            voice = self.text(fields["voice"], f"{path}.voice", VOICE_NAME, "a voice name (letters, digits and . _ -, at most 64)", env)
            if voice is not None and known:
                owners = catalog.owner_of_voice(voice)
                if owners and provider not in owners:
                    owner = next(p for p in catalog.VOICE_PROVIDERS if p in owners)
                    kind = "a voice of this Mac" if owner == LOCAL else f"{_article(_company(owner))} voice"
                    self.error(f"{path}.voice", f"{voice} is {kind}; choose {_article(_company(provider))} voice")

    def access(self, value: Any) -> None:
        access = self.obj(value, "access", ACCESS_KEYS)
        if access is None:
            return
        self.folders(access["read_roots"], "access.read_roots", write=False)
        write_roots = self.folders(access["write_roots"], "access.write_roots", write=True)
        network = self.boolean(access["worker_network"], "access.worker_network")
        control = self.boolean(access["control"], "access.control")
        mode = access["control_mode"]
        known_mode = mode in CONTROL_MODES
        if not known_mode:
            self.error("access.control_mode", f"must be one of {', '.join(CONTROL_MODES)}")
        elif mode != DEFAULT_CONTROL_MODE and control is False:
            self.error("access.control_mode", f"{mode} needs control jobs to be allowed")
        apps = self.apps(access["control_allow_apps"])
        if apps and control is False:
            self.error("access.control_allow_apps", "apps can be allowed only with control jobs allowed")
        if write_roots is not None and not write_roots:
            if network:
                self.error("access.worker_network", "commands may use the internet only with a folder Jarvis may change")
            flags = [
                flag for flag, given in (
                    ("--tool-path", bool(self.start.tool_paths)),
                    (f"--write-approval {self.start.write_approval}", self.start.write_approval != DEFAULT_APPROVAL),
                )
                if given
            ]
            if flags and not self.stored:
                self.error("access.write_roots", f"needs a folder Jarvis may change: Jarvis was started with {' and '.join(flags)}")
        if not self.stored and known_mode:
            self.control_approval(control, mode)

    def control_approval(self, control: bool | None, mode: ControlMode) -> None:
        """The rules of --control-approval for the settings in force: it needs control jobs, and some modes
        refuse it (worker.approval.control_refusal)."""
        approval = self.start.control_approval
        if approval == DEFAULT_APPROVAL:
            return
        flag = f"Jarvis was started with --control-approval {approval}"
        if control is False:
            self.error("access.control", f"control jobs must be allowed: {flag}")
            return
        refusal = control_refusal(approval, mode)
        if refusal is not None:
            self.error("access.control_mode", f"{refusal}; {flag}")

    def folders(self, value: Any, path: str, *, write: bool) -> list[str] | None:
        entries = self.items(value, path, 0 if write else 1)
        if entries is None:
            return None
        accepted: list[Path] = []
        for index, entry in enumerate(entries):
            field = f"{path}[{index}]"
            if not isinstance(entry, str) or not 1 <= len(entry) <= MAX_PATH_CHARS:
                self.error(field, f"must be a folder path of 1 to {MAX_PATH_CHARS} characters")
                continue
            if looks_like_key(entry):
                self.error(field, key_message())
                continue
            expanded = os.path.expanduser(entry)
            if not os.path.isabs(expanded):
                self.error(field, f"{short_path(entry)} is not an absolute path")
                continue
            normal = os.path.realpath(expanded)
            if not os.path.lexists(expanded):
                if normal in self.kept_missing:
                    self.missing.append(field)
                else:
                    self.error(field, f"{short_path(entry)} does not exist")
                continue
            if normal in (str(root) for root in accepted):
                self.error(field, f"{short_path(entry)} is listed twice")
                continue
            try:
                if write:
                    protected = write_protected(self.start.state_dir)
                    WritePolicy([Path(expanded)], self.start.home, protected=protected)
                    WritePolicy([*accepted, Path(normal)], self.start.home, protected=protected)  # no two overlap
                else:
                    ReadPolicy([Path(expanded)], self.start.home)
            except ValueError as exc:
                shown = str(Path(expanded))
                self.error(field, str(exc).replace(shown, short_path(shown)).replace(normal, short_path(normal)))
                continue
            accepted.append(Path(normal))
        return entries

    def apps(self, value: Any) -> list[Any] | None:
        apps = self.items(value, "access.control_allow_apps", 0)
        if apps is None:
            return None
        seen: set[str] = set()
        for index, app in enumerate(apps):
            field = f"access.control_allow_apps[{index}]"
            if not isinstance(app, str) or not 1 <= len(app) <= MAX_APP_CHARS:
                self.error(field, f"must be an application id of 1 to {MAX_APP_CHARS} characters")
            elif looks_like_key(app):
                self.error(field, key_message())
            elif app not in DENIED_APPS:
                self.error(field, f"{app} is not on the control deny list")
            elif app in seen:
                self.error(field, f"{app} is listed twice")
            else:
                seen.add(app)
        return apps

    def limits(self, value: Any) -> None:
        limits = self.obj(value, "limits", LIMIT_KEYS)
        if limits is None:
            return
        for key, maximum in LIMITS_MAX.items():
            self.number(limits[key], f"limits.{key}", maximum)
        self.boolean(limits["wake_on_voice"], "limits.wake_on_voice")
        self.boolean(limits["memory"], "limits.memory")
        self.boolean(limits["offline"], "limits.offline")

    def local(self, value: Any) -> None:
        local = self.obj(value, "local", LOCAL_KEYS)
        if local is None:
            return
        for key in ("server_url", "stt_url"):
            self.local_url(local[key], f"local.{key}")
        stt_model = local["stt_model"]
        if not isinstance(stt_model, str):
            self.error("local.stt_model", "must be text")
        elif looks_like_key(stt_model):
            self.error("local.stt_model", key_message())
        elif stt_model and not (_absolute_path(stt_model) or MODEL_ID.fullmatch(stt_model)):
            self.error("local.stt_model", "must be a model id or an absolute folder path")
        helper = local["speech_helper"]
        if not isinstance(helper, str):
            self.error("local.speech_helper", "must be text")
        elif looks_like_key(helper):
            self.error("local.speech_helper", key_message())
        elif helper and not (helper.startswith("/") and _absolute_path(helper)):
            # The helper is run by its path as written: ~ is not expanded there.
            self.error("local.speech_helper", f"must be an absolute path of at most {MAX_PATH_CHARS} characters")
        rate = local["speech_rate"]
        if isinstance(rate, bool) or not isinstance(rate, int) or not (rate == 0 or SPEECH_RATE_MIN <= rate <= SPEECH_RATE_MAX):
            self.error("local.speech_rate", f"must be 0 (the system's rate) or {SPEECH_RATE_MIN} to {SPEECH_RATE_MAX} words per minute")

    def local_url(self, value: Any, path: str) -> None:
        if not isinstance(value, str) or not 1 <= len(value) <= URL_MAX_CHARS:
            self.error(path, f"must be an address of 1 to {URL_MAX_CHARS} characters")
        elif looks_like_key(value):
            self.error(path, key_message())
        else:
            try:
                check_local_url(value, resolve=False)
            except ValueError as exc:
                self.error(path, str(exc))

    def across(self, top: dict[str, Any]) -> None:
        """The rules between parts: offline mode, and the speech helper outside every write folder. Parts
        that are malformed were reported already and are skipped here."""
        roles, access, limits, local = top["roles"], top["access"], top["limits"], top["local"]
        access = access if isinstance(access, dict) else {}
        if isinstance(limits, dict) and limits.get("offline") is True:
            for role in catalog.ROLES:
                fields = roles.get(role) if isinstance(roles, dict) else None
                if (role == "voice" and self.start.fake) or not isinstance(fields, dict):
                    continue
                if fields.get("provider") != LOCAL:
                    self.error(f"roles.{role}.provider", OFFLINE_ROLE)
                    break
            if access.get("worker_network") is True:
                self.error("access.worker_network", "commands may not use the internet in offline mode")
        helper = local.get("speech_helper") if isinstance(local, dict) else None
        roots = access.get("write_roots")
        if isinstance(helper, str) and helper.startswith("/") and _absolute_path(helper) and isinstance(roots, list):
            folder = os.path.realpath(os.path.dirname(helper))
            if any(isinstance(root, str) and root and _overlaps(_normal_path(root), folder) for root in roots):
                self.error("local.speech_helper", HELPER_IN_WRITE_ROOT)


def validate(
    values: Any, start: StartOptions, *, kept_missing: frozenset[str] = frozenset(), stored: bool = False,
) -> tuple[list[FieldError], list[str]]:
    """The errors of a whole values object, and the field paths of its folders that no longer exist.

    A folder that does not exist is an error, unless its normalised path is in ``kept_missing``: then
    it is listed as missing. Unknown and missing fields are errors at every level. ``stored``: the values
    as settings.json holds them, apart from this start; the rules that depend only on start flags
    (--tool-path and --write-approval need a write folder, --control-approval needs control jobs in a mode
    that accepts it, the Gemini Live model's platform) are left to the values in force.
    """
    check = _Check(start, kept_missing, stored)
    top = check.obj(values, "", TOP_KEYS)
    if top is not None:
        check.roles(top["roles"])
        check.text(top["language"], "language", LANGUAGE, "a BCP-47 language tag such as en-US", GENERIC_KEY_ENV)
        check.access(top["access"])
        check.limits(top["limits"])
        check.local(top["local"])
        check.across(top)
    return check.errors, check.missing


def _normal_path(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


def _absolute_path(path: str) -> bool:
    """Whether ``path`` is an absolute path (``/`` or ``~`` first) of at most MAX_PATH_CHARS characters."""
    return path.startswith(("/", "~")) and len(path) <= MAX_PATH_CHARS and os.path.isabs(os.path.expanduser(path))


def normalize(values: dict[str, Any]) -> dict[str, Any]:
    """A valid values object in the form the brain keeps: folders absolute and resolved, numbers as floats."""
    normal = copy.deepcopy(values)
    access = normal["access"]
    for key in ("read_roots", "write_roots"):
        access[key] = [_normal_path(path) for path in access[key]]
    limits = normal["limits"]
    for key in LIMITS_MAX:
        limits[key] = float(limits[key])
    return normal


def missing_folders(values: Mapping[str, Any], missing: Iterable[str]) -> list[str]:
    """The folders at the ``missing`` field paths."""
    return [get_field(values, field) for field in missing]


# The confirmation lines.


def _priced(role: str, fields: Mapping[str, str], live_prices: Mapping[str, LivePrice]) -> bool:
    return catalog.is_priced(role, fields["provider"], fields["model"], live_prices)


def _voice_priced(values: Mapping[str, Any], live_prices: Mapping[str, LivePrice]) -> bool:
    """Whether the hour cap counts the voice: the voice model's price, or, with the voice on this Mac, the
    talk model's (a talk model with no price turns the hour cap off, as config_from does)."""
    roles = values["roles"]
    if roles["voice"]["provider"] == LOCAL:
        return _priced("talk", roles["talk"], live_prices)
    return _priced("voice", roles["voice"], live_prices)


# A new folder Jarvis may change, per --write-approval ({path}: the folder).
_WRITE_ROOT_ADDED: Mapping[Approval, str] = {
    "each": "Jarvis can change files and run commands in {path} after you click Allow.",
    "session": "Jarvis can change files and run commands in {path} after you click Allow, once for this session if you choose.",
    "never": "Jarvis can change files and run commands in {path} without asking you (it was started with --write-approval never).",
}
# What control jobs can do once they are allowed, per mode ({company} receives the screenshots).
_CONTROL_ON: Mapping[ControlMode, str] = {
    "dry-run": "Jarvis can see your whole screen during a control job. Screenshots go to {company}.",
    "background": (
        "Jarvis can see the window of one app and click and type in that app with its own cursor during a control job. "
        "Screenshots go to {company}."
    ),
    "drive": (
        "Jarvis can see your whole screen and use the mouse and keyboard of this Mac during a control job. "
        "Screenshots go to {company}."
    ),
}
# How control jobs in a mode are approved, per --control-approval; nothing to add for "each" (the default), and
# the pairs that worker.approval.control_refusal refuses never get this far.
_CONTROL_APPROVED: Mapping[tuple[Approval, ControlMode], str] = {
    ("session", "dry-run"): (
        "After you click Allow for this session once, later dry-run control jobs start without asking you "
        "(it was started with --control-approval session)."
    ),
    ("session", "background"): (
        "After you click Allow for this session in an app, later control jobs in that app start without asking you "
        "(it was started with --control-approval session)."
    ),
    ("session", "drive"): (
        "After you click Allow for this session once, later control jobs use the mouse and keyboard without asking you "
        "(it was started with --control-approval session)."
    ),
    ("never", "dry-run"): "Dry-run control jobs start without asking you (it was started with --control-approval never).",
}
# A control mode of more reach (CONTROL_MODES is in order of reach), from the mode before.
_CONTROL_WIDER: Mapping[tuple[ControlMode, ControlMode], str] = {
    ("dry-run", "background"): "Control jobs will really click and type in one app with Jarvis's own cursor, not only show what they would do.",
    ("dry-run", "drive"): "Control jobs will really click and type, not only show what they would do.",
    ("background", "drive"): (
        "Control jobs will use the mouse and keyboard of this Mac in any app, not only one app with Jarvis's own cursor."
    ),
}


_SCREENSHOTS_GO = " Screenshots go to {company}."  # the last sentence of each _CONTROL_ON text


def hears(values: Mapping[str, Any]) -> str:
    """Who receives what the user says: the voice's company; with the voice on this Mac, the talk model's
    company, or "this Mac" when the talk model runs here too."""
    voice, talk = values["roles"]["voice"]["provider"], values["roles"]["talk"]["provider"]
    if voice != LOCAL:
        return _company(voice)
    return THIS_MAC if talk == LOCAL else _company(talk)


def _summary_goes(company: str) -> str:
    return f"a short summary of each job's result goes to {company}"


def _local_reach(values: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Who still gets what a model on this Mac found, as (company, clause): the company that hears the user
    (a short summary of each job's result) and, with memory on, the summary model's company (the
    conversation, with the results in it)."""
    reach: list[tuple[str, str]] = []
    if hears(values) != THIS_MAC:
        reach.append((hears(values), _summary_goes(hears(values))))
    summary = values["roles"]["summary"]["provider"]
    if values["limits"]["memory"] and summary != LOCAL:
        reach.append((_company(summary), f"conversation summaries go to {_company(summary)}"))
    return reach


def _runs_helper(values: Mapping[str, Any]) -> bool:
    """Whether the voice of ``values`` runs the Apple speech helper."""
    voice = values["roles"]["voice"]
    return voice["provider"] == LOCAL and voice["model"] == "apple-speech"


def widening_lines(
    old: dict[str, Any], new: dict[str, Any], live_prices: Mapping[str, LivePrice] = LIVE_PRICES, *,
    write_approval: Approval = DEFAULT_APPROVAL, control_approval: Approval = DEFAULT_APPROVAL,
    auto_control: bool = False, auto_write: bool = False,
) -> list[str]:
    """The sentences the user must accept before ``new`` replaces ``old``: each widening of access, each new
    company that receives data, each cap raised or removed, each model that leaves the caps. Empty when
    the change only narrows. ``write_approval`` and ``control_approval``: the approval start flags, which
    the sentences of a new write folder and of control jobs turned on or of more reach name."""
    lines: list[str] = []
    to_openrouter = False

    def goes_to(company: str) -> str:
        nonlocal to_openrouter
        to_openrouter = to_openrouter or company == _company("openrouter")
        return company

    def company(values: Mapping[str, Any], role: str) -> str:
        return _company(values["roles"][role]["provider"])

    def on_mac(values: Mapping[str, Any], role: str) -> bool:
        return values["roles"][role]["provider"] == LOCAL

    def local_reach() -> str:
        """"" when what a model on this Mac finds stays here; else who still gets it."""
        return "; ".join(clause for receiver, clause in _local_reach(new) if goes_to(receiver))

    old_access, new_access = old["access"], new["access"]
    for path in new_access["write_roots"]:
        if path not in old_access["write_roots"]:
            if auto_write:
                lines.append(f"In Auto mode Jarvis can change files and run commands in {short_path(path)} without asking.")
            else:
                lines.append(_WRITE_ROOT_ADDED[write_approval].format(path=short_path(path)))
    for path in new_access["read_roots"]:
        if path not in old_access["read_roots"]:
            read = f"Jarvis can read files in {short_path(path)}."
            if not on_mac(new, "worker"):
                lines.append(f"{read} What it reads goes to {goes_to(company(new, 'worker'))}.")
            elif not (reach := local_reach()):
                lines.append(f"{read} What it reads stays on this Mac.")
            else:
                lines.append(f"{read} What it reads goes to a model on this Mac; {reach}.")
    memory_on = new["limits"]["memory"] and not old["limits"]["memory"]
    if on_mac(old, "voice") and not on_mac(new, "voice"):
        lines.append(f"Your voice, and the window, screen or camera images the voice takes, now go to {goes_to(company(new, 'voice'))}.")
    elif on_mac(new, "voice"):
        if hears(old) != hears(new) and hears(new) != THIS_MAC:
            lines.append(
                "What you say, what Jarvis remembers about you, and the answers of zoom and jobs now go to "
                f"{goes_to(hears(new))} as text instead of {hears(old)}."
            )
    elif company(old, "voice") != company(new, "voice"):
        lines.append(
            f"What you say, and the window, screen or camera images the voice takes, now go to {goes_to(company(new, 'voice'))} "
            f"instead of {company(old, 'voice')}."
        )
    # A move to a model on this Mac narrows: it gets no line.
    moves = (
        ("worker", "Files Jarvis reads in jobs now go to {new} instead of {old}.", True),
        ("vision", "Images of a shared window that you ask about now go to {new} instead of {old}.", True),
        ("summary", "Conversation summaries now go to {new} instead of {old}.", new["limits"]["memory"] and not memory_on),
    )
    for role, text, applies in moves:
        if applies and not on_mac(new, role) and company(old, role) != company(new, role):
            lines.append(text.format(new=goes_to(company(new, role)), old=company(old, role)))
    if memory_on and not on_mac(new, "summary"):
        lines.append(f"Conversation summaries go to {goes_to(company(new, 'summary'))}.")
    if new_access["worker_network"] and not old_access["worker_network"]:
        lines.append("Commands that Jarvis runs can use the internet.")
    control_company = company(new, "control")
    old_mode, new_mode = old_access["control_mode"], new_access["control_mode"]
    stays_on = new_access["control"] and old_access["control"]
    turned_on = new_access["control"] and not old_access["control"]
    wider = stays_on and CONTROL_MODES.index(new_mode) > CONTROL_MODES.index(old_mode)
    if turned_on and on_mac(new, "control"):
        seen = _CONTROL_ON[new_mode].removesuffix(_SCREENSHOTS_GO)
        if not (reach := local_reach()):
            lines.append(f"{seen} Screenshots stay on this Mac.")
        else:
            lines.append(f"{seen} Screenshots go to a model on this Mac; {reach}.")
    elif turned_on:
        lines.append(_CONTROL_ON[new_mode].format(company=goes_to(control_company)))
    if wider:
        lines.append(_CONTROL_WIDER[(old_mode, new_mode)])
    if (turned_on or wider) and auto_control:
        lines.append("Auto mode skips approval for all enabled app actions.")
    elif (turned_on or wider) and (control_approval, new_mode) in _CONTROL_APPROVED:
        lines.append(_CONTROL_APPROVED[(control_approval, new_mode)])
    if stays_on and not on_mac(new, "control") and company(old, "control") != control_company:
        lines.append(f"Screenshots of control jobs now go to {goes_to(control_company)} instead of {company(old, 'control')}.")
    for app in new_access["control_allow_apps"]:
        if app not in old_access["control_allow_apps"]:
            lines.append(f"Control jobs can use {DENIED_APPS[app]} ({app}).")
    helper = new["local"]["speech_helper"]
    if helper and _runs_helper(new) and not (_runs_helper(old) and old["local"]["speech_helper"] == helper):
        lines.append(f"Jarvis will run {short_path(helper)} and give it what you say.")
    if old["limits"]["offline"] and not new["limits"]["offline"]:
        lines.append("Offline mode goes off: Jarvis may connect to services outside this Mac again.")
    for key, window in (("cap_hour_usd", "per hour"), ("cap_day_usd", "per day")):
        before, after = old["limits"][key], new["limits"][key]
        if before > 0 and after == 0:
            lines.append(f"The spending cap {window} goes from ${before:.2f} to no limit.")
        elif before > 0 and after > before:
            lines.append(f"The spending cap {window} goes from ${before:.2f} to ${after:.2f}.")
    if new["limits"]["cap_hour_usd"] > 0 and _voice_priced(old, live_prices) and not _voice_priced(new, live_prices):
        kind, model = ("talk", new["roles"]["talk"]["model"]) if on_mac(new, "voice") else ("voice", new["roles"]["voice"]["model"])
        lines.append(f"The hourly spending cap is off while the {kind} model {model} has no price.")
    for role in (*catalog.CHAT_ROLES, *(("talk",) if on_mac(new, "voice") else ())):
        if (role == "summary" and not new["limits"]["memory"]) or (role == "control" and not new_access["control"]):
            continue
        before, after = old["roles"][role], new["roles"][role]
        if _priced(role, before, live_prices) and not _priced(role, after, live_prices):
            label = catalog.ROLE_INFO[role].label  # type: ignore[index]
            lines.append(f"Calls to {after['model']} ({label}) are not counted in the spending caps.")
    if to_openrouter:
        lines.append(catalog.OPENROUTER_PASS_ON)
    return lines


# What leaves this Mac.

_SERVER_NAMES = {"ollama": "Ollama", "lmstudio": "LM Studio"}
# Said with the voice's line when it leaves this Mac: what an entire-screen share never sends.
SHARED_SCREEN_LEAVES_OUT = (
    "When you share your whole screen, Jarvis's own windows and the apps control jobs never use (password managers, "
    "terminals, System Settings and others) are left out of the images, and no image is sent while one of them is in front."
)
CONTROL_APPS_SEND = "Control jobs can use other apps on this Mac, and those apps can send what Jarvis types into them."


def egress(values: Mapping[str, Any], *, fake: bool, server: ServerStatus | None) -> dict[str, Any]:
    """The ``egress`` object of the settings message: what leaves this Mac and to whom, in plain lines.
    ``fake``: the voice is the fake backend, which sends nothing; ``server``: the model server on this Mac as
    last probed (None: not probed). Jarvis checks addresses, not the programs behind them, and the lines
    say so."""
    roles, access, limits = values["roles"], values["access"], values["limits"]

    def on_mac(role: str) -> bool:
        return roles[role]["provider"] == LOCAL

    def company(role: str) -> str:
        return _company(roles[role]["provider"])

    lines: list[str] = []
    if not fake and not on_mac("voice"):
        images = (
            "the window, screen or camera images you share, the last screenshot of each control job, and the screenshots you "
            "ask Jarvis to take" if access["control"] and access["control_mode"] != "background"
            else "the window, screen or camera images you share, and the last screenshot of each control job" if access["control"]
            else "and the window, screen or camera images you share"
        )
        lines.append(f"What you say, what Jarvis remembers about you, the answers of zoom and jobs, {images} go to {company('voice')}.")
        lines.append(SHARED_SCREEN_LEAVES_OUT)
    elif not fake and not on_mac("talk"):
        lines.append(
            "What you say, what Jarvis remembers about you, and the answers of zoom and jobs go to "
            f"{company('talk')} as text; your voice stays on this Mac."
        )
    if not on_mac("vision"):
        lines.append(f"Images you ask Jarvis to look at closely go to {company('vision')}" + (", the last control job's screenshot among them." if access["control"] else "."))
    if not on_mac("worker"):
        lines.append(f"Files Jarvis reads in jobs go to {company('worker')}.")
    if access["control"] and not on_mac("control"):
        lines.append(f"Screenshots of control jobs go to {company('control')}.")
    if limits["memory"] and not on_mac("summary"):
        lines.append(f"Conversation summaries go to {company('summary')}.")
    if access["worker_network"]:
        lines.append("Commands of write jobs can use the internet and the programs on this Mac's loopback address.")
    # Jarvis sends nothing through other apps itself, but what it types into them, they can send on.
    apps = [CONTROL_APPS_SEND] if access["control"] and access["control_mode"] != "dry-run" else []
    if lines:
        return {"offline": limits["offline"], "nothing_leaves": False, "lines": [cap_message(line) for line in lines + apps]}
    return {
        "offline": limits["offline"], "nothing_leaves": True,
        "lines": _local_lines(values, fake=fake, server=server) + apps,
    }


def _local_lines(values: Mapping[str, Any], *, fake: bool, server: ServerStatus | None) -> list[str]:
    """The egress lines when nothing leaves this Mac: the programs on this Mac that Jarvis connects to."""
    roles, local = values["roles"], values["local"]
    voice = roles["voice"]
    voice_engine = None if fake or voice["provider"] != LOCAL else voice["model"]
    places: list[str] = []
    unknown: list[str] = []
    kind = None if server is None else server.kind
    if any(roles[role]["provider"] == LOCAL for role in catalog.TEXT_ROLES):
        chat = where(local["server_url"])
        places.append(f"{chat} ({_SERVER_NAMES.get(kind or '', 'a model server')})")
        if kind not in _SERVER_NAMES:
            unknown.append(chat)
    if voice_engine == "whisper-server":
        speech = where(local["stt_url"])
        places.append(f"{speech} (speech to text)")
        unknown.append(speech)
    if not places:
        return ["Jarvis connects to nothing outside this Mac."]
    helper = f"; and it runs the speech helper {short_path(local['speech_helper'])}" if voice_engine == "apple-speech" else ""
    lines = [
        f"Jarvis connects only to programs on this Mac: {', '.join(places)}{helper}.",
        "Jarvis cannot see whether those programs send anything on.",
        *(f"Jarvis cannot tell whether the program at {place} runs its model on this Mac." for place in unknown),
    ]
    if kind == "ollama":
        lines.append(
            "Jarvis refuses the Ollama cloud models it can see, but does not check Ollama's own cloud setting: "
            "set OLLAMA_NO_CLOUD=1."
        )
    return [cap_message(line) for line in lines]


# The file.


def settings_path(state_dir: Path) -> Path:
    return state_dir.expanduser() / SETTINGS_FILE


def _file_error(path: Path, reason: str) -> SettingsFileError:
    return SettingsFileError(f"the settings file {display_path(path)} is invalid: {reason}. {_ADVICE_FILE}")


def field_error_message(path: Path, error: FieldError, file_values: Any) -> str:
    """The start-up message for a field of the file that fails its check, naming the JSON entry."""
    entry = f"values.{error.field}" if error.field else "values"
    try:
        value = get_field(file_values, error.field) if error.field else None
    except (KeyError, IndexError, TypeError):
        value = None
    shown = ""
    if isinstance(value, str) and not looks_like_key(value):
        shown = f' ("{short_path(value)}")'
    elif isinstance(value, (bool, int, float)):
        shown = f" ({json.dumps(value)})"
    return f"the settings file {display_path(path)} is invalid: {entry}{shown}: {error.message.rstrip('.')}. {_ADVICE_ENTRY}"


def _open_file(path: Path) -> int | None:
    """An open descriptor of the file, without following a link and without waiting on a pipe; None when absent."""
    try:
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise _file_error(path, "it is a symbolic link") from None
        raise _file_error(path, f"it cannot be opened ({exc.strerror or type(exc).__name__})") from None


def _read_checked(fd: int, path: Path) -> bytes:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise _file_error(path, "it is not a regular file")
    if info.st_uid != os.getuid():
        raise _file_error(path, "it belongs to another user")
    if info.st_mode & 0o022:
        raise _file_error(path, "it is writable by other users")
    if info.st_size > MAX_FILE_BYTES:
        raise _file_error(path, "it is larger than 64 KiB")
    folder = os.stat(path.parent)
    if folder.st_uid != os.getuid():
        raise _file_error(path, f"the folder {display_path(path.parent)} belongs to another user")
    if folder.st_mode & 0o022:
        raise _file_error(path, f"the folder {display_path(path.parent)} is writable by other users")
    chunks: list[bytes] = []
    size = 0
    while size <= MAX_FILE_BYTES:
        chunk = os.read(fd, MAX_FILE_BYTES + 1 - size)
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    if size > MAX_FILE_BYTES:
        raise _file_error(path, "it is larger than 64 KiB")
    return b"".join(chunks)


def read_private_config(path: Path) -> bytes:
    fd = _open_file(path)
    if fd is None:
        raise FileNotFoundError(path)
    try:
        return _read_checked(fd, path)
    finally:
        os.close(fd)


def load_file(state_dir: Path) -> tuple[dict[str, Any] | None, int, str | None]:
    """The file's values (not yet checked: see ``validate``), its revision and the sha256 of its bytes;
    (None, 0, None) when there is no file. A version 1 file gets the fields of version 2 at their defaults
    (``migrate_v1``); it is written as version 2 at the next Apply. Raises SettingsFileError."""
    path = settings_path(state_dir)
    fd = _open_file(path)
    if fd is None:
        return None, 0, None
    try:
        data = _read_checked(fd, path)
    finally:
        os.close(fd)
    try:
        document = json.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise _file_error(path, "it is not UTF-8 text") from None
    except json.JSONDecodeError as exc:
        raise _file_error(path, f"it is not valid JSON (line {exc.lineno}, column {exc.colno})") from None
    if not isinstance(document, dict):
        raise _file_error(path, "it must hold one JSON object")
    for key in document:
        if key not in ("version", "revision", "values"):
            raise _file_error(path, f"{_safe_name(key)}: unknown field")
    for key in ("version", "revision", "values"):
        if key not in document:
            raise _file_error(path, f"{key}: this field is missing")
    version, revision = document["version"], document["revision"]
    if isinstance(version, bool) or version not in (1, SETTINGS_VERSION):
        raise _file_error(path, f"version: must be 1 or {SETTINGS_VERSION}")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise _file_error(path, "revision: must be a whole number of at least 0")
    values = add_decision(migrate_v1(document["values"]) if version == 1 else document["values"])
    return values, revision, hashlib.sha256(data).hexdigest()


def file_sha(state_dir: Path) -> str | None:
    """The sha256 of the file's bytes as they are now, or None when there is no file. Raises OSError."""
    path = settings_path(state_dir)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    digest = hashlib.sha256()
    try:
        while chunk := os.read(fd, 65536):
            digest.update(chunk)
    finally:
        os.close(fd)
    return digest.hexdigest()


def encode_file(values: dict[str, Any], revision: int) -> bytes:
    return (json.dumps({"version": SETTINGS_VERSION, "revision": revision, "values": values}, indent=2) + "\n").encode("utf-8")


def save_file(state_dir: Path, values: dict[str, Any], revision: int) -> str:
    """Replace the file at once (a private temporary file, then a rename); returns the sha256 of the bytes written."""
    folder = state_dir.expanduser()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)  # mkdir's mode is reduced by the umask and ignored for an existing folder
    data = encode_file(values, revision)
    temporary = folder / f".{SETTINGS_FILE}.{os.getpid()}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temporary, folder / SETTINGS_FILE)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return hashlib.sha256(data).hexdigest()
