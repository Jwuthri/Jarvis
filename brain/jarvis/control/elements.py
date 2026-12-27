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
from dataclasses import dataclass, field
from typing import Protocol

from jarvis.control.geometry import Frame, Point
from jarvis.control.macos_background import ROLE, VALUE, Accessibility, WindowInfo, WindowList

MAX_ELEMENTS = 80  # lines the voice model gets
MAX_NODES = 1500  # accessibility nodes visited per read: a big web page must not stall the action
MAX_DEPTH = 30
MAX_PARENTS = 3  # how far the re-check climbs from the element under the point
NAME_CHARS = 60
NORMAL_LAYER = 0  # kCGNormalWindowLevel
MENU_LAYER = 101  # kCGPopUpMenuWindowLevel: an open menu, a right-click menu included, is a window of its own there
RAISE_WAIT_S = 0.6  # how long an app may take to come to the front
MIN_WINDOW_PT = 100  # smaller normal windows are not where the user works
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
    group: str = ""  # nearest named container, for local disambiguation only

    # An observation, never part of identity, the numbered list or model output.
    checked: bool | None = field(default=None, compare=False, repr=False)

    @property
    def centre(self) -> Point:
        return Point(self.x + self.w / 2, self.y + self.h / 2)

    @property
    def short_role(self) -> str:
        return self.role.removeprefix("AX").lower()


class ElementReader(Protocol):
    def click_state(self, pid: int, element: Element) -> tuple[int, str] | None:
        """Window ID and local toggle or numeric display state for a supported control."""
        ...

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

    def _checked(self, element: int) -> bool | None:
        with self._value(element, VALUE) as value:
            if value in (self._cf.true, self._cf.false):
                return value == self._cf.true
            bit = self._cf.integer(value)
            return bool(bit) if bit in (0, 1) else None

    def _menu_state(self, control: int, role: str) -> str | None:
        # Finder's Group button returns kAXErrorNoValue until the menu opens.
        # A timeout, unsupported attribute or failed read must stay unknown.
        children = ctypes.c_void_p()
        with self._name("AXChildren") as key:
            error = self._copy(control, key, ctypes.byref(children))
        if not children.value:
            return "closed" if error == -25212 and role == "AXMenuButton" else None
        with self._owned(children.value) as items:
            if error:
                return None
            return "open" if any(self.text_attribute(c, ROLE) == "AXMenu" for c in self._cf.items(items)) else "closed"

    def _menu_owner(self, app: int, pid: int, element: Element) -> int | None:
        """Read only. An open popup can cover its own button with a menu item."""
        with self._value(app, "AXMainWindow") as window:
            if not window or self.pid(window) != pid:
                return None
            with self._value(window, "AXChildren") as children:
                bars = [c for c in self._cf.items(children) if self.text_attribute(c, ROLE) == "AXToolbar"]
                if len(bars) == 1:
                    return self._toolbar_menu(bars[0], window, pid, element.centre)
        return None

    def click_state(self, pid: int, element: Element) -> tuple[int, str] | None:
        """Read the hit-tested switch, menu state or Calculator's standard input display."""
        with self._owned(self.application(pid)) as app:
            hit = self.element_at(app, element.centre)
            if hit is None:
                return None
            covered = False
            if element.role in ("AXMenuButton", "AXPopUpButton") and element.group == "toolbar":
                with self._owned(hit):
                    if self.pid(hit) != pid:
                        return None
                    covered = self.text_attribute(hit, ROLE) in ("AXMenuItem", "AXMenu")
                    hit = self._menu_owner(app, pid, element) if covered else self._cf.retain(hit)
                if not hit:
                    return None
            with self._owned(hit):
                if self.pid(hit) != pid or self.text_attribute(hit, ROLE) != element.role:
                    return None
                label = self._label(hit)
                # Calculator renames Clear after resetting the display. This exception is only
                # for reading keypad evidence. The hit test that authorizes a press stays exact.
                cleared = element.role == "AXButton" and element.name == "Clear" and label == "All Clear"
                if label != element.name and not cleared:
                    return None
                with self._value(hit, "AXWindow") as owner:
                    origin = self.position(owner) if owner else None
                windows = [w for w in self._windows.windows(all_spaces=True)
                           if w.pid == pid and w.layer == NORMAL_LAYER and w.area.origin == origin]
                if len(windows) != 1:
                    return None
                window = windows[0]
                if element.role in ("AXCheckBox", "AXRadioButton"):
                    bit = self._checked(hit)
                    if bit is not None:
                        return window.window_id, "on" if bit else "off"
                elif element.role in ("AXMenuButton", "AXPopUpButton"):
                    state = self._menu_state(hit, element.role)
                    if not state or (covered and state != "open"):
                        return None
                    return window.window_id, state
                elif element.role == "AXButton" and element.name.casefold() in ("zoom in", "zoom out"):
                    with self._value(hit, "AXWindow") as owner:
                        width = self._page_width(owner) if owner else None
                        if width:
                            return window.window_id, str(width)
                elif element.role == "AXButton":
                    with self._value(hit, "AXParent") as parent:
                        if parent and self.text_attribute(parent, "AXIdentifier") == "CalculatorKeypadView":
                            digits = self._calculator_digits(parent)
                            if digits is not None:
                                return window.window_id, digits
        return None

    def _page_width(self, window: int) -> int | None:
        """Measure the first PDF page in Preview without reading document content."""
        def descend(parent: int, roles: tuple[str, ...]) -> int | None:
            if not roles:
                size = self._size(parent)
                return round(size[0]) if size else None
            with self._value(parent, "AXChildren") as children:
                matches = [c for c in self._cf.items(children)[:32] if self.text_attribute(c, ROLE) == roles[0]]
                if roles[0] == "AXPage":
                    return descend(matches[0], ()) if matches else None
                # A sidebar may be a second scroll area. Require exactly one document pane.
                if len(matches) > 3:
                    return None
                widths = [width for child in matches if (width := descend(child, roles[1:])) is not None]
                return widths[0] if len(widths) == 1 else None

        return descend(window, ("AXSplitGroup", "AXScrollArea", "AXGroup", "AXPage"))

    def _calculator_digits(self, keypad: int) -> str | None:
        with self._value(keypad, "AXChildren") as children:
            for child in self._cf.items(children):
                if self.text_attribute(child, "AXIdentifier") != "StandardInputView":
                    continue
                with self._value(child, "AXChildren") as items:
                    fields = self._cf.items(items)
                    if len(fields) == 1 and self.text_attribute(fields[0], ROLE) == "AXStaticText":
                        digits = (self.text_attribute(fields[0], VALUE) or "").strip("\u200e\u200f ")
                        if digits.isascii() and digits.isdigit():
                            return digits
        return None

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
                if key[0] == "AXTextArea":
                    # Only the offsets, never any document text. kAXValueCFRangeType = 4.
                    span = (ctypes.c_long * 2)()
                    with self._value(focus, "AXSelectedTextRange") as value:
                        if value and self._unwrap(value, 4, ctypes.byref(span)) and min(span) >= 0:
                            return (*key, "AXSelectedTextRange", *span)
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
                if self._available(element):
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

    def _walk(self, element: int, depth: int, out: list[Element], visited: list[int], group: str = "") -> None:
        visited[0] += 1
        role = self.text_attribute(element, ROLE) or ""
        # Calendar grid items can have a custom role. Include these in the same numbered
        # list and centre-point checks as standard buttons, even on a different desktop.
        event = role == "AXStaticText" and (self.text_attribute(element, "AXRoleDescription") or "").casefold() == "event"
        if role in ("AXWindow", "AXGroup", "AXSheet", "AXToolbar"):
            group = self.text_attribute(element, "AXTitle") or ("toolbar" if role == "AXToolbar" else group)
        if role in ACTIONABLE or event:
            origin, size = self.position(element), self._size(element)
            if origin is not None and size is not None and size[0] > 0 and size[1] > 0 and self._available(element):
                calendar = None
                if event:
                    help_text = self.text_attribute(element, "AXHelp") or ""
                    calendar = help_text.partition("“")[2].partition("”")[0] or None
                checked = self._checked(element) if role in ("AXCheckBox", "AXRadioButton") else None
                out.append(Element(role, self._label(element), origin.x, origin.y, size[0], size[1], calendar, group, checked))
        if depth >= MAX_DEPTH or visited[0] >= MAX_NODES or len(out) >= MAX_ELEMENTS * 2:
            return
        with self._value(element, "AXChildren") as children:
            for child in self._cf.items(children):  # borrowed from the array, alive inside this block
                self._walk(child, depth + 1, out, visited, group)
                if visited[0] >= MAX_NODES or len(out) >= MAX_ELEMENTS * 2:
                    return
