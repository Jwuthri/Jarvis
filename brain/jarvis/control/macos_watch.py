"""The driver of drive mode ("My mouse"): the user watches Jarvis work in the app in front, and keeps
their own mouse and keyboard.

``MacWatchDriver`` sees the whole main display, as ``MacDriver`` does:

- A click, a scroll or a drag borrows the real pointer for one action and puts it back where the user left
  it. Mouse events posted to the app's process alone (CGEventPostToPid) would leave the pointer still, but
  they reach an app without a window number, and AppKit drops them: the button is never pressed.
- Typing and key presses go to the app in front's process, so a user who clicks elsewhere part-way does
  not get Jarvis's text. The system shortcuts of ``keys.BACKGROUND_FORBIDDEN`` (Spotlight, switching apps
  or spaces, ...) only work at the HID event tap, so they are posted there.

The app in front is read by ``frontmost_app``, which the job loop calls right before every step to check
the deny list; its process is the one the next step's keys go to.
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

from jarvis.control.driver import Button, ScrollDirection
from jarvis.control.geometry import Point
from jarvis.control.keys import KeyCombo, Modifier, background_refusal
from jarvis.control.macos import (
    LSAPPINFO,
    LSAPPINFO_TIMEOUT_S,
    MOUSE_BUTTON,
    MOUSE_MOVED,
    MacDriver,
    Runner,
    _quiet,
    parse_bundle_id,
    parse_front_asn,
)
from jarvis.control.macos_background import PidQuartz

DWELL_S = 0.1  # the pointer stays this long after an action: an open menu picks the item the pointer is on, not the click's
_PID = re.compile(r'"pid"=(\d+)')


class MacWatchDriver(MacDriver):
    """The Driver of drive mode. ``quartz`` (a Quartz), ``pid_quartz`` (a PidQuartz), ``run``,
    ``sleep`` and ``temp_root`` are seams for tests."""

    def __init__(
        self,
        quartz: Any = None,
        pid_quartz: Any = None,
        *,
        run: Runner = subprocess.run,
        sleep: Callable[[float], None] = time.sleep,
        temp_root: Path | None = None,
    ) -> None:
        super().__init__(quartz, run=run, sleep=sleep, temp_root=temp_root)
        self._pid_quartz = PidQuartz() if pid_quartz is None else pid_quartz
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

    def click(self, at: Point, *, button: Button, count: int, modifiers: frozenset[Modifier]) -> None:
        with self._borrowed():
            super().click(at, button=button, count=count, modifiers=modifiers)

    def drag(self, start: Point, end: Point, *, modifiers: frozenset[Modifier], stop: threading.Event) -> None:
        with self._borrowed():
            super().drag(start, end, modifiers=modifiers, stop=stop)

    def scroll(self, at: Point, *, direction: ScrollDirection, amount: int, modifiers: frozenset[Modifier]) -> None:
        with self._borrowed():
            super().scroll(at, direction=direction, amount=amount, modifiers=modifiers)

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

    @contextmanager
    def _borrowed(self) -> Iterator[None]:
        """The real pointer for one action: it is put back where the user left it afterwards."""
        home = self._quartz.pointer()
        try:
            yield
            self._sleep(DWELL_S)
        finally:
            self._quartz.post_mouse(MOUSE_MOVED, home, MOUSE_BUTTON["left"], 0)
