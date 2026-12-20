"""Background-mode self-test on the user's own Mac: free, no model, no network.

Usage, from the repository root, in the terminal that will start the brain:

    PYTHONPATH=brain:. python3 -m tests.live.background_selftest [--app TextEdit] [--i-will-watch] [--save-window-shot FILE]

Without --i-will-watch it only reads, and changes nothing: whether Screen Recording and Accessibility are
granted (read without prompting), whether the brain would turn background mode ON, and whether it finds
the app (TextEdit unless --app names another), its process and its front window.

With --i-will-watch it acts on that app the way a background job does, never on another app. Prepare it
first: open TextEdit, make a new empty document, click into it, then switch back to this terminal and
leave TextEdit's window where you can see it, partly covered by this terminal if you like. The test then:

1. captures TextEdit's window alone (also where this terminal covers it);
2. inserts a line through accessibility at the caret, and reads the document back;
3. types a line as key events posted to TextEdit's process alone, and reads the document back;
4. clicks the start of the document with mouse events posted to TextEdit's process alone, inserts a
   marker there through accessibility, and reads the document back;
5. after every step checks that your pointer did not move and that the app in front did not change.

Then it says in plain words what works on this Mac. It posts nothing at the system's event tap, never
moves the pointer on purpose and never brings TextEdit to the front. Close the document without saving
afterwards. With --save-window-shot FILE it writes the window capture there, so you can look at it.

Exit code 0 when every step worked, 1 otherwise.
"""

from __future__ import annotations

import argparse
import platform
import sys
import threading
import time
from pathlib import Path

from jarvis.control.driver import DriverError
from jarvis.control.guards import DENIED_APPS
from jarvis.control.geometry import SCREENSHOT_LONG_EDGE, Point
from jarvis.control.macos import MOUSE_BUTTON, MOUSE_DOWN, MOUSE_MOVED, MOUSE_UP, UNICODE_KEY, QuartzReader
from jarvis.control.macos_background import (
    FOCUSED_ELEMENT,
    VALUE,
    Accessibility,
    MacBackgroundDriver,
    PidQuartz,
)
from jarvis.control.preflight import MacProbe, preflight
from jarvis.control.target import ControlTarget, TargetError

SETTLE_S = 0.5  # time for the app to handle what was posted before it is read back
AX_LINE = "Jarvis background test: typed through accessibility. "
EVENT_LINE = "Typed as events. "
MARKER = "[start] "
COUNTDOWN_S = 3


class Check:
    """Runs the steps and keeps one plain verdict per step."""

    def __init__(self, driver: MacBackgroundDriver, quartz: PidQuartz, ax: Accessibility, target: ControlTarget) -> None:
        assert target.pid is not None
        self.driver, self.quartz, self.ax, self.target, self.pid = driver, quartz, ax, target, target.pid
        self.reader = QuartzReader()
        self.pointer = self.reader.pointer()
        self.front = driver.frontmost_app()
        self.verdicts: list[tuple[str, bool, str]] = []

    def record(self, step: str, ok: bool, detail: str) -> None:
        self.verdicts.append((step, ok, detail))
        print(f"{'works' if ok else 'DOES NOT WORK'}: {step}: {detail}")

    def undisturbed(self, step: str) -> None:
        moved = self.reader.pointer().distance(self.pointer) > 0.5
        front = self.driver.frontmost_app()
        self.record(f"{step}, your pointer", not moved, "it did not move" if not moved else "it MOVED")
        self.record(f"{step}, the app in front", front == self.front, f"still {front}" if front == self.front else f"changed from {self.front} to {front}")

    def document(self) -> str | None:
        app = self.ax.application(self.pid)
        try:
            focused = self.ax.element_attribute(app, FOCUSED_ELEMENT)
            if focused is None:
                return None
            try:
                return self.ax.text_attribute(focused, VALUE)
            finally:
                self.ax.release(focused)
        finally:
            self.ax.release(app)

    def capture(self, save: Path | None) -> None:
        try:
            shot = self.driver.screenshot(SCREENSHOT_LONG_EDGE)
        except DriverError as exc:
            self.record("capturing the app's window alone", False, exc.reason)
            return
        assert shot.window is not None
        if save is not None:
            save.write_bytes(shot.data)
        where = f"; saved to {save}, look whether it shows the window's own content" if save is not None else ""
        self.record(
            "capturing the app's window alone", True,
            f"{shot.size.width}x{shot.size.height} pixels of window {shot.window.window_id}{where}",
        )

    def accessibility_typing(self) -> None:
        refusal = self.driver.keyboard_refusal(typing=True)
        if refusal is not None:
            self.record("typing through accessibility", False, refusal)
            return
        before = self.document() or ""
        self.driver.type_text(AX_LINE, stop=threading.Event())
        time.sleep(SETTLE_S)
        after = self.document() or ""
        via = self.driver.last_via
        ok = AX_LINE in after and AX_LINE not in before
        self.record("typing through accessibility", ok and via == "accessibility", f"done by {via}; the text {'arrived' if ok else 'did NOT arrive'}")
        self.undisturbed("typing through accessibility")

    def event_typing(self) -> None:
        before = self.document() or ""
        for character in EVENT_LINE:
            self.quartz.post_key(self.pid, UNICODE_KEY, True, 0, character)
            self.quartz.post_key(self.pid, UNICODE_KEY, False, 0, character)
            time.sleep(0.01)
        time.sleep(SETTLE_S)
        after = self.document() or ""
        ok = after.count(EVENT_LINE) > before.count(EVENT_LINE)
        self.record("typing as key events posted to the app", ok, "the text arrived" if ok else "the app ignored them")
        self.undisturbed("typing as key events")

    def event_click(self) -> None:
        app = self.ax.application(self.pid)
        try:
            focused = self.ax.element_attribute(app, FOCUSED_ELEMENT)
            corner = None if focused is None else self.ax.position(focused)
            if focused is not None:
                self.ax.release(focused)
        finally:
            self.ax.release(app)
        window = self.driver.window()
        if corner is None or window is None:
            self.record("clicking with mouse events posted to the app", False, "the text area's position could not be read")
            return
        at = Point(corner.x + 4, corner.y + 4)
        for kind in (MOUSE_MOVED, MOUSE_DOWN["left"], MOUSE_UP["left"]):
            self.quartz.post_mouse(self.pid, window.window_id, kind, at, MOUSE_BUTTON["left"], 0, 0 if kind == MOUSE_MOVED else 1)
        time.sleep(SETTLE_S)
        self.driver.type_text(MARKER, stop=threading.Event())
        time.sleep(SETTLE_S)
        ok = (self.document() or "").startswith(MARKER)
        self.record(
            "clicking with mouse events posted to the app", ok,
            "the click moved the caret to the start" if ok else "the app ignored the click (the marker is not at the start)",
        )
        self.undisturbed("clicking with mouse events")


def report(app: str) -> tuple[bool, MacBackgroundDriver | None, ControlTarget | None]:
    print(f"platform: {platform.system()} {platform.release()} {platform.machine()}, Python {platform.python_version()}")
    if platform.system() != "Darwin":
        print("background mode needs macOS")
        return False, None, None
    reader = QuartzReader()
    print(f"Screen Recording: {'granted' if reader.screen_capture_granted() else 'not granted'}")
    print(f"Accessibility: {'granted' if reader.accessibility_granted() else 'not granted'}")
    status = preflight(enabled=True, mode="background", probe=MacProbe())
    print(f"with --allow-control --control-mode background: {status.log_line()}")
    if not status.on:
        return False, None, None
    driver = MacBackgroundDriver()
    try:
        target = driver.resolve(app)
    except TargetError as exc:
        print(f"{app}: {exc.reason}")
        return False, None, None
    if target.bundle_id in DENIED_APPS:
        print(f"{target.name} ({target.bundle_id}) is on the control deny list: background jobs never act there; pick a harmless app")
        return False, None, None
    if target.pid is None:
        print(f"{target.name} ({target.bundle_id}) is installed but not running; open it, make a new document, and run this again")
        return False, None, None
    print(f"{target.name}: {target.bundle_id}, process {target.pid}")
    return True, driver, target


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Check what background control jobs can do on this Mac.")
    parser.add_argument("--app", default="TextEdit", help="a harmless app with a text document in front of its window (default TextEdit)")
    parser.add_argument("--i-will-watch", action="store_true", help="also act on that app as a background job would")
    parser.add_argument("--save-window-shot", type=Path, metavar="FILE", help="write the window capture to FILE (JPEG)")
    args = parser.parse_args(argv)
    ready, driver, target = report(args.app)
    if not ready or driver is None or target is None:
        return 1
    try:
        bound = driver.begin(target, threading.Event())
    except DriverError as exc:
        print(f"{target.name}: {exc.reason}")
        return 1
    window = driver.window()
    print(f"{target.name}'s front window: {window}")
    if not args.i_will_watch:
        print("read only: nothing was typed or clicked (add --i-will-watch to try it on this app)")
        return 0
    for second in range(COUNTDOWN_S, 0, -1):
        print(f"acting on {bound.name} in {second} s (Ctrl-C to stop); keep this terminal in front")
        time.sleep(1)
    check = Check(driver, PidQuartz(), Accessibility(), bound)
    try:
        check.capture(args.save_window_shot)
        check.accessibility_typing()
        check.event_typing()
        check.event_click()
    except DriverError as exc:
        check.record("the test", False, exc.reason)
    finally:
        driver.end()
    worked = [step for step, ok, _ in check.verdicts if ok]
    failed = [step for step, ok, _ in check.verdicts if not ok]
    print()
    print(f"In short, for {bound.name} on this Mac: {len(worked)} checks worked, {len(failed)} did not.")
    if failed:
        print("What did not work: " + "; ".join(failed) + ".")
        print("A background job in this app stops and says so when the app does not react; it never uses your mouse.")
    print(f"Close {bound.name}'s test document without saving.")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
