"""Command line: ``python -m jarvis serve --port N --backend fake|openai|gemini|xai [...]`` and ``python -m jarvis undo``."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import os
import secrets
import signal
import sys
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from jarvis.claude_prices import Usage
from jarvis.config import Config, config_from_args, voice_instructions
from jarvis.control.dry_run import DryRunDriver
from jarvis.control.guards import deny_list
from jarvis.control.loop import ControlWorker, claude_control_model
from jarvis.control.preflight import ControlStatus, preflight
from jarvis.lifecycle.cost import CostError, CostMeter, unpriced_warning
from jarvis.live.base import LiveBackend
from jarvis.live.fake import FakeBackend, load_script
from jarvis.memory import ClaudeSummaryModel, MemoryStore, MemoryStoreError
from jarvis.session import Session
from jarvis.state_lock import StateDirBusy, lock_state_dir
from jarvis.tools.look import ClaudeVision, anthropic_installed
from jarvis.worker import undo
from jarvis.worker.agent import (
    AgentWorker,
    ClaudeWorkerModel,
    WriteKit,
    worker_installed,
)
from jarvis.worker.approval import ApprovalPolicy
from jarvis.worker.audit import AuditLog
from jarvis.worker.policy import ReadPolicy, WritePolicy, write_protected
from jarvis.worker.sandbox import prepare_write_access

log = logging.getLogger("jarvis")


def load_secret_source(spec: str) -> Callable[[], Awaitable[str]]:
    """The user's async function named by ``module:function`` (--xai-secret-source). It returns a fresh
    xAI realtime client secret; how it finds the user's key is its own business, never the brain's."""
    module_name, colon, name = spec.partition(":")
    if not (module_name and colon and name):
        raise ValueError(f"--xai-secret-source must be module:function, got {spec!r}")
    source = getattr(importlib.import_module(module_name), name)
    if not inspect.iscoroutinefunction(source):
        raise TypeError(f"{spec} must be an async function that returns a client secret")
    return source


def backend_factory(config: Config) -> Callable[[], LiveBackend]:
    """A factory for fresh backend instances. A provider's adapter is imported only when it is selected."""
    if config.backend == "openai":
        from jarvis.live.openai_realtime import OpenAIRealtimeBackend

        turn_detection, transcription_model = config.turn_detection, config.transcription_model
        assert turn_detection is not None and transcription_model is not None  # Config checks this for openai
        return lambda: OpenAIRealtimeBackend(turn_detection=turn_detection, transcription_model=transcription_model)
    if config.backend == "gemini":
        from jarvis.live.gemini_live import (
            GeminiLiveBackend,  # the google package is imported at connect
        )

        model, platform, vad, resolution = config.model, config.gemini_platform, config.gemini_vad, config.gemini_media_resolution
        assert platform is not None and vad is not None  # Config checks this for gemini
        return lambda: GeminiLiveBackend(model=model, platform=platform, vad=vad, media_resolution=resolution)
    if config.backend == "xai":
        from jarvis.live.xai_realtime import XaiRealtimeBackend, XaiRealtimeTransport

        source, effort = config.xai_secret_source, config.xai_reasoning_effort
        assert source is not None and effort is not None  # Config checks this for xai
        xai_transport = XaiRealtimeTransport.factory(load_secret_source(source))
        xai_transcription = config.transcription_model
        return lambda: XaiRealtimeBackend(xai_transport, transcription_model=xai_transcription, reasoning_effort=effort)
    if config.fake_script is not None:
        steps = load_script(config.fake_script)
        return lambda: FakeBackend(script=steps)
    return FakeBackend


def look_closely_vision(
    config: Config, *, sees: bool = True, on_usage: Callable[[str, Usage], None] | None = None
) -> ClaudeVision | None:
    """The vision client behind look_closely, or None with one clear log line when it cannot work here.

    The brain runs either way; without the client the voice model is not offered the tool. ``sees``
    is False when the live backend takes no images (its ``caps.video`` is "none"): no window can
    then be shared, so there is never a snapshot to read.
    """
    if not sees:
        log.warning("look_closely is unavailable: the %s backend takes no images; the voice model is not offered the tool", config.backend)
        return None
    if not anthropic_installed():
        log.warning("look_closely is unavailable: the anthropic package is not installed; the voice model is not offered the tool")
        return None
    return ClaudeVision(config.look_model, on_usage=on_usage)


def write_kit(config: Config) -> WriteKit | None:
    """Write access for the worker, or None. Logs exactly one line with the write roots, the sandbox
    mechanism and the self-test result (see prepare_write_access). Blocking: the self-test runs
    sandboxed commands, about 3 s on macOS.

    Write access is on only when a write root is configured and the sandbox self-test passed; it
    never falls back to running commands without the sandbox.
    """
    access = prepare_write_access(list(config.write_roots), list(config.tool_paths), network=config.worker_network)
    if access.sandbox is None:
        return None
    policy = WritePolicy(list(config.write_roots), Path.home(), protected=write_protected(config.state_dir))
    return WriteKit(policy, access.sandbox, undo.UndoStore(config.state_dir))


def task_worker(config: Config) -> tuple[AgentWorker, AuditLog] | None:
    """The worker behind run_task and its audit log, or None with one clear log line when it cannot work here.

    The brain runs either way; without the worker the voice model is not offered the task tools.
    Creates the audit folder, so an OSError means the worker cannot be audited and the brain stops.
    Blocking when write roots are configured (the sandbox self-test).
    """
    if not worker_installed():
        log.warning(
            "the worker is unavailable: the anthropic package is not installed; "
            "the voice model is not offered run_task, task_status or stop_task%s",
            "; write access is off" if config.write_roots else "",
        )
        return None
    policy = ReadPolicy(list(config.read_roots), Path.home())
    audit = AuditLog(config.audit_dir)
    log.info("worker: model %s, readable roots %s", config.worker_model, ", ".join(str(root) for root in policy.roots))
    return AgentWorker(ClaudeWorkerModel(config.worker_model), policy, audit, write=write_kit(config)), audit


def control_status(config: Config, *, worker: bool) -> ControlStatus:
    """Whether control jobs are offered: the preflight (fail closed), which also needs the worker's package."""
    if config.allow_control and not worker:
        return ControlStatus(False, "the anthropic package is not installed", config.control_mode)
    return preflight(enabled=config.allow_control, mode=config.control_mode)


def control_worker(config: Config, audit: AuditLog) -> ControlWorker:
    """The runner of control jobs; build it only after control_status passed (it loads the Quartz framework).

    A dry run gets the read side of the real driver alone, wrapped in a DryRunDriver: nothing it holds
    can post an input event. Background mode gets a driver that posts only to the target app's process.
    """
    # Imported here: the real driver loads macOS frameworks when it is built.
    from jarvis.control.macos import MacDriver, MacScreen
    from jarvis.control.macos_background import MacBackgroundDriver

    driver = {"dry-run": lambda: DryRunDriver(MacScreen()), "drive": MacDriver, "background": MacBackgroundDriver}[config.control_mode]()
    return ControlWorker(claude_control_model(config.control_model), driver, audit, denied=deny_list(config.control_allow_apps))


def memory_parts(config: Config) -> tuple[MemoryStore | None, ClaudeSummaryModel | None]:
    """The memory store and the summary model, or None for what is off, each with one log line."""
    if not config.memory:
        log.info("memory is off (--no-memory): nothing is remembered, read or added to the instructions")
        return None, None
    store = MemoryStore(config.state_dir)
    if not anthropic_installed():
        log.warning("session summaries are off: the anthropic package is not installed; facts are still remembered")
        return store, None
    log.info("memory: %d facts and %d summaries in %s; summaries by %s", len(store.facts()), len(store.summaries()), store.folder, config.summary_model)
    return store, ClaudeSummaryModel(config.summary_model)


def cost_meter(config: Config, claude_models: list[str]) -> CostMeter:
    """The cost meter with the caps; logs the one warning about unpriced models, if any."""
    warning = unpriced_warning(config.model, config.live_prices, claude_models)
    if warning is not None:
        log.warning("cost meter: %s", warning)
    log.info("cost caps: hour $%g, day $%g (0 means no cap)", config.cap_hour_usd, config.cap_day_usd)
    return CostMeter(
        config.state_dir, config.model, config.live_prices.get(config.model),
        cap_hour_usd=config.cap_hour_usd, cap_day_usd=config.cap_day_usd,
    )


async def serve(config: Config) -> None:
    lock = lock_state_dir(config.state_dir)  # before anything reads or writes the folder
    try:
        await _serve(config)
    finally:
        os.close(lock)


async def _serve(config: Config) -> None:
    # Imported here so that `jarvis --help` and argument errors work without websockets installed.
    from jarvis.server import BrainServer

    token = secrets.token_urlsafe(16)  # 128 bits
    new_backend = backend_factory(config)
    sees = new_backend().caps.video != "none"

    def on_look_usage(model: str, usage: Usage) -> None:
        # Bound to the session created below; look_closely runs only once the session serves a client.
        session.charge_claude(model, usage)

    vision = look_closely_vision(config, sees=sees, on_usage=on_look_usage)
    built = await asyncio.to_thread(task_worker, config)
    worker, audit = (None, None) if built is None else built
    status = control_status(config, worker=worker is not None)
    log.info(status.log_line())
    control = control_worker(config, audit) if status.on and audit is not None else None
    memory, summary_model = memory_parts(config)
    used_claude = [model for model, on in (
        (config.look_model, vision is not None), (config.worker_model, worker is not None),
        (config.control_model, control is not None), (config.summary_model, summary_model is not None),
    ) if on]
    session = Session(
        backend_factory=new_backend,
        provider=config.backend,
        model=config.model,
        voice=config.voice,
        language=config.language,
        instructions=voice_instructions(
            look_closely=vision is not None, tasks=worker is not None, write=worker is not None and worker.write_scope is not None,
            control=control is not None, control_dry_run=control is not None and control.dry_run,
            memory=memory is not None, camera=sees, control_background=control is not None and control.mode == "background",
        ),
        client_grace_s=config.client_grace_s,
        vision=vision,
        worker=worker,
        control=control,
        standby_after_s=config.standby_after_s,
        wake_on_voice=config.wake_on_voice,
        memory=memory,
        summary_model=summary_model,
        meter=cost_meter(config, used_claude),
        approvals=ApprovalPolicy(config.write_approval, config.control_approval, control_mode=config.control_mode),
    )
    server = BrainServer(session=session, token=token, web_root=config.web_root, host=config.host, port=config.port)
    await server.start()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    # The token appears only in the URL fragment, which browsers never send to the server.
    print(f"Open http://localhost:{server.port}/#t={token}", flush=True)
    try:
        await stop.wait()
    finally:
        log.info("shutting down")
        await server.stop()


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["undo"]:
        return undo.cli(args[1:])
    config = config_from_args(args)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(serve(config))
    except (CostError, MemoryStoreError, StateDirBusy) as exc:
        # Fail closed: without its usage totals the brain cannot keep the caps, a memory file it did not
        # write is not read into the instructions, and two brains on one state folder overwrite each other.
        log.error("the brain cannot start: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
