"""The Driver protocol: the one seam between a control job and the screen, mouse and keyboard.

The real driver is ``macos.MacDriver``; tests use a fake. A dry run uses ``dry_run.DryRunDriver``, built
on a ScreenReader alone (``macos.MacScreen``), so it holds nothing that can post an event. A driver only does what it is told: every
guard (the stop flag, the deny list, secure input, the user taking over, the limits) is checked by the
job loop before it calls an input method. Methods are synchronous. The loop runs the slow ones (a
screenshot, a drag, typing) in a thread and passes them the job's stop flag, which they check between
the events they post.

A driver that posts a mouse-down or a key-down releases it before the method returns, also when it
stops early or fails, and ``release_all`` releases anything still held (after a cancelled thread).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Literal, Protocol

from jarvis.control.geometry import ImageSize, Point, ScreenSize
from jarvis.control.keys import KeyCombo, Modifier

Button = Literal["left", "right"]
ScrollDirection = Literal["up", "down", "left", "right"]


class DriverError(Exception):
    """The screen or the input could not be used. ``reason`` is short and safe to show and to log."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Screenshot:
    """A JPEG of the main display, already shrunk to fit the model. Held in memory only."""

    data: bytes
    size: ImageSize
    media_type: str = "image/jpeg"


class ScreenReader(Protocol):
    """The read side of a driver: the screen, the pointer and the frontmost application. Nothing here
    posts an input event, so a dry run is built on this alone (``dry_run.DryRunDriver``)."""

    def screen_size(self) -> ScreenSize:
        """The main display's size in points."""
        ...

    def screenshot(self, long_edge: int) -> Screenshot:
        """The main display, shrunk so that its long edge is at most ``long_edge`` pixels."""
        ...

    def pointer(self) -> Point:
        """Where the pointer is now, in screen points."""
        ...

    def frontmost_app(self) -> str | None:
        """The bundle id of the frontmost application, or None when it cannot be told."""
        ...

    def secure_input(self) -> bool:
        """Whether secure keyboard entry is on (a password field has the focus)."""
        ...


class Driver(ScreenReader, Protocol):
    """A ScreenReader that also posts mouse and keyboard events."""

    def move(self, to: Point) -> None:
        ...

    def click(self, at: Point, *, button: Button, count: int, modifiers: frozenset[Modifier]) -> None:
        """``count`` clicks (1 or 2) of ``button`` at ``at``, with ``modifiers`` held."""
        ...

    def drag(self, start: Point, end: Point, *, modifiers: frozenset[Modifier], stop: threading.Event) -> None:
        """Press the left button at ``start``, move to ``end``, release. A set ``stop`` releases at once."""
        ...

    def scroll(self, at: Point, *, direction: ScrollDirection, amount: int, modifiers: frozenset[Modifier]) -> None:
        """``amount`` wheel lines towards ``direction`` with the pointer at ``at``."""
        ...

    def type_text(self, text: str, *, stop: threading.Event) -> None:
        """Type ``text`` as characters, whatever the keyboard layout. A set ``stop`` ends it between characters."""
        ...

    def key(self, combo: KeyCombo) -> None:
        """Press ``combo`` once; the job loop repeats it, checking its guards before each press."""
        ...

    def release_all(self) -> None:
        """Release every mouse button and key this driver still holds down."""
        ...
