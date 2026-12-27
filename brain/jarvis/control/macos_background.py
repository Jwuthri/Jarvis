"""The real driver of control jobs in background mode: one app, its own window, Jarvis's own cursor.

A background job works in one target app (``target.ControlTarget``) while the user keeps the mouse and
the keyboard. ``MacBackgroundDriver`` sees only the target's front window and acts in this order:

1. Accessibility first. A plain left click finds the element under the point in the target app
   (AXUIElementCopyElementAtPosition on the app's own element) and climbs at most MAX_PARENTS parents
   to one that offers AXPress (pressed) or is a text element (given the focus by setting AXFocused).
   A plain right click asks the element for AXShowMenu. Typing inserts the text at the caret of the
   app's focused element by setting AXSelectedText, when that attribute is settable.
2. Per-process events second: everything else, and every step that accessibility could not do, is a
   Quartz event posted to the target's process alone (CGEventPostToPid), never at the HID event tap.
   Mouse events carry the target window's number in the two window fields of CGEventTypes.h.

It never posts at the HID event tap (``PidQuartz`` binds CGEventPostToPid and not CGEventPost), never
moves the real pointer on purpose, never raises or activates an app, and opens a target that is not
running with ``open -g`` (not brought to the front). Which apps accept input this way is not known
until it is tried: ``tests/live/background_selftest.py`` tells the user what works on their Mac.

Sources, read from the macOS SDK headers (MacOSX.sdk of the Command Line Tools):

- HIServices AXUIElement.h: AXUIElementCreateApplication, AXUIElementCopyElementAtPosition ("top-left
  relative screen coordinates"; hit-testing by window z-order), AXUIElementGetPid,
  AXUIElementCopyAttributeValue, AXUIElementIsAttributeSettable, AXUIElementSetAttributeValue,
  AXUIElementCopyActionNames, AXUIElementPerformAction, AXUIElementSetMessagingTimeout. AXError.h: the
  error codes below. AXActionConstants.h: AXPress, AXShowMenu. AXAttributeConstants.h: AXRole,
  AXSubrole, AXParent, AXFocused, AXFocusedUIElement, AXSelectedText (documented "Writable? No", so
  it is used only when AXUIElementIsAttributeSettable says it is settable), AXValue and AXPosition (read
  by the self-test). AXRoleConstants.h: the text roles and the AXSecureTextField subrole. AXValue.h:
  AXValueGetValue with kAXValueTypeCGPoint 1.
- CoreGraphics CGEvent.h: CGEventPostToPid ("Post an event into the event stream for a specific
  application"), CGEventSetLocation. CGEventTypes.h: kCGMouseEventWindowUnderMousePointer 91 and
  kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent 92 (public since 10.7). CGWindow.h:
  CGWindowListCopyWindowInfo, kCGWindowListOptionOnScreenOnly 1, kCGWindowListExcludeDesktopElements
  16, the keys kCGWindowNumber, kCGWindowOwnerPID, kCGWindowLayer, kCGWindowBounds, kCGWindowAlpha.
  CGGeometry.h: CGRectMakeWithDictionaryRepresentation.
- CoreFoundation: CFString, CFNumber (kCFNumberSInt64Type 4, kCFNumberFloat64Type 6), CFArray,
  CFDictionary and CFBoolean accessors; kCFStringEncodingUTF8 0x08000100.
- ``screencapture -l <windowid>`` captures that window (its manual page); ``open -g`` does not bring the
  application to the foreground (its manual page).

Not documented, so assumed until the self-test confirms them on the user's Mac: that a window covered
by another window is captured with its own content; that events posted to a process do not move the
pointer; that an app that is not in front reacts to them; and that pressing an element or setting the
focus inside an app that is not in front does not bring it to the front. The job loop checks the last
one after every action and stops when an app comes to the front.
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import subprocess
from pathlib import Path
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from jarvis.control.driver import BackgroundDriver, Button, DriverError, Screenshot, ScrollDirection, WindowArea
from jarvis.control.geometry import Point, ScreenSize
from jarvis.control.keys import MODIFIER_KEY_CODES, KeyCombo, Modifier
from jarvis.control.macos import (
    FLAG_MASKS,
    LEFT_MOUSE_DRAGGED,
    LSAPPINFO,
    LSAPPINFO_TIMEOUT_S,
    MOUSE_BUTTON,
    MOUSE_DOWN,
    MOUSE_MOVED,
    MOUSE_UP,
    NO_ACCESSIBILITY,
    RETURN_KEY,
    TAB_KEY,
    UNICODE_KEY,
    Frameworks,
    MacScreen,
    QuartzEvents,
    Runner,
    _CGPoint,
    _CGRect,
    _CGSize,
    _fn,
    _quiet,
    flags_of,
    load_frameworks,
    parse_bundle_id,
)
from jarvis.control.apps import find_installed
from jarvis.control.target import ControlTarget, TargetError

log = logging.getLogger(__name__)

OPEN = "/usr/bin/open"

# AXError.h
AX_SUCCESS = 0
AX_API_DISABLED = -25211
# CGWindow.h
WINDOW_LIST_ON_SCREEN_ONLY = 1 << 0
WINDOW_LIST_EXCLUDE_DESKTOP = 1 << 4
NULL_WINDOW_ID = 0
# CGEventTypes.h
WINDOW_UNDER_POINTER_FIELD = 91
WINDOW_THAT_CAN_HANDLE_FIELD = 92
# AXValue.h
AX_VALUE_CG_POINT = 1
AX_VALUE_CG_SIZE = 2
# CoreFoundation
CF_NUMBER_SINT64 = 4
CF_NUMBER_FLOAT64 = 6
CF_UTF8 = 0x08000100
STRING_BUFFER_BYTES = 4096

PRESS = "AXPress"
SHOW_MENU = "AXShowMenu"
ROLE = "AXRole"
VALUE = "AXValue"
POSITION = "AXPosition"
SUBROLE = "AXSubrole"
PARENT = "AXParent"
FOCUSED = "AXFocused"
FOCUSED_ELEMENT = "AXFocusedUIElement"
SELECTED_TEXT = "AXSelectedText"
TEXT_ROLES = frozenset({"AXTextField", "AXTextArea", "AXComboBox"})
SECURE_SUBROLE = "AXSecureTextField"

MAX_PARENTS = 4  # how far a click climbs from the element under the point to one it can press
AX_TIMEOUT_S = 1.0  # the messaging timeout of every accessibility call to the target app
LAUNCH_WAIT_S = 10.0
WINDOW_WAIT_S = 5.0
POLL_S = 0.25
DRAG_STEPS = 12
DRAG_STEP_S = 0.015
TYPE_INTERVAL_S = 0.008
MIN_WINDOW_PT = 40.0  # smaller windows (tool tips, strips) are not the app's working window
NAME_MAX_CHARS = 80

Via = Literal["accessibility", "events", "cursor"]
Pressed = Literal["pressed", "focused"]

_ASN_ANY = re.compile(r"ASN:0x[0-9a-fA-F]+-0x[0-9a-fA-F]+")
# ``lsappinfo info`` prints ``pid = 42`` and ``"Notes" ASN:...``; with ``-only`` it prints ``"pid"=42`` and ``"LSDisplayName"="Notes"``.
_PID = re.compile(r'\bpid"? ?= ?(\d+)')
_NAME = re.compile(r'^(?:"LSDisplayName"=)?"([^"\n]+)"(?!=)', re.MULTILINE)


class AccessibilityDenied(DriverError):
    """The target app or macOS refused accessibility to Jarvis (kAXErrorAPIDisabled)."""

    def __init__(self) -> None:
        super().__init__(NO_ACCESSIBILITY)


# The ctypes bindings. Nothing in this module binds CGEventPost: an event can reach one process only.


class _CF:
    """CoreFoundation accessors. Refs returned by ``string`` are owned; the others are borrowed."""

    def __init__(self, cf: Any) -> None:
        void_p, index = ctypes.c_void_p, ctypes.c_long
        self.retain = _fn(cf.CFRetain, void_p, [void_p])
        self.equal = _fn(cf.CFEqual, ctypes.c_bool, [void_p, void_p])
        self.release = _fn(cf.CFRelease, None, [void_p])
        self._create_string = _fn(cf.CFStringCreateWithCString, void_p, [void_p, ctypes.c_char_p, ctypes.c_uint32])
        self._get_string = _fn(cf.CFStringGetCString, ctypes.c_bool, [void_p, ctypes.c_char_p, index, ctypes.c_uint32])
        self._type_of = _fn(cf.CFGetTypeID, ctypes.c_ulong, [void_p])
        self._string_type = _fn(cf.CFStringGetTypeID, ctypes.c_ulong, [])()
        self._number_type = _fn(cf.CFNumberGetTypeID, ctypes.c_ulong, [])()
        self._array_type = _fn(cf.CFArrayGetTypeID, ctypes.c_ulong, [])()
        self._number = _fn(cf.CFNumberGetValue, ctypes.c_bool, [void_p, index, void_p])
        self._count = _fn(cf.CFArrayGetCount, index, [void_p])
        self._item = _fn(cf.CFArrayGetValueAtIndex, void_p, [void_p, index])
        self._get = _fn(cf.CFDictionaryGetValue, void_p, [void_p, void_p])
        self.true = void_p.in_dll(cf, "kCFBooleanTrue").value
        self.false = void_p.in_dll(cf, "kCFBooleanFalse").value

    def string(self, text: str) -> int:
        ref = self._create_string(None, text.encode("utf-8"), CF_UTF8)
        if not ref:
            raise DriverError("CoreFoundation could not create a string")
        return ref

    def text(self, ref: int | None) -> str | None:
        if not ref or self._type_of(ref) != self._string_type:
            return None
        buffer = ctypes.create_string_buffer(STRING_BUFFER_BYTES)
        if not self._get_string(ref, buffer, STRING_BUFFER_BYTES, CF_UTF8):
            return None
        return buffer.value.decode("utf-8", errors="replace")

    def integer(self, ref: int | None) -> int | None:
        if not ref or self._type_of(ref) != self._number_type:
            return None
        value = ctypes.c_int64()
        return value.value if self._number(ref, CF_NUMBER_SINT64, ctypes.byref(value)) else None

    def real(self, ref: int | None) -> float | None:
        if not ref or self._type_of(ref) != self._number_type:
            return None
        value = ctypes.c_double()
        return value.value if self._number(ref, CF_NUMBER_FLOAT64, ctypes.byref(value)) else None

    def items(self, ref: int | None) -> list[int]:
        if not ref or self._type_of(ref) != self._array_type:
            return []
        return [self._item(ref, index) for index in range(self._count(ref))]

    def get(self, dictionary: int, key: int) -> int | None:
        return self._get(dictionary, key) or None


class Accessibility:
    """The accessibility calls of background mode, on element handles (owned CF refs; ``release`` them).
    Every call to an app has the messaging timeout AX_TIMEOUT_S. A call that macOS refuses
    (kAXErrorAPIDisabled) raises AccessibilityDenied; any other error reads as "nothing there" (None,
    False, an empty list) and the driver falls back to per-process events."""

    def __init__(self, frameworks: Frameworks | None = None) -> None:
        frameworks = load_frameworks() if frameworks is None else frameworks
        ax, void_p, i32 = frameworks.application_services, ctypes.c_void_p, ctypes.c_int32
        self._cf = _CF(frameworks.core_foundation)
        self._create_app = _fn(ax.AXUIElementCreateApplication, void_p, [i32])
        self._timeout = _fn(ax.AXUIElementSetMessagingTimeout, i32, [void_p, ctypes.c_float])
        self._at = _fn(ax.AXUIElementCopyElementAtPosition, i32, [void_p, ctypes.c_float, ctypes.c_float, ctypes.POINTER(void_p)])
        self._pid = _fn(ax.AXUIElementGetPid, i32, [void_p, ctypes.POINTER(i32)])
        self._copy = _fn(ax.AXUIElementCopyAttributeValue, i32, [void_p, void_p, ctypes.POINTER(void_p)])
        self._settable = _fn(ax.AXUIElementIsAttributeSettable, i32, [void_p, void_p, ctypes.POINTER(ctypes.c_ubyte)])
        self._set = _fn(ax.AXUIElementSetAttributeValue, i32, [void_p, void_p, void_p])
        self._actions = _fn(ax.AXUIElementCopyActionNames, i32, [void_p, ctypes.POINTER(void_p)])
        self._perform = _fn(ax.AXUIElementPerformAction, i32, [void_p, void_p])
        self._unwrap = _fn(ax.AXValueGetValue, ctypes.c_bool, [void_p, ctypes.c_uint32, void_p])

    def application(self, pid: int) -> int:
        app = self._create_app(pid)
        if not app:
            raise DriverError("the app's accessibility element could not be created")
        self._timeout(app, AX_TIMEOUT_S)
        return app

    def release(self, element: int) -> None:
        self._cf.release(element)

    def element_at(self, app: int, at: Point) -> int | None:
        out = ctypes.c_void_p()
        if not _ok(self._at(app, at.x, at.y, ctypes.byref(out))) or not out.value:
            return None
        hit = out.value
        try:
            if self.text_attribute(hit, ROLE) != "AXGroup":
                return hit
            resolved = self._finder_toolbar(app, hit, at)
        except Exception:
            self.release(hit)
            raise
        if resolved is None:
            return hit
        self.release(hit)
        return resolved

    def _contains(self, element: int, at: Point) -> bool:
        origin, size = self.position(element), self._size(element)
        return bool(origin and size and origin.x <= at.x < origin.x + size[0]
                    and origin.y <= at.y < origin.y + size[1])

    def _finder_toolbar(self, app: int, hit: int, at: Point) -> int | None:
        """Finder's desktop can win the process hit test when its own window is hidden."""
        with self._value(app, "AXHidden") as hidden:
            if hidden != self._cf.true:
                return None
        pid = self.pid(app)
        if not pid or self.pid(hit) != pid:
            return None
        with self._value(hit, "AXWindow") as desktop, self._value(hit, "AXParent") as parent:
            if (not desktop or not parent or self.text_attribute(desktop, ROLE) != "AXScrollArea"
                    or not self._cf.equal(desktop, parent) or self.position(hit) != self.position(desktop)
                    or self._size(hit) != self._size(desktop) or not self._contains(hit, at)):
                return None
        from AppKit import NSRunningApplication

        running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if not running or running.bundleIdentifier() != "com.apple.finder" or not running.isHidden():
            return None
        with self._value(app, "AXMainWindow") as window:
            if (not window or self.pid(window) != pid or self.text_attribute(window, ROLE) != "AXWindow"
                    or not self._contains(window, at)):
                return None
            with self._value(window, "AXSheets") as sheets, self._value(window, "AXModal") as modal:
                if self._cf.items(sheets) or modal == self._cf.true:
                    return None
            with self._value(window, "AXChildren") as children:
                bars = [n for n in self._cf.items(children) if self.text_attribute(n, ROLE) == "AXToolbar"]
                if len(bars) != 1 or not self._contains(bars[0], at):
                    return None
                return self._toolbar_menu(bars[0], window, pid, at)

    def _toolbar_menu(self, bar: int, window: int, pid: int, at: Point) -> int | None:
        """Resolve one enabled menu under the point. Never descend into a sheet or another window."""
        matches: list[int] = []

        def visit(node: int, depth: int) -> None:
            with self._value(node, "AXChildren") as children:
                for child in self._cf.items(children):
                    role = self.text_attribute(child, ROLE)
                    if role == "AXGroup" and depth < 3:
                        visit(child, depth + 1)
                    elif role in ("AXMenuButton", "AXPopUpButton") and self._contains(child, at):
                        with self._value(child, "AXWindow") as owner:
                            if (owner and self._cf.equal(owner, window) and self.pid(child) == pid
                                    and self._available(child) and "AXPress" in self.actions(child)):
                                matches.append(self._cf.retain(child))

        try:
            visit(bar, 0)
            return matches.pop() if len(matches) == 1 else None
        finally:
            for match in matches:
                self.release(match)

    def _size(self, element: int) -> tuple[float, float] | None:
        size = _CGPoint()  # a CGSize has the same two doubles
        with self._value(element, "AXSize") as value:
            if value is None or not self._unwrap(value, AX_VALUE_CG_SIZE, ctypes.byref(size)):
                return None
        return size.x, size.y

    def _available(self, element: int) -> bool:
        # Not every app exposes both attributes. Reject explicit negatives only.
        with self._value(element, "AXEnabled") as enabled:
            if enabled == self._cf.false:
                return False
        with self._value(element, "AXHidden") as hidden:
            return hidden != self._cf.true

    def pid(self, element: int) -> int | None:
        pid = ctypes.c_int32()
        return pid.value if _ok(self._pid(element, ctypes.byref(pid))) else None

    def text_attribute(self, element: int, name: str) -> str | None:
        with self._value(element, name) as value:
            return self._cf.text(value)

    def position(self, element: int) -> Point | None:
        """The element's top-left corner in global screen points (AXPosition), or None."""
        point = _CGPoint()
        with self._value(element, POSITION) as value:
            if value is None or not self._unwrap(value, AX_VALUE_CG_POINT, ctypes.byref(point)):
                return None
        return Point(point.x, point.y)

    def main_window_bounds(self, app: int) -> tuple[Point, ScreenSize] | None:
        window = self.element_attribute(app, "AXMainWindow") or self.element_attribute(app, "AXFocusedWindow")
        if window is None:
            return None
        try:
            position = self.position(window)
            size = _CGSize()
            with self._value(window, "AXSize") as value:
                if position is None or not value or not self._unwrap(value, AX_VALUE_CG_SIZE, ctypes.byref(size)):
                    return None
            return position, ScreenSize(size.width, size.height)
        finally:
            self.release(window)

    def element_attribute(self, element: int, name: str) -> int | None:
        """An attribute whose value is another element (AXParent, AXFocusedUIElement): owned, or None."""
        out = ctypes.c_void_p()
        with self._name(name) as key:
            return out.value if _ok(self._copy(element, key, ctypes.byref(out))) and out.value else None

    def actions(self, element: int) -> list[str]:
        out = ctypes.c_void_p()
        if not _ok(self._actions(element, ctypes.byref(out))) or not out.value:
            return []
        try:
            return [name for name in (self._cf.text(item) for item in self._cf.items(out.value)) if name]
        finally:
            self._cf.release(out.value)

    def perform(self, element: int, action: str) -> bool:
        with self._name(action) as name:
            return _ok(self._perform(element, name))

    def settable(self, element: int, name: str) -> bool:
        flag = ctypes.c_ubyte()
        with self._name(name) as key:
            return _ok(self._settable(element, key, ctypes.byref(flag))) and bool(flag.value)

    def set_true(self, element: int, name: str) -> bool:
        with self._name(name) as key:
            return _ok(self._set(element, key, self._cf.true))

    def set_text(self, element: int, name: str, text: str) -> bool:
        with self._name(name) as key, self._owned(self._cf.string(text)) as value:
            return _ok(self._set(element, key, value))

    @contextmanager
    def _name(self, name: str) -> Iterator[int]:
        with self._owned(self._cf.string(name)) as ref:
            yield ref

    @contextmanager
    def _value(self, element: int, name: str) -> Iterator[int | None]:
        out = ctypes.c_void_p()
        with self._name(name) as key:
            found = _ok(self._copy(element, key, ctypes.byref(out))) and out.value
        try:
            yield out.value if found else None
        finally:
            if out.value:
                self._cf.release(out.value)

    @contextmanager
    def _owned(self, ref: int) -> Iterator[int]:
        try:
            yield ref
        finally:
            self._cf.release(ref)


def _ok(error: int) -> bool:
    if error == AX_API_DISABLED:
        raise AccessibilityDenied()
    return error == AX_SUCCESS


@dataclass(frozen=True, slots=True)
class WindowInfo:
    window_id: int
    pid: int
    layer: int
    alpha: float
    area: WindowArea


class WindowList:
    """The window server's list of windows, front to back (CGWindowListCopyWindowInfo)."""

    def __init__(self, frameworks: Frameworks | None = None) -> None:
        frameworks = load_frameworks() if frameworks is None else frameworks
        cg, void_p = frameworks.core_graphics, ctypes.c_void_p
        self._cf = _CF(frameworks.core_foundation)
        self._copy = _fn(cg.CGWindowListCopyWindowInfo, void_p, [ctypes.c_uint32, ctypes.c_uint32])
        self._rect = _fn(cg.CGRectMakeWithDictionaryRepresentation, ctypes.c_bool, [void_p, ctypes.POINTER(_CGRect)])
        self._keys = {name: void_p.in_dll(cg, f"kCGWindow{name}").value for name in ("Number", "OwnerPID", "Layer", "Bounds", "Alpha")}

    def windows(self, *, all_spaces: bool = False) -> list[WindowInfo]:
        options = WINDOW_LIST_EXCLUDE_DESKTOP
        if not all_spaces:
            options |= WINDOW_LIST_ON_SCREEN_ONLY
        array = self._copy(options, NULL_WINDOW_ID)
        if not array:
            raise DriverError("the window list could not be read")
        try:
            return [info for info in (self._info(item) for item in self._cf.items(array)) if info is not None]
        finally:
            self._cf.release(array)

    def _info(self, item: int) -> WindowInfo | None:
        number = self._cf.integer(self._cf.get(item, self._keys["Number"]))
        pid = self._cf.integer(self._cf.get(item, self._keys["OwnerPID"]))
        layer = self._cf.integer(self._cf.get(item, self._keys["Layer"]))
        alpha = self._cf.real(self._cf.get(item, self._keys["Alpha"]))
        bounds = self._cf.get(item, self._keys["Bounds"])
        rect = _CGRect()
        if number is None or pid is None or layer is None or bounds is None or not self._rect(bounds, ctypes.byref(rect)):
            return None
        area = WindowArea(number, Point(rect.origin.x, rect.origin.y), ScreenSize(rect.size.width, rect.size.height))
        return WindowInfo(number, pid, layer, 1.0 if alpha is None else alpha, area)


class PidQuartz(QuartzEvents):
    """The bindings of background mode: input events posted to one process (CGEventPostToPid). CGEventPost
    is not bound here, so nothing built on this can post at the HID event tap."""

    def __init__(self, frameworks: Frameworks | None = None) -> None:
        frameworks = load_frameworks() if frameworks is None else frameworks
        super().__init__(frameworks)
        cg = frameworks.core_graphics
        self._post_to_pid = _fn(cg.CGEventPostToPid, None, [ctypes.c_int32, ctypes.c_void_p])
        self._set_location = _fn(cg.CGEventSetLocation, None, [ctypes.c_void_p, _CGPoint])

    def post_mouse(self, pid: int, window_id: int, kind: int, at: Point, button: int, flags: int, click_state: int = 0) -> None:
        event, click = self._mouse(kind, at, button, click_state)

        def extra() -> None:
            click()
            self._set_field(event, WINDOW_UNDER_POINTER_FIELD, window_id)
            self._set_field(event, WINDOW_THAT_CAN_HANDLE_FIELD, window_id)

        self._send(event, flags, extra, lambda posted: self._post_to_pid(pid, posted))

    def post_key(self, pid: int, code: int, down: bool, flags: int, text: str | None = None) -> None:
        event, extra = self._key(code, down, text)
        self._send(event, flags, extra, lambda posted: self._post_to_pid(pid, posted))

    def post_scroll(self, pid: int, at: Point, vertical: int, horizontal: int, flags: int) -> None:
        event = self._scroll(vertical, horizontal)

        def extra() -> None:
            self._set_location(event, _CGPoint(at.x, at.y))

        self._send(event, flags, extra, lambda posted: self._post_to_pid(pid, posted))


# The driver.


class AccessibilityApi(Protocol):
    def application(self, pid: int) -> int: ...
    def main_window_bounds(self, app: int) -> tuple[Point, ScreenSize] | None: ...
    def release(self, element: int) -> None: ...
    def element_at(self, app: int, at: Point) -> int | None: ...
    def pid(self, element: int) -> int | None: ...
    def text_attribute(self, element: int, name: str) -> str | None: ...
    def element_attribute(self, element: int, name: str) -> int | None: ...
    def actions(self, element: int) -> list[str]: ...
    def perform(self, element: int, action: str) -> bool: ...
    def settable(self, element: int, name: str) -> bool: ...
    def set_true(self, element: int, name: str) -> bool: ...
    def set_text(self, element: int, name: str, text: str) -> bool: ...


class WindowSource(Protocol):
    def windows(self, *, all_spaces: bool = False) -> list[WindowInfo]: ...


@dataclass(frozen=True, slots=True)
class _Bound:
    """The target of the running job, with the process it runs in."""

    target: ControlTarget
    pid: int


class MacFrontScreen(MacScreen):
    """The reads of the app in front and its front window, on top of MacScreen: the base of the background
    driver, and alone the capture of take_screenshot, which posts nothing. ``windows`` is a seam for tests."""

    def __init__(self, quartz: Any = None, *, windows: WindowSource | None = None, run: Runner = subprocess.run, temp_root: Any = None) -> None:
        super().__init__(quartz, run=run, temp_root=temp_root)
        self._windows = WindowList() if windows is None else windows
        self._own_pid = os.getppid()  # the Jarvis app starts the brain

    def front_app(self) -> ControlTarget | None:
        """The app the user works in, with its process id: the one in front, or the one behind Jarvis's own window
        when that is in front. None when it cannot be told."""
        front = self._front()
        if front is None or front.pid != self._own_pid:
            return front
        for info in self._windows.windows():
            size = info.area.size
            if info.pid != front.pid and info.layer == 0 and info.alpha > 0 and size.width >= MIN_WINDOW_PT and size.height >= MIN_WINDOW_PT:
                found = _ASN_ANY.search(self._lsappinfo("find", f"pid={info.pid}") or "")
                return front if found is None else self._info(found.group(0) + ":")
        return front

    def grab(self, path: Path | None, *, pid: int | None, long_edge: int) -> Screenshot:
        """With a path, save a full-size PNG at ``path`` of the front window of process ``pid``, or of the main display when
        ``pid`` is None, and return a copy shrunk for the model. Raises DriverError."""
        if pid is None:
            return Screenshot(*self._capture(None, long_edge, keep=path))
        info = self._front_window(pid)
        if info is None:
            raise DriverError("the app in front has no window on screen")
        data, size = self._capture(info.window_id, long_edge, keep=path)
        return Screenshot(data, size, window=info.area)

    def _app_windows(self, pid: int, *, all_spaces: bool = False) -> Iterator[WindowInfo]:
        for info in self._windows.windows(all_spaces=all_spaces):
            size = info.area.size
            if info.pid == pid and info.layer == 0 and info.alpha > 0 and size.width >= MIN_WINDOW_PT and size.height >= MIN_WINDOW_PT:
                yield info

    def _front_window(self, pid: int) -> WindowInfo | None:
        return next(self._app_windows(pid), None)

    def _lsappinfo(self, *args: str) -> str | None:
        try:
            done = self._run([LSAPPINFO, *args], **_quiet(LSAPPINFO_TIMEOUT_S))
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("lsappinfo could not run: %s", type(exc).__name__)
            return None
        return done.stdout if done.returncode == 0 else None

    def _front(self) -> ControlTarget | None:
        front = self._lsappinfo("front")
        match = None if front is None else _ASN_ANY.search(front)
        return None if match is None else self._info(match.group(0) + ":")

    def _info(self, asn: str) -> ControlTarget | None:
        info = self._lsappinfo("info", "-only", "name,pid,bundleid", asn)
        if info is None:
            return None
        bundle_id, pid, name = parse_bundle_id(info), _PID.search(info), _NAME.search(info)
        if bundle_id is None or pid is None:
            return None
        return ControlTarget(bundle_id, name.group(1) if name else bundle_id, int(pid.group(1)))


class MacBackgroundDriver(MacFrontScreen, BackgroundDriver):
    """The driver of background mode on this Mac. ``quartz`` (a PidQuartz by default), ``accessibility``,
    ``windows``, ``run``, ``sleep``, ``clock`` and ``temp_root`` are seams for tests.

    ``resolve`` chooses a target and only reads; ``begin`` binds the driver to an allowed job's target and
    opens it, without bringing it to the front, when it is not running; ``end`` unbinds it. Every input
    method acts on the bound target alone and records how in ``last_via``.
    """

    def __init__(
        self,
        quartz: Any = None,
        *,
        accessibility: AccessibilityApi | None = None,
        windows: WindowSource | None = None,
        run: Runner = subprocess.run,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        installed: Callable[[str], list[ControlTarget]] | None = None,
        temp_root: Any = None,
    ) -> None:
        super().__init__(PidQuartz() if quartz is None else quartz, windows=windows, run=run, temp_root=temp_root)
        self._ax = Accessibility() if accessibility is None else accessibility
        self._sleep = sleep
        self._clock = clock
        self._installed = find_installed if installed is None else installed
        self._bound: _Bound | None = None
        self._lock = threading.Lock()  # guards the held sets: release_all may run in another thread
        self._held_buttons: dict[Button, tuple[int, int, Point]] = {}  # button: (pid, window, where)
        self._held_keys: dict[int, int] = {}  # key code: pid
        self.last_via: Via | None = None

    # Choosing and binding the target.

    def resolve(self, name: str | None) -> ControlTarget:
        """The app named ``name`` (installed or running), or the app in front. Reads only. Raises TargetError."""
        if name is None:
            target = self._front()
            if target is None:
                raise TargetError("Jarvis could not tell which app is in front; name the app to work in")
            return target
        name = " ".join(name.split())
        if not name or len(name) > NAME_MAX_CHARS or not name.isprintable():
            raise TargetError("the app must be named by its name, for example Notes")
        found = {target.bundle_id: target for target in self._installed(name)}
        running = self._running_named(name)
        if running is not None:
            found.setdefault(running.bundle_id, running)
        if not found:
            raise TargetError(f"Jarvis found no app named {name!r}")
        if len(found) > 1:
            raise TargetError(f"more than one app is named {name!r}; name it more precisely")
        target = next(iter(found.values()))
        pid = self._pid_of(target.bundle_id)
        return ControlTarget(target.bundle_id, target.name, pid)

    def begin(self, target: ControlTarget, stop: threading.Event) -> ControlTarget:
        """Bind to ``target`` for one job: open it without bringing it to the front when it does not run,
        and wait until it has a window. Returns the target with its process id. Raises DriverError."""
        pid = self._pid_of(target.bundle_id)
        if pid is None:
            log.info("opening %s in the background", target.bundle_id)
            self._tool([OPEN, "-g", "-b", target.bundle_id], "open")
            pid = self._wait(lambda: self._pid_of(target.bundle_id), LAUNCH_WAIT_S, stop)
            if pid is None:
                raise DriverError(f"{target.name} did not start within {LAUNCH_WAIT_S:g} seconds")
        if target.pid is not None and target.pid != pid:
            raise DriverError(f"{target.name} was restarted after the job was asked for; ask again")
        self._bound = _Bound(target, pid)
        if self._wait(lambda: self._front_window(pid), WINDOW_WAIT_S, stop) is None:
            self._bound = None
            raise DriverError(f"{target.name} has no window Jarvis can see")
        return ControlTarget(target.bundle_id, target.name, pid)

    def end(self) -> None:
        self._filters.bind(None)
        self._bound = None

    # Reads.

    def _front_window(self, pid: int) -> WindowInfo | None:
        """Only a bound background job may look beyond the active desktop. Never guess between windows."""
        visible = super()._front_window(pid)
        if visible is not None or self._bound is None or self._bound.pid != pid:
            return visible
        with self._application(pid) as app:
            bounds = self._ax.main_window_bounds(app)
        if bounds is None:
            return None
        # Calendar keeps several hidden panels on other Spaces. Match the actual main window only.
        matches = [
            window for window in self._app_windows(pid, all_spaces=True)
            if (window.area.origin, window.area.size) == bounds
        ]
        return matches[0] if len(matches) == 1 else None

    def window(self) -> WindowArea | None:
        """The bound app's front window or its only normal window on another Space."""
        bound = self._target()
        info = self._front_window(bound.pid)
        if info is None:
            # A Space transition can briefly leave both CG and AX without a main window.
            # Retry only the lookup and only while the original app binding still holds.
            self._sleep(0.06)
            if self._bound is not bound or self.target_refusal() is not None:
                return None
            info = self._front_window(bound.pid)
        return None if info is None else info.area

    def screenshot(self, long_edge: int) -> Screenshot:
        """The target's front window alone, also where another window covers it."""
        area = self.window()
        if area is None:
            raise DriverError(f"{self._target().target.name} has no window on screen")
        bound = self._target()
        for attempt in range(2):
            self._filters.bind(area)
            data, size = self._capture(area.window_id, long_edge)
            if self._bound is not bound or self.target_refusal() is not None:
                break
            current = self.window()
            if current == area:
                return Screenshot(data, size, window=area)
            # A move during capture invalidates these pixels. A replacement
            # window must never inherit the request, even at identical bounds.
            if attempt or current is None or current.window_id != area.window_id:
                break
            area = current
        self._filters.bind(None)
        raise DriverError("the background window changed during capture")

    def target_refusal(self) -> str | None:
        """Why the target cannot be used now: it quit, or another process now has its bundle id."""
        bound = self._target()
        if self._pid_of(bound.target.bundle_id) != bound.pid:
            return f"{bound.target.name} is no longer running as it was when the job started"
        return None

    def _calendar_name(self, bound: _Bound, element: int) -> bool:
        # The sidebar's editable labels accept the same AX text operations as the search box.
        return bound.target.bundle_id == "com.apple.iCal" and (
            self._ax.text_attribute(element, "AXIdentifier") or ""
        ).startswith("calendarlist-title-field:")

    def keyboard_refusal(self, *, typing: bool) -> str | None:
        """Why Jarvis does not press keys in the target now: its focused element cannot be read, belongs to
        another app, or is a password field; and for ``typing``, why it does not type there: the element is
        not a known text field (a field whose role is not known may be a password field). Fails closed."""
        bound = self._target()
        with self._application(bound.pid) as app:
            focused = self._ax.element_attribute(app, FOCUSED_ELEMENT)
            if focused is None:
                return f"Jarvis cannot tell which field of {bound.target.name} has the focus, so it does not type there"
            try:
                if self._ax.pid(focused) != bound.pid:
                    return f"the focused field is not in {bound.target.name}, so Jarvis does not type there"
                if self._ax.text_attribute(focused, SUBROLE) == SECURE_SUBROLE:
                    return "a password field has the focus, so Jarvis does not type or press keys now"
                if self._calendar_name(bound, focused):
                    return "the calendar name has focus. Select the event or the toolbar Search field first"
                if typing and self._ax.text_attribute(focused, ROLE) not in TEXT_ROLES:
                    return f"the focused element of {bound.target.name} is not a text field Jarvis knows, so it does not type there"
            finally:
                self._ax.release(focused)
        return None

    # Input, on the bound target alone.

    def move(self, to: Point) -> None:
        """Nothing is posted: only Jarvis's own cursor moves."""
        self.last_via = "cursor"

    def click(self, at: Point, *, button: Button, count: int, modifiers: frozenset[Modifier]) -> None:
        if count not in (1, 2):
            raise DriverError(f"{count} clicks at once are not supported")
        bound = self._ready()
        if count == 1 and not modifiers and self._click_by_accessibility(bound, at, button):
            self.last_via = "accessibility"
            return
        window = self._window_id(bound)
        flags = flags_of(modifiers)
        self._mouse(bound.pid, window, MOUSE_MOVED, at, "left", flags)
        for state in range(1, count + 1):
            self._button(bound.pid, window, button, at, flags, down=True, click_state=state)
            self._button(bound.pid, window, button, at, flags, down=False, click_state=state)
        self.last_via = "events"

    def drag(self, start: Point, end: Point, *, modifiers: frozenset[Modifier], stop: threading.Event) -> None:
        bound = self._ready()
        window = self._window_id(bound)
        flags = flags_of(modifiers)
        self._mouse(bound.pid, window, MOUSE_MOVED, start, "left", flags)
        self._button(bound.pid, window, "left", start, flags, down=True, click_state=1)
        at = start
        try:
            for step in range(1, DRAG_STEPS + 1):
                self._sleep(DRAG_STEP_S)
                if stop.is_set():
                    break
                fraction = step / DRAG_STEPS
                at = Point(start.x + (end.x - start.x) * fraction, start.y + (end.y - start.y) * fraction)
                self._mouse(bound.pid, window, LEFT_MOUSE_DRAGGED, at, "left", flags)
        finally:
            self._button(bound.pid, window, "left", at, flags, down=False, click_state=1)
        self.last_via = "events"

    def scroll(self, at: Point, *, direction: ScrollDirection, amount: int, modifiers: frozenset[Modifier]) -> None:
        bound = self._ready()
        vertical = {"up": amount, "down": -amount}.get(direction, 0)
        horizontal = {"left": amount, "right": -amount}.get(direction, 0)
        self._quartz.post_scroll(bound.pid, at, vertical, horizontal, flags_of(modifiers))
        self.last_via = "events"

    def type_text(self, text: str, *, stop: threading.Event) -> None:
        bound = self._ready()
        if stop.is_set():
            return
        if text not in ("\n", "\t") and self._insert_by_accessibility(bound, text):
            self.last_via = "accessibility"
            return
        for index, character in enumerate(text):
            if index:
                self._sleep(TYPE_INTERVAL_S)
            if stop.is_set():
                return
            if character == "\n":
                self._tap(bound.pid, RETURN_KEY, 0)
            elif character == "\t":
                self._tap(bound.pid, TAB_KEY, 0)
            else:
                self._tap(bound.pid, UNICODE_KEY, 0, character)
        self.last_via = "events"

    def key(self, combo: KeyCombo) -> None:
        bound = self._ready()
        pressed: list[tuple[int, int]] = []
        flags = 0
        try:
            for modifier in ("ctrl", "alt", "shift", "cmd"):
                if modifier in combo.modifiers:
                    flags |= FLAG_MASKS[modifier]
                    self._key(bound.pid, MODIFIER_KEY_CODES[modifier], True, flags)
                    pressed.append((MODIFIER_KEY_CODES[modifier], FLAG_MASKS[modifier]))
            self._tap(bound.pid, combo.code, flags)
        finally:
            for code, mask in reversed(pressed):
                flags &= ~mask
                self._key(bound.pid, code, False, flags)
        self.last_via = "events"

    def release_all(self) -> None:
        with self._lock:
            buttons = dict(self._held_buttons)
            keys = dict(self._held_keys)
        failures: list[DriverError] = []
        for button, (pid, window, at) in buttons.items():
            try:
                self._button(pid, window, button, at, 0, down=False, click_state=1)
            except DriverError as exc:
                failures.append(exc)
        for code, pid in keys.items():
            try:
                self._key(pid, code, False, 0)
            except DriverError as exc:
                failures.append(exc)
        if failures:
            raise failures[0]

    # Internals.

    def _target(self) -> _Bound:
        if self._bound is None:
            raise DriverError("the background driver has no target app")
        return self._bound

    def _ready(self) -> _Bound:
        bound = self._target()
        if not self._quartz.accessibility_granted():
            raise DriverError(NO_ACCESSIBILITY)
        self.last_via = None
        return bound

    def _window_id(self, bound: _Bound) -> int:
        info = self._front_window(bound.pid)
        if info is None:
            raise DriverError(f"{bound.target.name} has no window on screen")
        return info.window_id

    @contextmanager
    def _application(self, pid: int) -> Iterator[int]:
        app = self._ax.application(pid)
        try:
            yield app
        finally:
            self._ax.release(app)

    def _click_by_accessibility(self, bound: _Bound, at: Point, button: Button) -> bool:
        """A plain left click pressed or focused through accessibility, or a plain right click shown as a
        menu; False when accessibility cannot do it here."""
        with self._application(bound.pid) as app:
            element = self._ax.element_at(app, at)
            held: list[int] = []
            try:
                while element is not None and len(held) <= MAX_PARENTS:
                    held.append(element)
                    if self._ax.pid(element) != bound.pid:
                        return False  # not the target's element: the events below go to the target only
                    if self._calendar_name(bound, element):
                        # Select the row normally. AXFocused would instead start renaming it.
                        return False
                    done = self._act_on(element, button)
                    if done is not None:
                        if (bound.target.bundle_id == "com.apple.iCal" and done == "pressed"
                                and (self._ax.text_attribute(element, "AXRoleDescription") or "").casefold() == "event"):
                            self._close_event_details(app, bound.pid)
                        log.info("background %s by accessibility (%s)", "click" if button == "left" else "right-click", done)
                        return True
                    element = self._ax.element_attribute(element, PARENT)
                if element is not None and element not in held:
                    held.append(element)
            finally:
                for ref in held:
                    self._ax.release(ref)
        return False

    def _close_event_details(self, app: int, pid: int) -> None:
        """AXPress on an event opens details. A plain click should leave the event selected."""
        for _ in range(8):
            self._sleep(0.05)
            focus = self._ax.element_attribute(app, FOCUSED_ELEMENT)
            if focus is None:
                continue
            try:
                if self._ax.pid(focus) != pid:
                    return
                if self._ax.text_attribute(focus, ROLE) == "AXPopover":
                    if "AXCancel" in self._ax.actions(focus):
                        self._ax.perform(focus, "AXCancel")
                    return
            finally:
                self._ax.release(focus)

    def _act_on(self, element: int, button: Button) -> Pressed | Literal["menu"] | None:
        actions = self._ax.actions(element)
        if button == "right":
            return "menu" if SHOW_MENU in actions and self._ax.perform(element, SHOW_MENU) else None
        if self._ax.text_attribute(element, ROLE) in TEXT_ROLES and self._ax.settable(element, FOCUSED):
            return "focused" if self._ax.set_true(element, FOCUSED) else None
        if PRESS in actions:
            return "pressed" if self._ax.perform(element, PRESS) else None
        return None

    def _insert_by_accessibility(self, bound: _Bound, text: str) -> bool:
        """``text`` inserted at the caret of the target's focused element, when it lets accessibility
        set its selected text; False otherwise (the caller types it as key events)."""
        with self._application(bound.pid) as app:
            focused = self._ax.element_attribute(app, FOCUSED_ELEMENT)
            if focused is None:
                return False
            try:
                if self._ax.pid(focused) != bound.pid or not self._ax.settable(focused, SELECTED_TEXT):
                    return False
                if self._calendar_name(bound, focused):
                    raise DriverError("the calendar name has focus")
                return self._ax.set_text(focused, SELECTED_TEXT, text)
            finally:
                self._ax.release(focused)

    def _wait(self, read: Callable[[], Any], seconds: float, stop: threading.Event) -> Any:
        end = self._clock() + seconds
        while True:
            value = read()
            if value is not None or stop.is_set() or self._clock() >= end:
                return value
            self._sleep(POLL_S)

    def _mouse(self, pid: int, window: int, kind: int, at: Point, button: Button, flags: int, click_state: int = 0) -> None:
        self._quartz.post_mouse(pid, window, kind, at, MOUSE_BUTTON[button], flags, click_state)

    def _button(self, pid: int, window: int, button: Button, at: Point, flags: int, *, down: bool, click_state: int) -> None:
        if down:
            with self._lock:
                self._held_buttons[button] = (pid, window, at)
        self._mouse(pid, window, MOUSE_DOWN[button] if down else MOUSE_UP[button], at, button, flags, click_state)
        if not down:
            with self._lock:
                self._held_buttons.pop(button, None)

    def _tap(self, pid: int, code: int, flags: int, text: str | None = None) -> None:
        self._key(pid, code, True, flags, text)
        self._key(pid, code, False, flags, text)

    def _key(self, pid: int, code: int, down: bool, flags: int, text: str | None = None) -> None:
        if down:
            with self._lock:
                self._held_keys[code] = pid
        self._quartz.post_key(pid, code, down, flags, text)
        if not down:
            with self._lock:
                self._held_keys.pop(code, None)

    def _pid_of(self, bundle_id: str) -> int | None:
        """The process of the running app with ``bundle_id``; None when it does not run (or runs twice)."""
        found = self._lsappinfo("find", f"bundleid={bundle_id}")
        asns = [] if found is None else _ASN_ANY.findall(found)
        targets = [target for target in (self._info(asn + ":") for asn in asns) if target is not None and target.bundle_id == bundle_id]
        return targets[0].pid if len(targets) == 1 else None

    def _running_named(self, name: str) -> ControlTarget | None:
        found = self._lsappinfo("find", f"name={name}")
        asns = [] if found is None else _ASN_ANY.findall(found)
        targets = [target for target in (self._info(asn + ":") for asn in asns) if target is not None]
        return targets[0] if len(targets) == 1 else None

