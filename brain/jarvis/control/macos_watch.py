"""The driver of drive mode ("My mouse"): the user watches Jarvis work in the app in front, and keeps
their own mouse and keyboard.

``MacWatchDriver`` sees the whole main display, as ``MacDriver`` does, but leaves the user's pointer
alone where it can:

- A click, a scroll or a move on a normal window (layer 0) of the app in front is posted to that app's
  process alone (CGEventPostToPid, with the window's number in the event, as background mode does). The
  system pointer does not move; the app shows Jarvis's own cursor where it acts.
- Typing and key presses go to the app in front's process too, so a user who clicks elsewhere
  part-way does not get Jarvis's text. The system shortcuts of ``keys.BACKGROUND_FORBIDDEN`` (Spotlight,
  switching apps or spaces, ...) only work at the HID event tap, so they are posted there.
- Everything else borrows the real pointer for one action and puts it back: a drag (a drag session
  follows the real pointer), and a click or scroll anywhere that is not a normal window of the app in
  front (another app's window, which this brings to the front; the Dock, the menu bar, a menu, Spotlight).

The app in front is read by ``frontmost_app``, which the job loop calls right before every step to check
the deny list; its process is the one the next step's events go to. Not measured on every app: that the
app in front reacts to events posted to its process; an app that does not shows no change, and the model
tries another way.
"""

from __future__ import annotations

import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from jarvis.control.driver import Button, DriverError, ScrollDirection
from jarvis.control.geometry import Point
from jarvis.control.keys import KeyCombo, Modifier, background_refusal
from jarvis.control.macos import (
    LSAPPINFO,
    LSAPPINFO_TIMEOUT_S,
    MOUSE_BUTTON,
    MOUSE_DOWN,
    MOUSE_MOVED,
    MOUSE_UP,
    MacDriver,
    Runner,
    _quiet,
    flags_of,
    parse_bundle_id,
    parse_front_asn,
)
from jarvis.control.macos_background import PidQuartz, WindowInfo, WindowList

NORMAL_LAYER = 0  # kCGNormalWindowLevel
# ponytail: Jarvis's own cursor panel sits on the point it acts on, at the status bar level (25), and must
# not hide the window under it; skipping that layer also skips status items, whose menu bar below borrows.
STATUS_LAYER = 25
_PID = re.compile(r'"pid"=(\d+)')


class MacWatchDriver(MacDriver):
    """The Driver of drive mode. ``quartz`` (a Quartz), ``pid_quartz`` (a PidQuartz), ``windows`` (a
    WindowList), ``run``, ``sleep`` and ``temp_root`` are seams for tests."""

    def __init__(
        self,
        quartz: Any = None,
        pid_quartz: Any = None,
        windows: Any = None,
        *,
        run: Runner = subprocess.run,
        sleep: Callable[[float], None] = time.sleep,
        temp_root: Path | None = None,
    ) -> None:
        super().__init__(quartz, run=run, sleep=sleep, temp_root=temp_root)
        self._pid_quartz = PidQuartz() if pid_quartz is None else pid_quartz
        self._windows = WindowList() if windows is None else windows
        self._front_pid: int | None = None
        self._global_key = False

    @property
    def front_pid(self) -> int | None:
        """The process of the app in front, as the last ``frontmost_app`` read it."""
        return self._front_pid

    def frontmost_app(self) -> str | None:
        """The bundle id of the app in front; its process is kept for the next step's events."""
        self._front_pid = None
        try:
            front = self._run([LSAPPINFO, "front"], **_quiet(LSAPPINFO_TIMEOUT_S))
            asn = parse_front_asn(front.stdout) if front.returncode == 0 else None
            if asn is None:
                return None
            info = self._run([LSAPPINFO, "info", "-only", "bundleid,pid", asn], **_quiet(LSAPPINFO_TIMEOUT_S))
        except (OSError, subprocess.SubprocessError):
            return None
        if info.returncode != 0:
            return None
        pid = _PID.search(info.stdout)
        self._front_pid = int(pid.group(1)) if pid else None
        return parse_bundle_id(info.stdout)

    # Input.

    def move(self, to: Point) -> None:
        """Hover in the app in front; elsewhere only Jarvis's cursor moves."""
        self._require_accessibility()
        window = self._front_window_at(to)
        if window is not None:
            self._pid_quartz.post_mouse(window.pid, window.window_id, MOUSE_MOVED, to, MOUSE_BUTTON["left"], 0)

    def click(self, at: Point, *, button: Button, count: int, modifiers: frozenset[Modifier]) -> None:
        if count not in (1, 2):
            raise DriverError(f"{count} clicks at once are not supported")
        self._require_accessibility()
        window = self._front_window_at(at)
        if window is None:
            with self._borrowed():
                super().click(at, button=button, count=count, modifiers=modifiers)
            return
        flags = flags_of(modifiers)
        post = self._pid_quartz.post_mouse
        post(window.pid, window.window_id, MOUSE_MOVED, at, MOUSE_BUTTON["left"], flags)
        for state in range(1, count + 1):
            post(window.pid, window.window_id, MOUSE_DOWN[button], at, MOUSE_BUTTON[button], flags, state)
            post(window.pid, window.window_id, MOUSE_UP[button], at, MOUSE_BUTTON[button], flags, state)

    def drag(self, start: Point, end: Point, *, modifiers: frozenset[Modifier], stop: threading.Event) -> None:
        self._require_accessibility()
        with self._borrowed():
            super().drag(start, end, modifiers=modifiers, stop=stop)

    def scroll(self, at: Point, *, direction: ScrollDirection, amount: int, modifiers: frozenset[Modifier]) -> None:
        self._require_accessibility()
        window = self._front_window_at(at)
        if window is None:
            with self._borrowed():
                super().scroll(at, direction=direction, amount=amount, modifiers=modifiers)
            return
        vertical = {"up": amount, "down": -amount}.get(direction, 0)
        horizontal = {"left": amount, "right": -amount}.get(direction, 0)
        self._pid_quartz.post_scroll(window.pid, at, vertical, horizontal, flags_of(modifiers))

    def key(self, combo: KeyCombo) -> None:
        self._global_key = background_refusal(combo) is not None
        try:
            super().key(combo)
        finally:
            self._global_key = False

    # Internals.

    def _key(self, code: int, down: bool, flags: int, text: str | None = None) -> None:
        """MacDriver's key, posted to the app in front's process unless it is a system shortcut."""
        pid = self._front_pid
        if pid is None or self._global_key:
            super()._key(code, down, flags, text)
            return
        if down:
            with self._lock:
                self._held_keys.add(code)
        self._pid_quartz.post_key(pid, code, down, flags, text)
        if not down:
            with self._lock:
                self._held_keys.discard(code)

    def _front_window_at(self, at: Point) -> WindowInfo | None:
        """The window under ``at`` when it is a normal window of the app in front, else None."""
        for info in self._windows.windows():
            area = info.area
            inside = area.origin.x <= at.x < area.origin.x + area.size.width and area.origin.y <= at.y < area.origin.y + area.size.height
            if info.layer == STATUS_LAYER or info.alpha <= 0 or not inside:
                continue
            return info if info.layer == NORMAL_LAYER and info.pid == self._front_pid else None
        return None

    @contextmanager
    def _borrowed(self) -> Iterator[None]:
        """The real pointer for one action: it is put back where the user left it afterwards."""
        home = self._quartz.pointer()
        try:
            yield
        finally:
            self._quartz.post_mouse(MOUSE_MOVED, home, MOUSE_BUTTON["left"], 0)
