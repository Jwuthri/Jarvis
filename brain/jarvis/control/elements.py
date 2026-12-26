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
import os
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from jarvis.control.geometry import Frame, Point
from jarvis.control.macos_background import ROLE, VALUE, Accessibility, WindowInfo, WindowList, _CGPoint

MAX_ELEMENTS = 80  # lines the voice model gets
MAX_NODES = 1500  # accessibility nodes visited per read: a big web page must not stall the action
MAX_DEPTH = 30
MAX_PARENTS = 3  # how far the re-check climbs from the element under the point
NAME_CHARS = 60
NORMAL_LAYER = 0  # kCGNormalWindowLevel
MENU_LAYER = 101  # kCGPopUpMenuWindowLevel: an open menu, a right-click menu included, is a window of its own there
RAISE_WAIT_S = 0.6  # how long an app may take to come to the front
MIN_WINDOW_PT = 100  # smaller normal windows are not where the user works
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
    calendar: str | None = None  # Calendar grid events expose their calendar through AXHelp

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

    def focus_key(self, pid: int) -> tuple[object, ...] | None:
        """Local identity of the keyboard target and selection, when exposed by the app."""
        ...

    def leave_jarvis(self) -> bool:
        """Bring the app behind Jarvis's own window to the front, when that window is in front. True when it did."""

    def at(self, pid: int, point: Point) -> list[tuple[str, str]]:
        """(role, name) of the element under ``point`` in ``pid`` and of up to MAX_PARENTS parents."""
        ...


def _is_work(window: WindowInfo) -> bool:
    return window.area.size.width >= MIN_WINDOW_PT and window.area.size.height >= MIN_WINDOW_PT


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
    """The numbered elements of one screenshot, in reading order. With the same ``numbers`` for each screenshot an
    element keeps its number for as long as Jarvis acts, and a number never comes to mean another element: the voice
    may call with a number of an older list. Elements that share role and name are told apart by their place."""

    def __init__(self, elements: Sequence[Element], frame: Frame, numbers: dict[tuple[object, ...], int] | None = None) -> None:
        self.frame = frame
        self.items: dict[int, tuple[Element, list[int]]] = {}
        numbers = {} if numbers is None else numbers
        shown = [(element, pixel) for element in elements if (pixel := to_pixel(element.centre, frame)) is not None]
        same = Counter((element.role, element.name) for element, _ in shown)
        for element, pixel in shown[:MAX_ELEMENTS]:
            key: tuple[object, ...] = (element.role, element.name)
            if not element.name or same[key] > 1:
                key += (round(element.x), round(element.y))
            self.items[numbers.setdefault(key, len(numbers) + 1)] = (element, pixel)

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

    def __init__(self) -> None:
        super().__init__()
        self._windows = WindowList()
        self._own_pid = os.getppid()  # the Jarvis app starts the brain; a brain started in Terminal has no window of its own

    def list(self, pid: int) -> list[Element]:
        """The items of an open menu first, then the elements of the focused window."""
        app = self.application(pid)
        try:
            out: list[Element] = []
            for menu in self._menus(app, pid):
                try:
                    self._walk(menu, 0, out, [0])
                finally:
                    self.release(menu)
            window = self.element_attribute(app, "AXFocusedWindow") or self.element_attribute(app, "AXMainWindow")
            if window is None:
                return out
            try:
                self._walk(window, 0, out, [0])
            finally:
                self.release(window)
            return list(dict.fromkeys(out))
        finally:
            self.release(app)

    def focus_key(self, pid: int) -> tuple[object, ...] | None:
        """Compare keyboard targets across a confirmation. Never read a field value or selected text."""
        def identity(element: int) -> tuple[object, ...]:
            return tuple(self.text_attribute(element, key) for key in (ROLE, "AXIdentifier", "AXTitle", "AXDescription"))

        app = self.application(pid)
        try:
            focus = self.element_attribute(app, "AXFocusedUIElement")
            if focus is None:
                return None
            try:
                key = identity(focus)
                for attribute in ("AXSelectedChildren", "AXSelectedRows"):
                    with self._value(focus, attribute) as selected:
                        items = self._cf.items(selected)
                        if items:
                            return (*key, attribute, len(items), *(identity(item) for item in items[:10]))
                return key
            finally:
                self.release(focus)
        finally:
            self.release(app)

    def leave_jarvis(self) -> bool:
        windows = [w for w in self._windows.windows() if w.layer == NORMAL_LAYER and w.alpha > 0 and _is_work(w)]
        if not windows or windows[0].pid != self._own_pid:
            return False
        behind = next((w.pid for w in windows if w.pid != self._own_pid), None)
        if behind is None:
            return False
        app = self.application(behind)
        try:
            if not self.set_true(app, "AXFrontmost"):
                return False
        finally:
            self.release(app)
        until = time.monotonic() + RAISE_WAIT_S
        while time.monotonic() < until:
            time.sleep(0.05)
            front = next((w for w in self._windows.windows() if w.layer == NORMAL_LAYER and _is_work(w)), None)
            if front is not None and front.pid == behind:
                time.sleep(0.1)  # its focus follows
                return True
        return False

    def _menus(self, app: int, pid: int) -> list[int]:
        """The open menus of ``pid``. They are in no element's children: the way in is the item under the menu's window."""
        menus: list[int] = []
        for window in self._windows.windows():
            if window.pid != pid or window.layer != MENU_LAYER:
                continue
            area = window.area
            element = self.element_at(app, Point(area.origin.x + area.size.width / 2, area.origin.y + area.size.height / 2))
            for _ in range(MAX_PARENTS):
                if element is None or self.text_attribute(element, ROLE) == "AXMenu":
                    break
                parent = self.element_attribute(element, "AXParent")
                self.release(element)
                element = parent
            if element is not None:
                if self.text_attribute(element, ROLE) == "AXMenu":
                    menus.append(element)
                else:
                    self.release(element)
        return menus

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
        # Calendar grid items can have a custom role. Include these in the same numbered
        # list and centre-point checks as standard buttons, even on a different desktop.
        event = role == "AXStaticText" and (self.text_attribute(element, "AXRoleDescription") or "").casefold() == "event"
        if role in ACTIONABLE or event:
            origin, size = self.position(element), self._size(element)
            if origin is not None and size is not None and size[0] > 0 and size[1] > 0:
                calendar = None
                if event:
                    help_text = self.text_attribute(element, "AXHelp") or ""
                    calendar = help_text.partition("“")[2].partition("”")[0] or None
                out.append(Element(role, self._label(element), origin.x, origin.y, size[0], size[1], calendar))
        if depth >= MAX_DEPTH or visited[0] >= MAX_NODES or len(out) >= MAX_ELEMENTS * 2:
            return
        with self._value(element, "AXChildren") as children:
            for child in self._cf.items(children):  # borrowed from the array, alive inside this block
                self._walk(child, depth + 1, out, visited)
                if visited[0] >= MAX_NODES or len(out) >= MAX_ELEMENTS * 2:
                    return
