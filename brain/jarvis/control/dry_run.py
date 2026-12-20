"""The three modes of control jobs, and the driver of a dry run.

dry-run (the default) shows what a job would do; drive uses the real mouse and keyboard of the whole Mac;
background works in one app with Jarvis's own cursor while the user keeps the mouse and keyboard
(``background``).

In a dry run a control job sees the screen exactly as in drive mode (real screenshots, the same model
loop, limits, guards and audit trail), but no input event is ever posted: ``DryRunDriver`` wraps the
read side of the real driver alone (a ``ScreenReader``), so the methods that post events are out of its
reach, not merely switched off. Its input methods return without doing anything.
"""

from __future__ import annotations

import threading
from typing import Literal

from jarvis.control.driver import Button, ScreenReader, Screenshot, ScrollDirection
from jarvis.control.geometry import Point, ScreenSize
from jarvis.control.keys import KeyCombo, Modifier

ControlMode = Literal["dry-run", "background", "drive"]
# In order of reach, from the least the user's Mac is touched to the most: a change to a later mode widens access.
CONTROL_MODES: tuple[ControlMode, ...] = ("dry-run", "background", "drive")
DEFAULT_CONTROL_MODE: ControlMode = "dry-run"
MODE_NAMES: dict[ControlMode, str] = {"dry-run": "dry run", "drive": "drive", "background": "background"}
# Added by the brain to what the user and the voice model are told about a dry-run job.
DRY_RUN_MARK = "(dry run: nothing was clicked or typed)"


class DryRunDriver:
    """A Driver that reads through ``screen`` and posts nothing. What the job would have done is in its
    notes and audit lines, which the loop writes from the checked action, so nothing is kept here."""

    def __init__(self, screen: ScreenReader) -> None:
        self._screen = screen

    # Reads, passed through.

    def screen_size(self) -> ScreenSize:
        return self._screen.screen_size()

    def screenshot(self, long_edge: int) -> Screenshot:
        return self._screen.screenshot(long_edge)

    def pointer(self) -> Point:
        return self._screen.pointer()

    def frontmost_app(self) -> str | None:
        return self._screen.frontmost_app()

    def secure_input(self) -> bool:
        return self._screen.secure_input()

    # Input, never posted.

    def move(self, to: Point) -> None:
        """Not posted."""

    def click(self, at: Point, *, button: Button, count: int, modifiers: frozenset[Modifier]) -> None:
        """Not posted."""

    def drag(self, start: Point, end: Point, *, modifiers: frozenset[Modifier], stop: threading.Event) -> None:
        """Not posted."""

    def scroll(self, at: Point, *, direction: ScrollDirection, amount: int, modifiers: frozenset[Modifier]) -> None:
        """Not posted."""

    def type_text(self, text: str, *, stop: threading.Event) -> None:
        """Not posted."""

    def key(self, combo: KeyCombo) -> None:
        """Not posted."""

    def release_all(self) -> None:
        """Nothing to release: a dry run never pressed anything."""
