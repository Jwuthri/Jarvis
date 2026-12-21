"""Command line: ``python -m jarvis serve [--port N] [--backend fake|openai|gemini|xai|local] [...]`` and ``python -m jarvis undo``."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import signal
import sys
from collections.abc import Sequence

from jarvis import settings
from jarvis.config import HOST, config_from, parse_start, resolve_start
from jarvis.lifecycle.cost import CostError, CostMeter
from jarvis.memory import MemoryStoreError
from jarvis.settings import Resolved, SettingsFileError, StartOptions
from jarvis.state_lock import StateDirBusy, lock_state_dir
from jarvis.supervisor import Supervisor
from jarvis.worker import undo
from jarvis.worker.audit import AuditLog

log = logging.getLogger("jarvis")


async def _serve(start: StartOptions, resolved: Resolved, file_sha: str | None) -> str | None:
    """Serve until a stop signal, or until a restart with new settings fails for good; returns why the brain
    cannot go on in that case, else None."""
    # Imported here so that `jarvis --help` and argument errors work without websockets installed.
    from jarvis.server import BrainServer

    token = secrets.token_urlsafe(16)  # 128 bits
    config = config_from(start, resolved)
    audit = AuditLog(config.audit_dir)  # an OSError stops the brain: a worker that cannot be audited does not run
    meter = CostMeter(
        config.state_dir, config.model, config.live_prices.get(config.model),
        cap_hour_usd=config.cap_hour_usd, cap_day_usd=config.cap_day_usd,
    )
    supervisor = Supervisor(start=start, resolved=resolved, file_sha=file_sha, audit=audit, meter=meter)
    session = await supervisor.build(resolved)
    server = BrainServer(session=session, token=token, web_root=start.web_root, host=HOST, port=start.port)
    await server.start()
    supervisor.attach(server)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    # The token appears only in the URL fragment, which browsers never send to the server.
    print(f"Open http://localhost:{server.port}/#t={token}", flush=True)
    waits = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(supervisor.fatal.wait())]
    try:
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()
        log.info("shutting down")
        await supervisor.stop()  # a pending restart is cancelled first
        await server.stop()
    return supervisor.fatal_reason


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["undo"]:
        return undo.cli(args[1:])
    parser, parsed, start = parse_start(args)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        lock = lock_state_dir(start.state_dir)  # before anything reads or writes the folder
    except StateDirBusy as exc:
        # Two brains on one state folder overwrite each other.
        log.error("the brain cannot start: %s", exc)
        return 1
    try:
        try:
            file_values, revision, file_sha = settings.load_file(start.state_dir)
            resolved = resolve_start(parser, parsed, start, file_values, revision)
        except SettingsFileError as exc:
            log.error("the brain cannot start: %s", exc)
            return 1
        if file_values is not None:
            log.info("settings revision %d loaded from %s", revision, settings.display_path(settings.settings_path(start.state_dir)))
        log.info(settings.access_line(resolved.access_source, resolved.values["access"]))
        if resolved.missing:
            folders = ", ".join(settings.missing_folders(resolved.values, resolved.missing))
            log.warning("folders of the settings that no longer exist, so their access is off until they are back: %s", folders)
        try:
            reason = asyncio.run(_serve(start, resolved, file_sha))
        except (CostError, MemoryStoreError) as exc:
            # Fail closed: without its usage totals the brain cannot keep the caps, and a memory file it did
            # not write is not read into the instructions.
            log.error("the brain cannot start: %s", exc)
            return 1
    finally:
        os.close(lock)
    if reason is not None:
        log.error("the brain cannot start again: %s", reason)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
