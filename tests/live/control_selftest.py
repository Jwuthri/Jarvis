"""Control self-test on the user's own Mac: free, no model, no network.

Usage, from the repository root:

    PYTHONPATH=brain:. python3 -m tests.live.control_selftest [--i-will-watch]

Without a flag it only reads, and changes nothing: it prints the platform, whether screencapture, sips
and lsappinfo exist, whether Screen Recording and Accessibility are granted to this process (read
without prompting, so no macOS dialog opens), the main display's size in points, the bundle id of
every installed application of the control deny list (and whether the list has that id), and for each
control mode whether the brain would turn control jobs ON with --allow-control: a dry run (the default)
needs Screen Recording only, drive needs Screen Recording and Accessibility. Run it from the terminal
that will start the brain: macOS grants these permissions to that terminal application.

With --i-will-watch, and only when drive mode would be ON, it moves the pointer around a small square and
back where it was (moving the mouse yourself stops it), types nothing, then takes one screenshot of the
main display and prints its pixel size and byte count. The screenshot is never saved: the driver
removes its temporary files at once.

Exit code 0 when control would be ON in the default mode, a dry run (and, with --i-will-watch, in drive
mode, and the watched run finished), 1 otherwise.
"""

from __future__ import annotations

import argparse
import platform
import plistlib
import sys
import time
from pathlib import Path

from jarvis.control.driver import DriverError
from jarvis.control.dry_run import CONTROL_MODES, DEFAULT_CONTROL_MODE, ControlMode
from jarvis.control.geometry import SCREENSHOT_LONG_EDGE, Point
from jarvis.control.guards import DENIED_APPS, TAKEOVER_DISTANCE_PT, TAKEOVER_REASON
from jarvis.control.macos import SYSTEM_TOOLS, MacDriver, QuartzReader
from jarvis.control.preflight import ControlStatus, MacProbe, Probe, preflight

APP_FOLDERS = (
    Path("/Applications"),
    Path("/Applications/Utilities"),
    Path("/System/Applications"),
    Path("/System/Applications/Utilities"),
    Path("/System/Library/CoreServices/Applications"),
)
SQUARE_PT = 60.0
STEP_S = 0.4
COUNTDOWN_S = 3


def installed_bundle_ids(folders: tuple[Path, ...] = APP_FOLDERS) -> dict[str, str]:
    """Application name to bundle id, for the installed applications of the deny list.

    Every application in ``folders`` is read, and one counts when its bundle id is on the list or one
    of its names (the file name, CFBundleName, CFBundleDisplayName) is a name on the list: an
    application's file name can differ from the name on the list (iTerm2 installs as iTerm.app), and
    a wrong id on the list is exactly what this report must show.
    """
    names = {name.casefold() for name in DENIED_APPS.values()}
    found: dict[str, str] = {}
    for folder in folders:
        for app in sorted(folder.glob("*.app")):
            plist = app / "Contents" / "Info.plist"
            if not plist.is_file():
                continue
            with plist.open("rb") as handle:
                info = plistlib.load(handle)
            bundle_id = str(info.get("CFBundleIdentifier", "?"))
            known = {app.stem, str(info.get("CFBundleName", "")), str(info.get("CFBundleDisplayName", ""))}
            matched = next((name for name in sorted(known) if name.casefold() in names), None)
            if bundle_id in DENIED_APPS or matched is not None:
                found.setdefault(DENIED_APPS.get(bundle_id) or matched or app.stem, bundle_id)
    return found


def mode_statuses(probe: Probe) -> dict[ControlMode, ControlStatus]:
    """The preflight of each control mode on ``probe``: a dry run needs Screen Recording only, drive also Accessibility."""
    return {mode: preflight(enabled=True, mode=mode, probe=probe) for mode in CONTROL_MODES}


def report() -> dict[ControlMode, ControlStatus]:
    print(f"platform: {platform.system()} {platform.release()} {platform.machine()}, Python {platform.python_version()}")
    probe = MacProbe()
    for path in SYSTEM_TOOLS:
        print(f"{path}: {'found' if probe.tool_exists(path) else 'MISSING'}")
    if platform.system() == "Darwin":
        quartz = QuartzReader()
        print(f"Screen Recording: {'granted' if quartz.screen_capture_granted() else 'not granted'}")
        print(f"Accessibility: {'granted' if quartz.accessibility_granted() else 'not granted'}")
        size = quartz.main_display_size()
        print(f"main display: {size.width:g}x{size.height:g} points")
        for name, bundle_id in sorted(installed_bundle_ids().items()):
            verdict = "on the deny list" if bundle_id in DENIED_APPS else "NOT on the deny list (report this id)"
            print(f"installed {name}: {bundle_id}, {verdict}")
    print("a dry run needs Screen Recording; drive needs Screen Recording and Accessibility")
    statuses = mode_statuses(probe)
    for mode, status in statuses.items():
        print(f"with --allow-control --control-mode {mode}: {status.log_line()}")
    return statuses


def watched_run() -> bool:
    driver = MacDriver()
    start = driver.pointer()
    size = driver.screen_size()
    # The square stays on the display: it opens towards the display's centre.
    dx = SQUARE_PT if start.x + SQUARE_PT < size.width else -SQUARE_PT
    dy = SQUARE_PT if start.y + SQUARE_PT < size.height else -SQUARE_PT
    corners = [Point(start.x + dx, start.y), Point(start.x + dx, start.y + dy), Point(start.x, start.y + dy), start]
    for second in range(COUNTDOWN_S, 0, -1):
        print(f"moving the pointer in {second} s (move the mouse to stop)")
        time.sleep(1)
    expected = start
    for corner in corners:
        if driver.pointer().distance(expected) > TAKEOVER_DISTANCE_PT:
            print(f"stopped: {TAKEOVER_REASON}")
            return False
        driver.move(corner)
        expected = corner
        time.sleep(STEP_S)
    print(f"pointer moved around a {SQUARE_PT:g}-point square and back; nothing was typed")
    shot = driver.screenshot(SCREENSHOT_LONG_EDGE)
    print(f"screenshot: {shot.size.width}x{shot.size.height} pixels, {len(shot.data)} bytes of JPEG, not saved")
    return True


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Check whether control jobs can run on this Mac.")
    parser.add_argument(
        "--i-will-watch", action="store_true",
        help="also move the pointer around a small square and take one screenshot (never saved)",
    )
    args = parser.parse_args(argv)
    statuses = report()
    if not statuses[DEFAULT_CONTROL_MODE].on:
        return 1
    if args.i_will_watch:
        if not statuses["drive"].on:
            print("not moving the pointer: drive mode would be OFF")
            return 1
        try:
            if not watched_run():
                return 1
        except DriverError as exc:
            print(f"failed: {exc.reason}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
