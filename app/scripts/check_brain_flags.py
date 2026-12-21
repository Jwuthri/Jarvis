#!/usr/bin/env python3
"""Check the start flags the Mac app passes with the brain's own parser.

    PYTHONPATH=brain python3 app/scripts/check_brain_flags.py FLAGS.json

FLAGS.json holds [{"name": ..., "argv": ["serve", "--backend", ...]}], as the app's tests write it. Each
argument list goes through the brain's start parsing and settings checks (parse_start, resolve_start)
with a settings file at its defaults, every role on this Mac when the list asks for offline mode. Nothing
is started, no state folder is touched and no model is called. Exits 1 at the first list the brain refuses.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from jarvis import settings
from jarvis.providers import catalog
from jarvis.config import parse_start, resolve_start


def file_values(offline: bool) -> dict | None:
    """None (no settings file) for an online start; for offline, a file with every role on this Mac,
    as the user sets it up before turning offline on."""
    if not offline:
        return None
    values = settings.default_values(Path.home())
    for role in catalog.CHAT_ROLES:
        values["roles"][role] = {"provider": "local", "model": catalog.default_model(role, "local")}
    return values


def main() -> int:
    entries = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    assert entries, "no flags to check"
    for entry in entries:
        argv = entry["argv"]
        try:
            parser, args, start = parse_start(argv)
            resolved = resolve_start(parser, args, start, file_values("--offline" in argv), 0)
        except SystemExit as exc:
            print(f"{entry['name']}: the brain refuses {' '.join(argv)} (exit {exc.code})")
            return 1
        voice = resolved.values["roles"]["voice"]
        print(
            f"{entry['name']}: ok, voice {voice['provider']} {voice['model']}, offline {resolved.values['limits']['offline']},"
            f" speech helper {resolved.values['local']['speech_helper'] or '-'}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
