"""Installed applications, found by name in the usual application folders. Reads Info.plist files only."""

from __future__ import annotations

import logging
import plistlib
from collections.abc import Iterator
from pathlib import Path

from jarvis.control.target import ControlTarget

log = logging.getLogger(__name__)

APP_FOLDERS = (
    Path("/Applications"),
    Path("/Applications/Utilities"),
    Path("/System/Applications"),
    Path("/System/Applications/Utilities"),
    Path("/System/Library/CoreServices/Applications"),
    Path.home() / "Applications",
)


def app_infos(folders: tuple[Path, ...] = APP_FOLDERS) -> Iterator[tuple[Path, dict[str, object]]]:
    """Every application bundle in ``folders`` with its Info.plist; unreadable ones are skipped and logged."""
    for folder in folders:
        if not folder.is_dir():
            continue
        for app in sorted(folder.glob("*.app")):
            plist = app / "Contents" / "Info.plist"
            if not plist.is_file():
                continue
            try:
                with plist.open("rb") as handle:
                    info = plistlib.load(handle)
            except (OSError, plistlib.InvalidFileException, ValueError) as exc:
                log.warning("%s could not be read: %s", plist, type(exc).__name__)
                continue
            yield app, info


def app_names(app: Path, info: dict[str, object]) -> set[str]:
    """The names an application goes by: its file name, CFBundleName and CFBundleDisplayName."""
    return {name for name in (app.stem, str(info.get("CFBundleName", "")), str(info.get("CFBundleDisplayName", ""))) if name}


def find_installed(name: str, folders: tuple[Path, ...] = APP_FOLDERS) -> list[ControlTarget]:
    """The installed applications that go by ``name`` (case ignored), one per bundle id."""
    wanted = name.casefold()
    found: dict[str, ControlTarget] = {}
    for app, info in app_infos(folders):
        bundle_id = info.get("CFBundleIdentifier")
        if isinstance(bundle_id, str) and any(known.casefold() == wanted for known in app_names(app, info)):
            found.setdefault(bundle_id, ControlTarget(bundle_id, app.stem))
    return list(found.values())
