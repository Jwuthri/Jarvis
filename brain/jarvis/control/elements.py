"""The accessibility elements of the app Jarvis acts in, numbered ``#N`` for the voice model.

After each look at the screen, ``ElementReader.list`` reads the front window of the app (the app in front in
drive mode, the target in background mode) into elements: role, name and frame in global screen points. Only
actionable roles are kept, and only elements whose centre is inside the area the screenshot shows, so the
table never tells the voice model about something the image does not show. ``ElementTable`` numbers them and
writes one line each, ``#7 button "Send" @734,144`` with the centre in pixels of that screenshot.

An action on ``#N`` is re-checked right before it is posted (``ElementReader.at``): the element under its
centre, or one of its parents, must still have the same role and name, else the action is refused as stale and
the voice model looks again. Freefall (MIT, github.com/walidboulanouar/freefall, src/freefall/elements.py)
does the same with a client-side table; this is Jarvis's own reading, through ``macos_background.Accessibility``.
"""

from __future__ import annotations

import ctypes
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from jarvis.control.geometry import Frame, Point
from jarvis.control.macos_background import ROLE, VALUE, Accessibility, _CGPoint

MAX_ELEMENTS = 80  # lines the voice model gets
MAX_NODES = 1500  # accessibility nodes visited per read: a big web page must not stall the action
MAX_DEPTH = 30
MAX_PARENTS = 3  # how far the re-check climbs from the element under the point
NAME_CHARS = 60
AX_VALUE_CG_SIZE = 2
ACTIONABLE = frozenset({
    "AXButton", "AXCheckBox", "AXRadioButton", "AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXLink",
    "AXDisclosureTriangle", "AXTab", "AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXCell", "AXRow",
    "AXSlider", "AXIncrementor", "AXColorWell", "AXMenuBarItem",
})
NAME_ATTRIBUTES = ("AXTitle", "AXDescription", "AXPlaceholderValue", "AXHelp")


@dataclass(frozen=True, slots=True)
class Element:
    role: str  # "AXButton"
    name: str
    x: float  # top-left corner and size, global screen points
    y: float
    w: float
    h: float

    @property
    def centre(self) -> Point:
        return Point(self.x + self.w / 2, self.y + self.h / 2)

    @property
    def short_role(self) -> str:
        return self.role.removeprefix("AX").lower()


class ElementReader(Protocol):
    def list(self, pid: int) -> list[Element]:
        """The actionable elements of ``pid``'s focused window, in reading order. [] when unreadable."""
        ...

    def at(self, pid: int, point: Point) -> list[tuple[str, str]]:
        """(role, name) of the element under ``point`` in ``pid`` and of up to MAX_PARENTS parents."""
        ...


def to_pixel(point: Point, frame: Frame) -> list[int] | None:
    """The pixel of the screenshot ``frame`` that shows ``point``, or None when it is outside."""
    x = math.floor((point.x - frame.origin.x) * frame.image.width / frame.screen.width)
    y = math.floor((point.y - frame.origin.y) * frame.image.height / frame.screen.height)
    if 0 <= x < frame.image.width and 0 <= y < frame.image.height:
        return [x, y]
    return None


def _quoted(text: str) -> str:
    return '"' + " ".join(text.replace('"', "'").split())[:NAME_CHARS] + '"'


class ElementTable:
    """The numbered elements of one screenshot: ``#1`` first, in reading order."""

    def __init__(self, elements: Sequence[Element], frame: Frame) -> None:
        self.frame = frame
        self.items: dict[int, tuple[Element, list[int]]] = {}
        for element in elements:
            pixel = to_pixel(element.centre, frame)
            if pixel is not None and len(self.items) < MAX_ELEMENTS:
                self.items[len(self.items) + 1] = (element, pixel)

    def get(self, number: int) -> tuple[Element, list[int]] | None:
        return self.items.get(number)

    def lines(self) -> list[str]:
        return [
            f"#{n} {element.short_role}" + (f" {_quoted(element.name)}" if element.name else "") + f" @{px},{py}"
            for n, (element, (px, py)) in self.items.items()
        ]

    def options(self) -> list[str]:
        """One option per element for the Decider's ``target`` question: '#7 button "Send"'."""
        return [line.rsplit(" @", 1)[0] for line in self.lines()]


class MacElements(Accessibility):
    """ElementReader on this Mac: the accessibility tree of an app's focused window. Needs the Accessibility
    permission drive and background mode already need; a read that fails is an empty table, never an error."""

    def list(self, pid: int) -> list[Element]:
        app = self.application(pid)
        try:
            window = self.element_attribute(app, "AXFocusedWindow")
            if window is None:
                return []
            out: list[Element] = []
            try:
                self._walk(window, 0, out, [0])
            finally:
                self.release(window)
            return out
        finally:
            self.release(app)

    def at(self, pid: int, point: Point) -> list[tuple[str, str]]:
        app = self.application(pid)
        try:
            element = self.element_at(app, point)
            found: list[tuple[str, str]] = []
            while element is not None and len(found) <= MAX_PARENTS:
                found.append((self.text_attribute(element, ROLE) or "", self._label(element)))
                parent = self.element_attribute(element, "AXParent")
                self.release(element)
                element = parent
            if element is not None:
                self.release(element)
            return found
        finally:
            self.release(app)

    def _label(self, element: int) -> str:
        for name in NAME_ATTRIBUTES:
            text = self.text_attribute(element, name)
            if text and text.strip():
                return " ".join(text.split())
        value = self.text_attribute(element, VALUE)
        return " ".join(value.split()) if value else ""

    def _size(self, element: int) -> tuple[float, float] | None:
        size = _CGPoint()  # a CGSize has the same two doubles
        with self._value(element, "AXSize") as value:
            if value is None or not self._unwrap(value, AX_VALUE_CG_SIZE, ctypes.byref(size)):
                return None
        return size.x, size.y

    def _walk(self, element: int, depth: int, out: list[Element], visited: list[int]) -> None:
        visited[0] += 1
        role = self.text_attribute(element, ROLE) or ""
        if role in ACTIONABLE:
            origin, size = self.position(element), self._size(element)
            if origin is not None and size is not None and size[0] > 0 and size[1] > 0:
                out.append(Element(role, self._label(element), origin.x, origin.y, size[0], size[1]))
        if depth >= MAX_DEPTH or visited[0] >= MAX_NODES or len(out) >= MAX_ELEMENTS * 2:
            return
        with self._value(element, "AXChildren") as children:
            for child in self._cf.items(children):  # borrowed from the array, alive inside this block
                self._walk(child, depth + 1, out, visited)
                if visited[0] >= MAX_NODES or len(out) >= MAX_ELEMENTS * 2:
                    return
