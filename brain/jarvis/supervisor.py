"""The supervisor: it builds the brain's parts from the settings in force, and rebuilds the session in the
same process when the settings screen applies new settings.

Some parts live as long as the process and are kept across an Apply: the audit log, the cost meter
(``reconfigure`` keeps its totals, grants and a cap reached), the memory store, and the counter that
numbers jobs, so a job id and its undo snapshot never repeat. Everything else is built again: the voice
backend, the model of each role, the worker and its sandbox self-test, the control runner, the
instructions, the approval policy (so a permission given for this session ends at an Apply; an access
level the user took back stays taken back) and the Session.

An Apply (``check``, then ``apply``) closes the old session with 1012 while the server holds new
clients, builds the new one, saves settings.json, and hands the new session to the server. When the new
settings cannot start, the previous ones are built again and nothing is saved; when even those cannot
start, or the restart takes longer than RESTART_DEADLINE_S, ``fatal`` is set and the brain stops.

A provider problem never stops a build: the role is "unavailable" with a short reason, shown on the
screen, and the session runs without it.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib
import inspect
import itertools
import json
import logging
import secrets
import sys
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jarvis import net_guard, settings
from jarvis.claude_prices import Usage
from jarvis.config import LOCAL_END_SILENCE_MS, LOCAL_VOICE_PRICE, Config, ControlChoice, config_from, voice_instructions
from jarvis.control.dry_run import DryRunDriver
from jarvis.control.guards import ControlLimits, deny_list
from jarvis.control.live import LIVE_LIMITS, LiveModel, TwoPaths, loop_gate
from jarvis.control.pointer import VisionPointer
from jarvis.control.loop import ControlWorker, Gate
from jarvis.decide import Decider, make_decider
from jarvis.control.preflight import ControlStatus, preflight
from jarvis.tools.screenshot import Grabber
from jarvis.lifecycle.cost import CostMeter, unpriced_warning
from jarvis.live.base import LiveBackend
from jarvis.live.fake import FakeBackend, load_script
from jarvis.live.local_voice import engines, tts_say
from jarvis.live.local_voice.backend import LocalVoiceBackend
from jarvis.live.local_voice.base import OnText, TalkError, TalkModel, TalkReply
from jarvis.live.local_voice.engines import SpeechSetup
from jarvis.live.local_voice.turn import turn_models
from jarvis.live.local_voice.vad import VadSettings
from jarvis.live.openai_realtime import ProviderConnectError
from jarvis.memory import MemoryStore, SummaryModel
from jarvis.history import ChatStore
from jarvis.providers import catalog, local_server, registry
from jarvis.providers.local_chat import LOCAL_CONTROL_TIMEOUT_S, LOCAL_WORKER_TIMEOUT_S
from jarvis.providers.local_server import ServerStatus, model_problem, where
from jarvis.providers.openai_talk import NO_KEY as TALK_NO_KEY
from jarvis.providers.registry import RoleUnavailable
from jarvis.session import Session, SettingsCheck
from jarvis.settings import Resolved, StartOptions
from jarvis.wire import CloseCode
from jarvis.worker import undo
from jarvis.worker.agent import WRITE_MAX_TURNS, WRITE_WALL_CLOCK_S, AgentWorker, Limits, WorkerModel, WriteKit
from jarvis.worker.approval import DEFAULT_APPROVAL, ApprovalPolicy, ConsentAccess
from jarvis.worker.audit import AuditLog
from jarvis.worker.policy import ReadPolicy, WritePolicy, write_protected
from jarvis.worker.sandbox import prepare_write_access

if TYPE_CHECKING:
    from jarvis.server import BrainServer

log = logging.getLogger("jarvis")

RESTART_DEADLINE_S = 120.0
CLOSE_DEADLINE_S = 30.0
CONFIRM_TTL_S = 120.0
CONFIRMS_KEPT = 8
REASON_MAX_CHARS = 200
RESTART_REASON = "restarting with new settings"
APPLIED = "Applied. Jarvis restarted with the new settings."
NOT_APPLIED = "The new settings could not start ({reason}). Jarvis is back on the previous settings; nothing was saved."
XAI_KEY_MISSING = (
    "XAI_API_KEY is not set and no --xai-secret-source was given. Set XAI_API_KEY where Jarvis is started: in the "
    "terminal, or in the Keys section of the desktop app. Then restart Jarvis."
)
CONTROL_NOT_ALLOWED = "control jobs are not allowed"
MEMORY_OFF = "memory is off"
TALK_OFF = "used only when the voice is On this Mac"
NOT_PROBED = "Jarvis looks for a model server on this Mac when a role is On this Mac"
REPROBE_INTERVAL_S = 10.0  # while no model server answers and a role is on this Mac
SecretSource = Callable[[], Awaitable[str]]


# The parts of one build.


def load_secret_source(spec: str) -> SecretSource:
    """The user's async function named by ``module:function`` (--xai-secret-source). It returns a fresh
    xAI realtime client secret; how it finds the user's key is its own business, never the brain's."""
    module_name, colon, name = spec.partition(":")
    if not (module_name and colon and name):
        raise ValueError(f"--xai-secret-source must be module:function, got {spec!r}")
    source = getattr(importlib.import_module(module_name), name)
    if not inspect.iscoroutinefunction(source):
        raise TypeError(f"{spec} must be an async function that returns a client secret")
    return source


def _refusing_source(reason: str) -> SecretSource:
    """A secret source for a voice that cannot run: it never returns a secret."""

    async def refuse() -> str:
        raise ProviderConnectError(reason)

    return refuse


def xai_secret(config: Config) -> tuple[SecretSource, str | None]:
    """Where the xAI voice gets its realtime client secret, and why it cannot (None: it can).

    Without --xai-secret-source the brain mints the secret from XAI_API_KEY (providers/xai_secret.py).
    """
    spec = config.xai_secret_source
    if spec is None:
        source = importlib.import_module("jarvis.providers.xai_secret").mint_client_secret
        found = catalog.readiness("voice", "xai", voice_platform=None, xai_secret_source=None).credential_found
        return source, None if found else XAI_KEY_MISSING
    try:
        return load_secret_source(spec), None
    except Exception as exc:  # the user's module can raise anything while it is imported
        log.warning("the --xai-secret-source function %s cannot be used (%s)", spec, type(exc).__name__)
        why = "it is not an async function" if isinstance(exc, TypeError) else "it cannot be imported"
        reason = settings.cap_message(f"the --xai-secret-source function {spec} cannot be used: {why}")
        return _refusing_source(reason), reason


def backend_factory(config: Config, *, xai_source: SecretSource | None = None) -> Callable[[], LiveBackend]:
    """A factory for fresh backend instances (``xai_source``: the secret source of an xAI voice). A
    provider's adapter is imported only when it is selected. The local voice is built by ``voice_parts``."""
    if config.backend == "local":
        raise ValueError("the local voice needs the model server and the say voices: use voice_parts")
    if config.backend == "openai":
        from jarvis.live.openai_realtime import OpenAIRealtimeBackend

        turn_detection, transcription_model = config.turn_detection, config.transcription_model
        assert turn_detection is not None and transcription_model is not None  # Config checks this for openai
        noise_reduction = config.noise_reduction
        return lambda: OpenAIRealtimeBackend(
            turn_detection=turn_detection, transcription_model=transcription_model, noise_reduction=noise_reduction
        )
    if config.backend == "gemini":
        from jarvis.live.gemini_live import GeminiLiveBackend  # the google package is imported at connect

        model, platform, vad, resolution = config.model, config.gemini_platform, config.gemini_vad, config.gemini_media_resolution
        assert platform is not None and vad is not None  # Config checks this for gemini
        return lambda: GeminiLiveBackend(model=model, platform=platform, vad=vad, media_resolution=resolution)
    if config.backend == "xai":
        from jarvis.live.xai_realtime import XaiRealtimeBackend, XaiRealtimeTransport

        effort = config.xai_reasoning_effort
        if xai_source is None or effort is None:
            raise ValueError("an xai voice needs its secret source and reasoning effort")
        xai_transport = XaiRealtimeTransport.factory(xai_source)
        xai_transcription = config.transcription_model
        return lambda: XaiRealtimeBackend(xai_transport, transcription_model=xai_transcription, reasoning_effort=effort)
    if config.fake_script is not None:
        steps = load_script(config.fake_script)
        return lambda: FakeBackend(script=steps)
    return FakeBackend


def speech_setup(config: Config) -> SpeechSetup:
    """The speech engines of the local voice in ``config``."""
    return SpeechSetup(
        engine=config.model, stt_url=config.stt_url, stt_model=config.stt_model, helper=config.speech_helper,
        language=config.language, voice=config.voice, rate=config.speech_rate,
    )


def local_role(status: ServerStatus, model: str) -> tuple[str | None, str | None]:
    """For a role on this Mac: why ``model`` cannot run on the probed server (None: it can), and a note for
    its running entry when Jarvis cannot check the server."""
    problem = model_problem(status, model)
    if problem is not None:
        return problem, None
    if not status.reachable:
        return None, f"no local server answered at {where(status.url)} when Jarvis started; each call checks again"
    if status.kind != "ollama":
        return None, f"Jarvis cannot tell whether the server at {where(status.url)} runs this model on this Mac"
    return None, None


def talk_problem(config: Config, status: ServerStatus) -> str | None:
    """Why the talk model of ``config`` cannot answer here, or None."""
    provider, model = config.talk_provider, config.talk_model
    reason = registry.unavailable_reason("talk", provider)
    if reason is not None:
        return reason
    if provider == "openai" and not catalog.readiness("talk", provider, voice_platform=None, xai_secret_source=None).credential_found:
        return TALK_NO_KEY
    return local_role(status, model)[0] if provider == "local" else None


class _RefusingTalk:
    """The talk model of a local voice that cannot run: it never answers (the session refuses live.start)."""

    def __init__(self, provider: str, model: str, reason: str) -> None:
        self.provider = provider
        self.model = model
        self._reason = reason

    async def check(self) -> None:
        raise TalkError(self._reason)

    async def reply(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], on_text: OnText | None = None
    ) -> TalkReply:
        raise TalkError(self._reason)


def _local_voice(config: Config, status: ServerStatus, say_voices: Sequence[str]) -> tuple[Callable[[], LiveBackend], str | None]:
    setup = speech_setup(config)
    refusal = talk_problem(config, status)
    talk: TalkModel = (
        _RefusingTalk(config.talk_provider, config.talk_model, refusal) if refusal is not None
        else registry.talk_model(config.talk_provider, config.talk_model, local=status.server)
    )
    vad = VadSettings(end_silence_ms=config.vad_silence_ms or LOCAL_END_SILENCE_MS)

    def new_backend() -> LiveBackend:
        # The engines are cached for the process, so a wake reuses what is loaded.
        stt, tts = engines.speech_engines(setup)
        # A silence the user set (--vad-silence-ms) is kept as it is: no model shortens it.
        turn = turn_models if config.vad_silence_ms is None else None
        return LocalVoiceBackend(stt=stt, tts=tts, talk=talk, vad=vad, voice=setup.voice, language=setup.language, turn=turn)

    return new_backend, refusal or engines.readiness(setup, say_voices=say_voices)


def voice_parts(config: Config, *, status: ServerStatus, say_voices: Sequence[str]) -> tuple[Callable[[], LiveBackend], str | None]:
    """The voice backend factory, and why the voice cannot run here (None: it can). A voice that cannot run
    still gets a factory, for its audio rates and capabilities; the session refuses live.start. ``status``:
    the model server on this Mac; ``say_voices``: the voices ``say`` lists (both for the local voice)."""
    if config.backend == "local":
        return _local_voice(config, status, say_voices)
    if config.backend == "xai":
        source, reason = xai_secret(config)
        return backend_factory(config, xai_source=source), reason
    reason = None
    if config.backend != "fake":
        ready = catalog.readiness("voice", config.backend, voice_platform=config.gemini_platform, xai_secret_source=None)
        if not ready.package_installed and ready.package is not None:
            reason = f"the {catalog.pip_name(ready.package)} package is not installed: pip install {ready.package}"
    return backend_factory(config), reason


def write_kit(config: Config) -> tuple[WriteKit | None, str | None]:
    """Write access for the worker, or None with the reason it is off. Logs exactly one line with the write
    roots, the sandbox mechanism and the self-test result (see prepare_write_access). Blocking: the
    self-test runs sandboxed commands, about 3 s on macOS.

    Write access is on only when a write root is configured and the sandbox self-test passed; it
    never falls back to running commands without the sandbox.
    """
    try:
        access = prepare_write_access(list(config.write_roots), list(config.tool_paths), network=config.worker_network)
    except ValueError as exc:  # a write root or tool path vanished since it was checked
        log.warning("write access OFF: %s", exc)
        return None, str(exc)
    if access.sandbox is None:
        return None, access.reason
    policy = WritePolicy(list(config.write_roots), Path.home(), protected=protected_folders(config))
    return WriteKit(policy, access.sandbox, undo.UndoStore(config.state_dir)), None


def protected_folders(config: Config) -> list[Path]:
    """The folders no write root may overlap; the speech helper's folder too, so a job cannot replace it."""
    helper = [Path(config.speech_helper).parent] if config.speech_helper else []
    return [*write_protected(config.state_dir), *helper]


def _entry(role: str, state: str, provider: str | None = None, model: str | None = None, reason: str | None = None) -> dict[str, Any]:
    """One entry of settings.running."""
    entry: dict[str, Any] = {"role": role, "state": state}
    if provider is not None:
        entry["provider"] = provider
    if model is not None:
        entry["model"] = model
    if reason is not None:
        entry["reason"] = settings.cap_message(reason)
    return entry


def _control_choice(config: Config, control: ControlWorker | None, locks: Sequence[Mapping[str, Any]]) -> ControlChoice:
    """Who can let control jobs look inside apps: the settings screen, only other start flags, or nobody here."""
    if config.allow_control and control is None:
        return "unavailable"
    field = "access.control" if control is None else "access.control_mode"
    return "locked" if any(lock["field"] == field for lock in locks) else "settings"


def task_worker(
    config: Config, audit: AuditLog, missing_read: Sequence[str] = (), *, status: ServerStatus | None = None,
) -> tuple[AgentWorker | None, dict[str, Any]]:
    """The worker behind run_task and its settings.running entry; None with one clear log line when it
    cannot work here (the voice model is then not offered the task tools). ``missing_read``: the read
    folders of the settings that no longer exist; ``status``: the model server on this Mac, needed when the
    worker runs there. Blocking when write roots are configured (the sandbox self-test)."""
    provider, model_id = config.worker_provider, config.worker_model
    off = "; write access is off" if config.write_roots else ""
    if not config.read_roots:
        reason = f"none of the read folders exists: {', '.join(settings.short_path(path) for path in missing_read)}"
        log.warning("the worker is unavailable: %s; the voice model is not offered run_task, task_status or stop_task", reason)
        return None, _entry("worker", "unavailable", provider, model_id, reason)
    note = None
    limits: dict[str, Limits] = {}
    try:
        if provider == "local":
            if status is None:
                raise ValueError("a worker on this Mac needs the model server's status")
            problem, note = local_role(status, model_id)
            if problem is not None:
                raise RoleUnavailable(problem)
            limits = {
                "limits": Limits(call_timeout_s=LOCAL_WORKER_TIMEOUT_S),
                "write_limits": Limits(max_turns=WRITE_MAX_TURNS, wall_clock_s=WRITE_WALL_CLOCK_S, call_timeout_s=LOCAL_WORKER_TIMEOUT_S),
            }
        model = registry.worker_model(provider, model_id, local=None if status is None else status.server)
    except RoleUnavailable as exc:
        log.warning(
            "the worker is unavailable: %s; the voice model is not offered run_task, task_status or stop_task%s", exc.reason, off,
        )
        return None, _entry("worker", "unavailable", provider, model_id, exc.reason)
    policy = ReadPolicy(list(config.read_roots), Path.home())
    log.info("worker: %s model %s, readable roots %s", provider, model_id, ", ".join(str(root) for root in policy.roots))
    kit, write_off = write_kit(config)
    reasons = [note, None if write_off is None or not config.write_roots else f"write access is off: {write_off}"]
    reason = "; ".join(part for part in reasons if part) or None
    return AgentWorker(model, policy, audit, write=kit, **limits), _entry("worker", "ready", provider, model_id, reason)


def control_status(config: Config, *, worker: bool) -> ControlStatus:
    """Whether control jobs are offered: the control provider's own package and the preflight (fail closed);
    control jobs also need the worker."""
    if config.allow_control:
        if not worker:
            return ControlStatus(False, "control jobs need the worker, which is unavailable", config.control_mode)
        reason = registry.unavailable_reason("control", config.control_provider)
        if reason is not None:
            return ControlStatus(False, reason, config.control_mode)
    return preflight(enabled=config.allow_control, mode=config.control_mode)


def control_worker(config: Config, audit: AuditLog, model: WorkerModel, *, gate: Any = None) -> ControlWorker:
    """The runner of control jobs; build it only after control_status passed (it loads the Quartz framework).

    A dry run gets the read side of the real driver alone, wrapped in a DryRunDriver: nothing it holds
    can post an input event. Background mode gets a driver that posts only to the target app's process; drive
    mode one that posts to the app in front's process and borrows the real pointer only where it must.
    """
    # Imported here: the real drivers load macOS frameworks when they are built.
    from jarvis.control.macos import MacScreen
    from jarvis.control.macos_background import MacBackgroundDriver
    from jarvis.control.macos_watch import MacWatchDriver

    driver = {"dry-run": lambda: DryRunDriver(MacScreen()), "drive": MacWatchDriver, "background": MacBackgroundDriver}[config.control_mode]()
    if isinstance(model, LiveModel):
        limits = LIVE_LIMITS
    else:
        limits = ControlLimits(call_timeout_s=LOCAL_CONTROL_TIMEOUT_S) if config.control_provider == "local" else ControlLimits()
    return ControlWorker(model, driver, audit, denied=deny_list(config.control_allow_apps), limits=limits, gate=gate)


def _mac_elements() -> Any:
    from jarvis.control.elements import MacElements  # loads the macOS frameworks when built

    return MacElements()


def decision_entry(config: Config, decider: Any) -> dict[str, Any]:
    """The decision model's line in the status and Settings: "unavailable" with the reason when the heuristic stands in."""
    fallback = getattr(decider, "fallback", None)
    if fallback:
        return _entry("decision", "unavailable", config.decision_provider, config.decision_model, f"heuristic fallback: {fallback}")
    return _entry("decision", "ready", config.decision_provider, config.decision_model)


def live_control(config: Config) -> bool:
    """Whether drive and background control jobs are live (the voice acts itself) rather than the old loop."""
    return config.allow_control and config.control_mode in ("drive", "background") and not config.control_loop


def screen_grabber(control: ControlWorker | None, *, sees: bool) -> Grabber | None:
    """The capture of take_screenshot, or None where the tool is not offered. It is offered with control jobs
    that see the whole screen (drive or dry run), whose preflight checked that Screen Recording is granted and
    that the user allowed control jobs, and only to a voice model that takes images. Background mode
    promises one app's window alone, so it gets none."""
    if control is None or control.mode == "background" or not sees:
        return None
    from jarvis.control.macos_background import MacFrontScreen  # loads macOS frameworks when built

    return MacFrontScreen()


def failure_reason(exc: BaseException) -> str:
    """The text of an exception that may reach the page: a role's reason as it is, an OSError's strerror only
    (never a file name), otherwise the exception's type. Never text that looks like a key."""
    if isinstance(exc, RoleUnavailable):
        text = exc.reason
    elif isinstance(exc, OSError):
        text = exc.strerror or type(exc).__name__
    else:
        text = f"an unexpected error ({type(exc).__name__}); see the terminal where Jarvis runs"
    if settings.looks_like_key(text):
        text = settings.key_message()
    return text[:REASON_MAX_CHARS]


def _uses_local(config: Config) -> bool:
    """Whether a role of ``config`` runs on the model server of this Mac."""
    providers = [config.look_provider, config.worker_provider, config.control_provider, config.summary_provider]
    if config.backend == "local":
        providers.append(config.talk_provider)
    return "local" in providers


def _not_probed(url: str) -> ServerStatus:
    return ServerStatus(url, False, None, None, (), (), NOT_PROBED, time.monotonic())


def _server_name(status: ServerStatus) -> str:
    if status.kind == "ollama":
        return f"Ollama {status.version}" if status.version else "Ollama"
    return "LM Studio" if status.kind == "lmstudio" else "a server"


def _log_server(status: ServerStatus) -> None:
    if not status.reachable:
        log.info("no local server answers at %s: start Ollama or LM Studio if a role is On this Mac", where(status.url))
        return
    # Only ids Jarvis can name are written: a program on loopback could otherwise write lines into the log.
    usable, refused = catalog.server_ids(status)
    log.info("local server at %s: %s, %d models", status.url, _server_name(status), len(usable))
    if refused:
        log.info(
            "local server at %s: refused %d models that run outside this Mac: %s; set OLLAMA_NO_CLOUD=1 to hide them",
            status.url, len(refused), ", ".join(refused),
        )


def _local_voice_line(config: Config) -> str:
    """The start-up line of the local voice: its engines, its talk model and its voice."""
    if config.model == "whisper-server":
        detail = where(config.stt_url)
    elif config.model == "apple-speech":
        detail = config.speech_helper or "no helper"
    else:
        detail = config.stt_model or engines.MLX_DEFAULT_MODELS[config.model]
    rate = f"{config.speech_rate} words per minute" if config.speech_rate else "the system rate"
    return (
        f"local voice: speech-to-text {config.model} ({detail}), talk {config.talk_provider} {config.talk_model}, "
        f"voice say {config.voice} at {rate}"
    )


def _warn_approvals(config: Config) -> None:
    """A warning for each kind of job that starts without a click while a talk model on this Mac starts jobs."""
    if config.backend != "local" or config.talk_provider != "local":
        return
    if config.permission_mode == "auto":
        log.warning("Auto mode lets the local talk model act without asking, including on misheard requests")
        return
    for access, approval in (("write", config.write_approval), ("control", config.control_approval)):
        if approval != DEFAULT_APPROVAL:
            log.warning(
                "the talk model runs on this Mac and %s jobs start without your click (--%s-approval %s): a small model "
                "can start jobs you did not ask for", access, access, approval,
            )


@dataclass(frozen=True, slots=True)
class _Pending:
    """Settings that passed ``check``: the values in force after the restart, what the file gets, and the record."""

    values: dict[str, Any]
    to_save: dict[str, Any]
    missing: tuple[str, ...]
    changed: tuple[str, ...]
    widening: tuple[str, ...]


def _digest(base_revision: int, values: Any) -> str:
    return hashlib.sha256(json.dumps([base_revision, values], sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


class Supervisor:
    """Owns the brain's parts for the whole process and rebuilds the session when settings are applied."""

    def __init__(
        self, *, start: StartOptions, resolved: Resolved, file_sha: str | None, audit: AuditLog, meter: CostMeter,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._start = start
        self._resolved = resolved
        self._file_sha = file_sha
        self._audit = audit
        self._meter = meter
        self._decider: Any = None  # the decision model of live control, built with the control runner
        self._decision_entry: dict[str, Any] | None = None  # its line in settings.running
        self._clock = clock
        self.job_numbers: Iterator[int] = itertools.count(1)
        self.fatal = asyncio.Event()
        self.fatal_reason: str | None = None
        self._server: BrainServer | None = None
        self._memory: MemoryStore | None = None
        self._approvals: ApprovalPolicy | None = None  # the policy of the last build: its revokes carry over
        self._running: list[dict[str, Any]] = []
        self._last_apply: dict[str, Any] | None = None
        self._confirms: OrderedDict[str, tuple[str, float]] = OrderedDict()
        self._restarting = False
        self._restart_task: asyncio.Task[None] | None = None
        self._unswapped: Session | None = None  # built by a restart and not yet handed to the server
        self._status: ServerStatus | None = None  # the model server on this Mac; None: not probed
        self._reprobe_task: asyncio.Task[None] | None = None
        self._say_voices: tuple[str, ...] | None = None  # None: not listed yet

    # Building.

    async def build(self, resolved: Resolved, *, capped: bool = False, halted: bool = False) -> Session:
        """A Session for ``resolved``. A provider problem makes its role unavailable; raises only on a bug or
        an OSError (the memory store, the undo store)."""
        start = self._start
        config = config_from(start, resolved)
        # First of all: in offline mode no part below may reach another computer.
        net_guard.set_offline(config.offline)
        if config.offline:
            net_guard.assert_offline_ready()
        status = await self._probe(config)
        say_voices = await self._voices(config)
        built: list[Session] = []

        def on_look_usage(model: str, usage: Usage) -> None:
            # look_closely runs only once the session below serves a client.
            built[0].charge_claude("vision", model, usage)

        new_backend, voice_reason = voice_parts(config, status=status, say_voices=say_voices)
        await engines.retain(speech_setup(config) if config.backend == "local" else None)
        sees = new_backend().caps.video != "none"
        running = [
            _entry("voice", "ready", config.backend, config.model) if voice_reason is None
            else _entry("voice", "unavailable", config.backend, config.model, voice_reason)
        ]
        if voice_reason is not None:
            log.warning("the voice is unavailable: %s", voice_reason)
        if config.backend == "local":
            log.info("%s", _local_voice_line(config))
        vision = None
        note = None
        try:
            if config.look_provider == "local":
                problem, note = local_role(status, config.look_model)
                if problem is not None:
                    raise RoleUnavailable(problem)
            vision = registry.vision_client(config.look_provider, config.look_model, on_usage=on_look_usage, local=status.server)
            running.append(_entry("vision", "ready", config.look_provider, config.look_model, note))
            log.info("look_closely: %s model %s", config.look_provider, config.look_model)
        except RoleUnavailable as exc:
            log.warning("look_closely is unavailable: %s; the voice model is not offered the tool", exc.reason)
            running.append(_entry("vision", "unavailable", config.look_provider, config.look_model, exc.reason))
        missing_read = [
            path for field, path in zip(resolved.missing, settings.missing_folders(resolved.values, resolved.missing))
            if field.startswith("access.read_roots")
        ]
        worker, worker_entry = await asyncio.to_thread(task_worker, config, self._audit, missing_read, status=status)
        running.append(worker_entry)
        self._decision_entry = None
        # The callbacks run only once this session is serving a job. Bind them to this build so a
        # later Apply cannot change the policy of a job still shutting down.
        async def confirm_step(note: str, front: str | None) -> bool:
            return await session.confirm_control_step(note, front)

        elements = None

        def gate_for(decider: Decider) -> Gate:
            nonlocal elements
            elements = _mac_elements()
            return loop_gate(decider, automatic=lambda: approvals.automatic("control"), confirm=confirm_step, elements=elements)

        control, control_entry = self._control(config, worker, status, gate_for)
        running.append(control_entry)
        if self._decision_entry is not None:
            running.append(self._decision_entry)
        memory, summary_model, summary_entry = self._memory_parts(config, status)
        running.append(summary_entry)
        running.append(self._talk_entry(config, status))
        _warn_approvals(config)
        self._reconfigure_meter(config, vision=vision is not None, worker=worker is not None,
                                control=control is not None, summary=summary_model is not None)
        grabber = screen_grabber(control, sees=sees)
        live = control is not None and isinstance(control.model, LiveModel)
        approvals = self._approval_policy(config, write=worker is not None and worker.write_scope is not None, control=control is not None)
        session = Session(
            allow_macos=config.allow_macos and sys.platform == "darwin" and not config.offline,
            mcp_servers=config.mcp_servers if not config.offline else (),
            browser_downloads=config.state_dir / "downloads" if config.allow_browser and not config.offline else None,
            schedule_dir=config.state_dir if config.proactive else None,
            assistant=config.assistant, assistant_roots=config.read_roots if worker else (),
            backend_factory=new_backend,
            provider=config.backend,
            model=config.model,
            voice=config.voice,
            language=config.language,
            instructions=voice_instructions(
                look_closely=vision is not None, tasks=worker is not None,
                write=worker is not None and worker.write_scope is not None,
                control=control is not None, control_dry_run=control is not None and control.dry_run,
                control_background=control is not None and control.mode == "background",
                memory=memory is not None, camera=sees, sees_screen=sees,
                control_choice=_control_choice(config, control, resolved.locks),
                spoken_text=config.backend == "local", screenshot=grabber is not None,
                control_live=control is not None and isinstance(control.model, LiveModel),
                control_escalates=isinstance(control, TwoPaths) and control.loop is not None,
                auto_control=approvals.automatic("control"), auto_write=approvals.automatic("write"),
            ),
            client_grace_s=config.client_grace_s,
            vision=vision,
            worker=worker,
            control=control,
            standby_after_s=config.standby_after_s,
            wake_on_voice=config.wake_on_voice,
            echo_guard=config.echo_guard,
            memory=memory,
            history=ChatStore(config.state_dir),
            summary_model=summary_model,
            meter=self._meter,
            settings=self,
            control_company=catalog.PROVIDER_INFO[config.control_provider].company,  # type: ignore[index]
            job_numbers=self.job_numbers,
            capped=capped,
            halted=halted,
            voice_unavailable=voice_reason,
            approvals=approvals,
            grabber=grabber,
            denied_apps=deny_list(config.control_allow_apps),
            decider=self._decider if live else None,
            ambient_decider=(
                make_decider(f"{config.decision_provider}:{config.decision_model}")
                if config.proactive and memory and not config.offline and sys.platform == "darwin" else None
            ),
            elements=elements if elements is not None or not live else _mac_elements(),
            pointer=VisionPointer(vision) if live and vision is not None else None,
            control_route=config.control_route,
            fast_steps=config.control_fast_steps,
        )
        built.append(session)
        self._running = running
        return session

    async def _probe(self, config: Config) -> ServerStatus:
        """The model server on this Mac, probed when a role uses it (else a status that says it was not
        probed). While it does not answer, a task probes again every REPROBE_INTERVAL_S until it does."""
        self._cancel_reprobe()
        if not _uses_local(config):
            self._status = None
            return _not_probed(config.local_url)
        status = await local_server.probe(config.local_url)
        self._status = status
        _log_server(status)
        if not status.reachable:
            self._reprobe_task = asyncio.get_running_loop().create_task(self._reprobe(config.local_url), name="local-server-probe")
        return status

    async def _reprobe(self, url: str) -> None:
        while True:
            await asyncio.sleep(REPROBE_INTERVAL_S)
            status = await local_server.probe(url)
            if status.reachable:
                self._status = status
                log.info("local server at %s answers now: %s, %d models", where(url), _server_name(status), len(status.models))
                return

    def _cancel_reprobe(self) -> asyncio.Task[None] | None:
        task, self._reprobe_task = self._reprobe_task, None
        if task is not None:
            task.cancel()
        return task

    async def _voices(self, config: Config) -> tuple[str, ...]:
        """The voices ``say`` lists, read once per process when the voice is first on this Mac."""
        if config.backend == "local" and self._say_voices is None:
            self._say_voices = await tts_say.list_say_voices(tts_say.SAY_PROGRAM)
        return self._say_voices or ()

    def _talk_entry(self, config: Config, status: ServerStatus) -> dict[str, Any]:
        provider, model = config.talk_provider, config.talk_model
        if config.backend != "local":
            return _entry("talk", "off", reason=TALK_OFF)
        problem = talk_problem(config, status)
        if problem is not None:
            return _entry("talk", "unavailable", provider, model, problem)
        return _entry("talk", "ready", provider, model, local_role(status, model)[1] if provider == "local" else None)

    def _approval_policy(self, config: Config, *, write: bool, control: bool) -> ApprovalPolicy:
        """New with every build, so a permission given for this session ends with it, also at an Apply. The
        access levels taken back before stay taken back until the brain stops. The setting of a start flag
        applies only while its jobs can run here: without them nothing starts, so the policy says each."""
        previous = self._approvals
        automatic: list[ConsentAccess] = []
        if config.permission_mode == "auto":
            if write:
                automatic.append("write")
            if control:
                automatic.append("control")
        self._approvals = ApprovalPolicy(
            config.write_approval if write else DEFAULT_APPROVAL, config.control_approval if control else DEFAULT_APPROVAL,
            control_mode=config.control_mode, revoked=() if previous is None else previous.revoked, automatic=automatic,
        )
        return self._approvals

    def _control(
        self, config: Config, worker: AgentWorker | None, server: ServerStatus, gate_for: Callable[[Decider], Gate],
    ) -> tuple[Any, dict[str, Any]]:
        status = control_status(config, worker=worker is not None)
        log.info(status.log_line())
        provider, model_id = config.control_provider, config.control_model
        if not config.allow_control:
            return None, _entry("control", "off", reason=CONTROL_NOT_ALLOWED)
        if not status.on:
            return None, _entry("control", "unavailable", provider, model_id, status.reason)
        assert worker is not None  # control_status refuses control without the worker
        if live_control(config):
            # The voice model is the live job's model. The control model runs the full control jobs the voice or the
            # routing hands long requests to; without it the voice does every request itself.
            self._decider = decider = make_decider(f"{config.decision_provider}:{config.decision_model}")
            self._decision_entry = decision_entry(config, decider)
            problem, _ = local_role(server, model_id) if provider == "local" else (None, None)
            loop = None
            if problem is None:
                try:
                    loop = control_worker(config, self._audit, registry.control_model(provider, model_id, local=server.server), gate=gate_for(decider))
                except RoleUnavailable as exc:
                    problem = exc.reason
            full = f"full control jobs on {provider} {model_id}" if loop is not None else f"no full control jobs ({problem})"
            log.info("live control: the voice acts in apps itself; decisions by %s; %s", decider.name, full)
            note = f"live: the voice acts itself, {decider.name} decides; {full}"
            paths = TwoPaths(control_worker(config, self._audit, LiveModel()), loop)
            return paths, _entry("control", "ready", config.decision_provider, config.decision_model, note)
        problem, note = local_role(server, model_id) if provider == "local" else (None, None)
        if problem is not None:
            log.warning("control jobs are unavailable: %s", problem)
            return None, _entry("control", "unavailable", provider, model_id, problem)
        model = registry.control_model(provider, model_id, local=server.server)
        gate = None if config.control_mode == "dry-run" else gate_for(make_decider(f"{config.decision_provider}:{config.decision_model}"))
        return control_worker(config, self._audit, model, gate=gate), _entry("control", "ready", provider, model_id, note)

    def _memory_parts(self, config: Config, server: ServerStatus) -> tuple[MemoryStore | None, SummaryModel | None, dict[str, Any]]:
        if not config.memory:
            log.info("memory is off: nothing is remembered, read or added to the instructions")
            return None, None, _entry("summary", "off", reason=MEMORY_OFF)
        if self._memory is None:
            self._memory = MemoryStore(config.state_dir)  # one store for the process: MemoryStoreError stops the brain
        store = self._memory
        provider, model_id = config.summary_provider, config.summary_model
        note = None
        try:
            if provider == "local":
                problem, note = local_role(server, model_id)
                if problem is not None:
                    raise RoleUnavailable(problem)
            summary = registry.summary_model(provider, model_id, local=server.server)
        except RoleUnavailable as exc:
            log.warning("session summaries are off: %s; facts are still remembered", exc.reason)
            return store, None, _entry("summary", "unavailable", provider, model_id, exc.reason)
        log.info("memory: %d facts and %d summaries in %s; summaries by %s %s", len(store.facts()), len(store.summaries()), store.folder, provider, model_id)
        return store, summary, _entry("summary", "ready", provider, model_id, note)

    def _reconfigure_meter(self, config: Config, *, vision: bool, worker: bool, control: bool, summary: bool) -> None:
        """The meter gets the voice model and the caps of this build, with one line about unpriced models. The
        local voice is priced by its talk model (config_from), so its line names that model."""
        in_use = [
            model for provider, model, on in (
                (config.look_provider, config.look_model, vision), (config.worker_provider, config.worker_model, worker),
                (config.control_provider, config.control_model, control), (config.summary_provider, config.summary_model, summary),
            )
            # OpenRouter reports the cost of each call; a model on this Mac costs nothing.
            if on and provider not in ("openrouter", "local")
        ]
        local_voice = config.backend == "local"
        if local_voice and config.model not in config.live_prices:
            log.warning("cost meter: the talk model %s has no price: its cost is not counted and the hour cap is off", config.talk_model)
        # The local voice's own line is above, so its live model counts as priced here.
        prices = {**config.live_prices, config.model: LOCAL_VOICE_PRICE} if local_voice else config.live_prices
        warning = unpriced_warning(config.model, prices, in_use)
        if warning is not None:
            log.warning("cost meter: %s", warning)
        log.info("cost caps: hour $%g, day $%g (0 means no cap)", config.cap_hour_usd, config.cap_day_usd)
        self._meter.reconfigure(
            config.model, config.live_prices.get(config.model), cap_hour_usd=config.cap_hour_usd, cap_day_usd=config.cap_day_usd,
        )

    def attach(self, server: BrainServer) -> None:
        self._server = server

    async def stop(self) -> None:
        """Cancel a pending restart and wait for it (it closes a session it built and did not hand over)."""
        task = self._restart_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        probe = self._cancel_reprobe()
        if probe is not None:
            await asyncio.gather(probe, return_exceptions=True)

    # The settings port of the Session.

    @property
    def restarting(self) -> bool:
        return self._restarting

    def message(self) -> dict[str, Any]:
        """The "settings" message."""
        resolved, start = self._resolved, self._start
        message: dict[str, Any] = {
            "type": "settings",
            "revision": resolved.revision,
            "file": settings.display_path(settings.settings_path(start.state_dir)),
            "values": copy.deepcopy(resolved.values),
            "locked": copy.deepcopy(list(resolved.locks)),
            "catalog": catalog.catalog_message(
                voice_platform=start.gemini_platform, xai_secret_source=start.xai_secret_source, live_prices=start.live_prices,
                local=self._local_catalog(),
            ),
            "running": self._running_now(),
            "missing": list(resolved.missing),
            "egress": settings.egress(resolved.values, fake=start.fake, server=self._status),
        }
        if self._last_apply is not None:
            message["last_apply"] = dict(self._last_apply)
        return message

    def _running_now(self) -> list[dict[str, Any]]:
        """settings.running, with the decision line brought up to date: the decider may have fallen back to the
        heuristic since it was built (Guarded keeps the newest reason)."""
        running = copy.deepcopy(self._running)
        fallback = getattr(self._decider, "fallback", None)
        for entry in running:
            if entry["role"] == "decision" and fallback and entry["state"] == "ready":
                entry["state"], entry["reason"] = "unavailable", settings.cap_message(f"heuristic fallback: {fallback}")
        return running

    def _local_catalog(self) -> catalog.LocalCatalog:
        """This Mac in the catalogue: the server as last probed, each speech engine's readiness for the settings
        in force (a voice not on this Mac is checked as whisper-server with the system voice) and say's voices."""
        values = self._resolved.values
        voice, local = values["roles"]["voice"], values["local"]
        on_mac = voice["provider"] == "local"
        setup = SpeechSetup(
            engine=voice["model"] if on_mac else engines.SPEECH_ENGINES[0], stt_url=local["stt_url"],
            stt_model=local["stt_model"], helper=local["speech_helper"], language=values["language"],
            voice=voice["voice"] if on_mac else tts_say.DEFAULT_VOICE, rate=local["speech_rate"],
        )
        status = self._status or _not_probed(local["server_url"])
        return catalog.LocalCatalog(status, engines.engine_readiness(setup), self._say_voices or ())

    def check(
        self, values: Any, base_revision: int, *, confirmed: bool, confirm_id: str | None, extra_lines: tuple[str, ...],
    ) -> SettingsCheck:
        """The answer to a settings.apply: errors, stale, unchanged, a confirmation to ask, or ready (``pending``)."""
        resolved, start = self._resolved, self._start
        kept = frozenset(settings.missing_folders(resolved.values, resolved.missing))
        errors, missing = settings.validate(values, start, kept_missing=kept)
        if errors:
            return SettingsCheck(errors=tuple((error.field, error.message) for error in errors))
        normal = settings.normalize(values)
        locked = tuple(
            (lock["field"], f"set at start by {lock['flag']}; restart Jarvis without it to change this here")
            for lock in resolved.locks
            if settings.get_field(normal, lock["field"]) != settings.get_field(resolved.values, lock["field"])
        )
        if locked:
            return SettingsCheck(errors=locked)
        base = resolved.file_values if resolved.file_values is not None else settings.default_values(start.home)
        to_save = settings.values_for_file(normal, base, resolved.locks)
        unsaveable = self._unsaveable(to_save)
        if unsaveable:
            return SettingsCheck(errors=unsaveable)
        if len(settings.encode_file(to_save, resolved.revision + 1)) > settings.MAX_FILE_BYTES:
            return SettingsCheck(errors=(("", "these settings are too large to save (over 64 KiB)"),))
        if base_revision != resolved.revision:
            return SettingsCheck(stale_reason=settings.STALE_REVISION)
        try:
            on_disk = settings.file_sha(start.state_dir)
        except OSError as exc:
            log.warning("settings.json cannot be read to check it (%s)", exc.strerror or type(exc).__name__)
            return SettingsCheck(stale_reason=settings.STALE_FILE)
        if on_disk != self._file_sha:
            return SettingsCheck(stale_reason=settings.STALE_FILE)
        if normal == resolved.values:
            return SettingsCheck(unchanged=True)
        # An access level the user took back asks for every job after the restart too, whatever its start flag says.
        revoked = frozenset() if self._approvals is None else self._approvals.revoked
        widening = settings.widening_lines(
            resolved.values, normal, start.live_prices,
            write_approval=DEFAULT_APPROVAL if "write" in revoked else start.write_approval,
            control_approval=DEFAULT_APPROVAL if "control" in revoked else start.control_approval,
            auto_write=start.permission_mode == "auto" and "write" not in revoked,
            auto_control=start.permission_mode == "auto" and "control" not in revoked,
        )
        lines = (*widening, *extra_lines)
        digest = _digest(base_revision, values)
        if lines and not self._take_confirm(confirmed, confirm_id, digest):
            return SettingsCheck(confirm_lines=lines, confirm_id=self._new_confirm(digest))
        return SettingsCheck(pending=_Pending(
            values=normal, to_save=to_save, missing=tuple(missing),
            changed=tuple(settings.changed_fields(resolved.values, normal)), widening=tuple(widening),
        ))

    def _unsaveable(self, to_save: dict[str, Any]) -> tuple[tuple[str, str], ...]:
        """Errors when the file Apply would write could not be loaded at the next start. That happens when a
        start flag locks a role's model or voice and the role's provider changes: the file keeps its own
        model or voice, which may not belong to the new provider. The error goes on the provider."""
        errors, _ = settings.validate(to_save, self._start, kept_missing=settings.path_entries(to_save), stored=True)
        out: dict[str, str] = {}
        for error in errors:
            role = error.field.split(".")[1] if error.field.startswith("roles.") else None
            lock = next((lock for lock in self._resolved.locks if role is not None and lock["field"].startswith(f"roles.{role}.")), None)
            if lock is None:
                out.setdefault(error.field, error.message)
            else:
                out.setdefault(f"roles.{role}.provider", f"set at start by {lock['flag']}; restart Jarvis without it to change this here")
        return tuple(out.items())

    def _take_confirm(self, confirmed: bool, confirm_id: str | None, digest: str) -> bool:
        """Whether this is the user's yes to a confirmation of exactly these values; a match is used up."""
        now = self._clock()
        for entry_id, (_, expires) in list(self._confirms.items()):
            if expires <= now:
                del self._confirms[entry_id]
        if not confirmed or confirm_id is None:
            return False
        entry = self._confirms.get(confirm_id)
        if entry is None or entry[0] != digest:
            return False
        del self._confirms[confirm_id]
        return True

    def _new_confirm(self, digest: str) -> str:
        confirm_id = "c-" + secrets.token_hex(6)
        self._confirms[confirm_id] = (digest, self._clock() + CONFIRM_TTL_S)
        while len(self._confirms) > CONFIRMS_KEPT:
            self._confirms.popitem(last=False)
        return confirm_id

    def apply(self, check: SettingsCheck) -> None:
        """Start the restart with the settings of a ready ``check``. Synchronous: new clients are held at once."""
        if self._restarting:
            raise RuntimeError("a restart with new settings is already pending")
        if self._server is None or not isinstance(check.pending, _Pending):
            raise RuntimeError("apply needs the server and a check that passed")
        self._restarting = True
        self._server.hold()
        self._restart_task = asyncio.get_running_loop().create_task(self._restart(check.pending), name="settings-restart")

    # The restart.

    async def _restart(self, pending: _Pending) -> None:
        server = self._server
        assert server is not None  # apply() checked it
        try:
            async with asyncio.timeout(RESTART_DEADLINE_S):
                session = await self._rebuild(server.session, pending)
            server.swap_session(session)
            self._unswapped = None
            self._restarting = False
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # the deadline included: the brain cannot serve any more
            log.error("the brain could not restart: %s", type(exc).__name__, exc_info=exc)
            self.fatal_reason = (
                f"the restart took longer than {RESTART_DEADLINE_S:g} s" if isinstance(exc, TimeoutError) else failure_reason(exc)
            )
            self._restarting = False
            self.fatal.set()
        finally:
            await self._close_unswapped()

    async def _rebuild(self, old: Session, pending: _Pending) -> Session:
        halted = old.halted
        if pending.values["limits"]["offline"]:
            # Before the old session closes, so its cloud calls still running fail at once.
            net_guard.set_offline(True)
        try:
            await asyncio.wait_for(asyncio.shield(old.close(code=CloseCode.SERVICE_RESTART, reason=RESTART_REASON)), CLOSE_DEADLINE_S)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("the old session did not close cleanly; the restart goes on")
        # Read after the close: its last billed seconds and its summary can reach a cap.
        capped = old.capped or bool(self._meter.capped)
        previous = self._resolved
        new = Resolved(
            values=pending.values, file_values=pending.to_save, revision=previous.revision + 1,
            locks=tuple(settings.with_saved(((lock["field"], lock["flag"]) for lock in previous.locks), pending.to_save)),
            missing=pending.missing,
            access_source=settings.saved_access_source(previous.access_source),
        )
        try:
            session = await self._build_unswapped(new, capped=capped, halted=halted)
            sha = settings.save_file(self._start.state_dir, pending.to_save, new.revision)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("the new settings could not start; the previous settings are built again")
            await self._close_unswapped()
            self._last_apply = {"ok": False, "revision": previous.revision, "message": NOT_APPLIED.format(reason=failure_reason(exc))}
            return await self._build_unswapped(previous, capped=capped, halted=halted)
        self._file_sha = sha
        self._resolved = new
        self._last_apply = {"ok": True, "revision": new.revision, "message": APPLIED}
        log.info("settings revision %d applied: changed %s", new.revision, ", ".join(pending.changed))
        try:
            self._audit.settings_applied(new.revision, list(pending.changed), list(pending.widening))
        except OSError as exc:
            log.error("the audit log could not record the applied settings (%s)", exc.strerror or type(exc).__name__)
        return session

    async def _build_unswapped(self, resolved: Resolved, *, capped: bool, halted: bool) -> Session:
        session = await self.build(resolved, capped=capped, halted=halted)
        self._unswapped = session
        return session

    async def _close_unswapped(self) -> None:
        session, self._unswapped = self._unswapped, None
        if session is None:
            return
        try:
            await session.close()
        except Exception:
            log.exception("a session built for the restart failed to close")
