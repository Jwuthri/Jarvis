"""The real driver of control jobs on macOS: Quartz through ctypes, and three system tools.

``QuartzReader``, ``QuartzEvents`` and ``Quartz`` (and, for background mode, ``macos_background``) are
the bindings for input and display geometry. Their names and constants come
from the macOS SDK headers:

- CoreGraphics: CGMainDisplayID and CGDisplayBounds (CGDirectDisplay.h) for the main display's size in
  points; CGPreflightScreenCaptureAccess (CGWindow.h), which checks Screen Recording without prompting;
  CGEventCreate and CGEventGetLocation (CGEvent.h) for the pointer; CGEventCreateMouseEvent,
  CGEventCreateKeyboardEvent, CGEventCreateScrollWheelEvent2 (the form that is not variadic),
  CGEventSetFlags, CGEventSetIntegerValueField, CGEventKeyboardSetUnicodeString and CGEventPost (CGEvent.h)
  to post events at kCGHIDEventTap.
- CGEventTypes.h: kCGEventLeftMouseDown 1, kCGEventLeftMouseUp 2, kCGEventRightMouseDown 3,
  kCGEventRightMouseUp 4, kCGEventMouseMoved 5, kCGEventLeftMouseDragged 6 (the NX_* values of
  IOLLEvent.h); kCGMouseButtonLeft 0, kCGMouseButtonRight 1; kCGMouseEventClickState 1;
  kCGScrollEventUnitLine 1; kCGHIDEventTap 0; the flag masks shift 0x20000, control 0x40000,
  alternate 0x80000 and command 0x100000 (NX_*MASK in IOLLEvent.h).
- ApplicationServices (HIServices): AXIsProcessTrusted, which checks Accessibility without prompting.
- Carbon (HIToolbox): IsSecureEventInputEnabled, true while any process has secure keyboard entry on.
- CoreFoundation: CFRelease for the events created here.

Nothing here prompts for a permission: the request functions (CGRequestScreenCaptureAccess,
AXIsProcessTrustedWithOptions with the prompt option) are never called. Every input method first
checks that Accessibility is still granted, and every screenshot that Screen Recording is, because
without them macOS drops posted events and captures only the desktop picture, without an error.

``MacScreen`` holds the reads alone, on a ``QuartzReader`` that binds no input function: a dry run is
built on it. ``MacDriver`` adds the mouse and keyboard on a ``Quartz``. ``MacScreen`` uses ScreenCaptureKit in
memory. For explicit PNG saves and as a fallback it uses ``screencapture`` and ``sips`` with a private
0700 temporary folder. It asks ``lsappinfo`` for the frontmost application.
"""

from __future__ import annotations

import ctypes
import logging
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from jarvis.control import native_capture
from jarvis.control.driver import Button, DriverError, Screenshot, ScrollDirection
from jarvis.control.geometry import ImageSize, Point, ScreenSize, fits_model, jpeg_size
from jarvis.control.keys import MODIFIER_KEY_CODES, KeyCombo, Modifier

log = logging.getLogger(__name__)

SCREENCAPTURE = "/usr/sbin/screencapture"
SIPS = "/usr/bin/sips"
LSAPPINFO = "/usr/bin/lsappinfo"
SYSTEM_TOOLS = (SCREENCAPTURE, SIPS, LSAPPINFO)

JPEG_QUALITY = 80  # sips formatOptions, a percentage
TOOL_TIMEOUT_S = 15.0  # screencapture and sips
LSAPPINFO_TIMEOUT_S = 3.0
DRAG_STEPS = 12
DRAG_STEP_S = 0.015
TYPE_INTERVAL_S = 0.008  # between typed characters, so that slow applications keep up

_CORE_GRAPHICS = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
_CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_APPLICATION_SERVICES = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
_CARBON = "/System/Library/Frameworks/Carbon.framework/Carbon"

MOUSE_DOWN = {"left": 1, "right": 3}
MOUSE_UP = {"left": 2, "right": 4}
MOUSE_BUTTON = {"left": 0, "right": 1}
MOUSE_MOVED = 5
LEFT_MOUSE_DRAGGED = 6
CLICK_STATE_FIELD = 1
SCROLL_UNIT_LINE = 1
HID_EVENT_TAP = 0
FLAG_MASKS: dict[Modifier, int] = {"shift": 0x20000, "ctrl": 0x40000, "alt": 0x80000, "cmd": 0x100000}
RETURN_KEY = 0x24  # kVK_Return
TAB_KEY = 0x30  # kVK_Tab
UNICODE_KEY = 0x00  # the key code of a typed character; the event's Unicode string is what applications read

NO_ACCESSIBILITY = "Accessibility is not granted to Jarvis any more, so macOS would drop its input"
NO_SCREEN_RECORDING = "Screen Recording is not granted to Jarvis any more, so the screen cannot be seen"

_ASN = re.compile(r"ASN:0x[0-9a-fA-F]+-0x[0-9a-fA-F]+:")
_BUNDLE_ID = re.compile(r'(?:bundleID|"CFBundleIdentifier")="([^"\n]+)"')


def flags_of(modifiers: frozenset[Modifier]) -> int:
    flags = 0
    for modifier in modifiers:
        flags |= FLAG_MASKS[modifier]
    return flags


def parse_front_asn(output: str) -> str | None:
    """The application serial number in ``lsappinfo front`` output, or None."""
    match = _ASN.search(output)
    return match.group(0) if match else None


def parse_bundle_id(output: str) -> str | None:
    """The bundle id in ``lsappinfo info -only bundleid`` output, or None."""
    match = _BUNDLE_ID.search(output)
    return match.group(1) if match else None


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_ = [("origin", _CGPoint), ("size", _CGSize)]


@dataclass(frozen=True, slots=True)
class Frameworks:
    """The loaded frameworks the bindings take their functions from; a seam for tests."""

    core_graphics: Any
    core_foundation: Any
    application_services: Any
    carbon: Any


def load_frameworks() -> Frameworks:
    """Load the four frameworks. Loading has no side effect."""
    return Frameworks(
        ctypes.CDLL(_CORE_GRAPHICS), ctypes.CDLL(_CORE_FOUNDATION), ctypes.CDLL(_APPLICATION_SERVICES), ctypes.CDLL(_CARBON)
    )


class QuartzReader:
    """The ctypes bindings of the reads, none with a side effect. No function that creates or posts an
    input event is bound here, so a dry run built on this cannot post one."""

    def __init__(self, frameworks: Frameworks | None = None) -> None:
        # Only the bound functions are kept, not the frameworks they come from.
        frameworks = load_frameworks() if frameworks is None else frameworks
        cg, cf = frameworks.core_graphics, frameworks.core_foundation
        void_p, u32 = ctypes.c_void_p, ctypes.c_uint32
        self._main_display = _fn(cg.CGMainDisplayID, u32, [])
        self._display_bounds = _fn(cg.CGDisplayBounds, _CGRect, [u32])
        self._preflight_capture = _fn(cg.CGPreflightScreenCaptureAccess, ctypes.c_bool, [])
        self._ax_trusted = _fn(frameworks.application_services.AXIsProcessTrusted, ctypes.c_ubyte, [])
        self._secure_input = _fn(frameworks.carbon.IsSecureEventInputEnabled, ctypes.c_ubyte, [])
        self._release = _fn(cf.CFRelease, None, [void_p])
        self._create = _fn(cg.CGEventCreate, void_p, [void_p])
        self._location = _fn(cg.CGEventGetLocation, _CGPoint, [void_p])

    # Reads without side effects.

    def screen_capture_granted(self) -> bool:
        return bool(self._preflight_capture())

    def accessibility_granted(self) -> bool:
        return bool(self._ax_trusted())

    def secure_input(self) -> bool:
        return bool(self._secure_input())

    def main_display_size(self) -> ScreenSize:
        bounds = self._display_bounds(self._main_display())
        return ScreenSize(bounds.size.width, bounds.size.height)

    def pointer(self) -> Point:
        event = self._create(None)
        if not event:
            raise DriverError("the pointer position could not be read")
        try:
            location = self._location(event)
        finally:
            self._release(event)
        return Point(location.x, location.y)


class QuartzEvents(QuartzReader):
    """The reads, and the bindings that create input events. Nothing here posts an event: ``Quartz`` adds
    the post at the HID event tap, ``macos_background.PidQuartz`` the post to one process."""

    def __init__(self, frameworks: Frameworks | None = None) -> None:
        frameworks = load_frameworks() if frameworks is None else frameworks
        super().__init__(frameworks)
        cg = frameworks.core_graphics
        void_p, u32 = ctypes.c_void_p, ctypes.c_uint32
        self._mouse_event = _fn(cg.CGEventCreateMouseEvent, void_p, [void_p, u32, _CGPoint, u32])
        self._key_event = _fn(cg.CGEventCreateKeyboardEvent, void_p, [void_p, ctypes.c_uint16, ctypes.c_bool])
        self._scroll_event = _fn(
            cg.CGEventCreateScrollWheelEvent2, void_p, [void_p, u32, u32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]
        )
        self._set_flags = _fn(cg.CGEventSetFlags, None, [void_p, ctypes.c_uint64])
        self._set_field = _fn(cg.CGEventSetIntegerValueField, None, [void_p, u32, ctypes.c_int64])
        self._set_text = _fn(cg.CGEventKeyboardSetUnicodeString, None, [void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_uint16)])

    def _mouse(self, kind: int, at: Point, button: int, click_state: int) -> tuple[Any, Callable[[], None]]:
        """A new mouse event and the setter of its extra fields."""
        event = self._mouse_event(None, kind, _CGPoint(at.x, at.y), button)

        def extra() -> None:
            if click_state:
                self._set_field(event, CLICK_STATE_FIELD, click_state)

        return event, extra

    def _key(self, code: int, down: bool, text: str | None) -> tuple[Any, Callable[[], None]]:
        """A new keyboard event and the setter of its typed text."""
        event = self._key_event(None, code, down)

        def extra() -> None:
            if text is not None:
                units = text.encode("utf-16-le")
                count = len(units) // 2
                self._set_text(event, count, (ctypes.c_uint16 * count).from_buffer_copy(units))

        return event, extra

    def _scroll(self, vertical: int, horizontal: int) -> Any:
        return self._scroll_event(None, SCROLL_UNIT_LINE, 2, vertical, horizontal, 0)

    def _send(self, event: Any, flags: int, extra: Callable[[], None], post: Callable[[Any], None]) -> None:
        if not event:
            raise DriverError("Quartz could not create an input event")
        try:
            # Always set, so that a modifier the user holds does not change what Jarvis posts.
            self._set_flags(event, flags)
            extra()
            post(event)
        finally:
            self._release(event)


class Quartz(QuartzEvents):
    """The bindings of drive mode: they post input events at the HID event tap, as the user's own mouse
    and keyboard would; only the post_* methods change anything."""

    def __init__(self, frameworks: Frameworks | None = None) -> None:
        frameworks = load_frameworks() if frameworks is None else frameworks
        super().__init__(frameworks)
        self._post = _fn(frameworks.core_graphics.CGEventPost, None, [ctypes.c_uint32, ctypes.c_void_p])

    def post_mouse(self, kind: int, at: Point, button: int, flags: int, click_state: int = 0) -> None:
        event, extra = self._mouse(kind, at, button, click_state)
        self._send(event, flags, extra, self._at_hid_tap)

    def post_key(self, code: int, down: bool, flags: int, text: str | None = None) -> None:
        event, extra = self._key(code, down, text)
        self._send(event, flags, extra, self._at_hid_tap)

    def post_scroll(self, vertical: int, horizontal: int, flags: int) -> None:
        self._send(self._scroll(vertical, horizontal), flags, _nothing, self._at_hid_tap)

    def _at_hid_tap(self, event: Any) -> None:
        self._post(HID_EVENT_TAP, event)


def _nothing() -> None:
    return None


def _fn(function: Any, restype: Any, argtypes: list[Any]) -> Any:
    function.restype = restype
    function.argtypes = argtypes
    return function


Runner = Callable[..., subprocess.CompletedProcess[Any]]


class MacScreen:
    """The ScreenReader of the main display of this Mac: it reads and never posts an event. ``quartz``
    (a QuartzReader by default), ``run`` and ``temp_root`` are seams for tests."""

    def __init__(self, quartz: Any = None, *, run: Runner = subprocess.run, temp_root: Path | None = None) -> None:
        self._quartz = QuartzReader() if quartz is None else quartz
        self._run = run
        self._temp_root = temp_root
        # An injected runner owns all capture operations (including in hardware-free tests).
        self._filters = native_capture.WindowFilter()
        self._scale_png = native_capture.scale_png if run is subprocess.run else None
        self._native = partial(native_capture.capture, filters=self._filters) if run is subprocess.run else None

    def screen_size(self) -> ScreenSize:
        return self._quartz.main_display_size()

    def pointer(self) -> Point:
        return self._quartz.pointer()

    def secure_input(self) -> bool:
        return self._quartz.secure_input()

    def frontmost_app(self) -> str | None:
        try:
            front = self._run([LSAPPINFO, "front"], **_quiet(LSAPPINFO_TIMEOUT_S))
            asn = parse_front_asn(front.stdout) if front.returncode == 0 else None
            if asn is None:
                return None
            info = self._run([LSAPPINFO, "info", "-only", "bundleid", asn], **_quiet(LSAPPINFO_TIMEOUT_S))
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("the frontmost application could not be read: %s", type(exc).__name__)
            return None
        return parse_bundle_id(info.stdout) if info.returncode == 0 else None

    def screenshot(self, long_edge: int) -> Screenshot:
        return Screenshot(*self._capture(None, long_edge))

    def _capture(self, window_id: int | None, long_edge: int, keep: Path | None = None) -> tuple[bytes, ImageSize]:
        """One window by ID or the main display (None), as a scaled JPEG and its size.
        With ``keep``, save the full-size PNG too (take_screenshot)."""
        if not self._quartz.screen_capture_granted():
            self._filters.bind(None)
            raise DriverError(NO_SCREEN_RECORDING)
        if keep is None and self._native is not None:
            try:
                return self._native(window_id, long_edge, JPEG_QUALITY)
            except native_capture.OffscreenWindow:
                self._filters.bind(None)
                if not self._quartz.screen_capture_granted():
                    raise DriverError(NO_SCREEN_RECORDING) from None
            except Exception as exc:
                self._filters.bind(None)
                # A missing framework or stuck callback should not slow down every subsequent step.
                if isinstance(exc, (ImportError, AttributeError, TimeoutError)):
                    self._native = None
                log.warning("ScreenCaptureKit unavailable (%s), using screencapture", type(exc).__name__)
                if not self._quartz.screen_capture_granted():
                    raise DriverError(NO_SCREEN_RECORDING) from None
        what = ["-m"] if window_id is None else ["-o", "-l", str(window_id)]
        try:
            folder = Path(tempfile.mkdtemp(prefix="jarvis-screen-", dir=self._temp_root))
        except OSError as exc:
            raise DriverError(f"no private folder for the screenshot ({type(exc).__name__})") from None
        raw, small = keep or folder / "screen.png", folder / "screen.jpg"
        try:
            folder.chmod(0o700)
            self._tool([SCREENCAPTURE, "-x", *what, "-t", "png", str(raw)], "screencapture")
            if keep is None and self._scale_png is not None:
                try:
                    return self._scale_png(str(raw), long_edge, JPEG_QUALITY)
                except Exception as exc:
                    log.warning("ImageIO unavailable (%s), using sips", type(exc).__name__)
                    self._scale_png = None
            self._tool(
                [SIPS, "-s", "format", "jpeg", "-s", "formatOptions", str(JPEG_QUALITY), "-Z", str(long_edge), str(raw), "--out", str(small)],
                "sips",
            )
            if keep is None:
                raw.unlink()
            data = small.read_bytes()
            small.unlink()
        except OSError as exc:
            raise DriverError(f"the screenshot could not be made ({type(exc).__name__})") from None
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            if folder.exists():
                log.error("the screenshot folder %s could not be removed", folder)
        try:
            size = jpeg_size(data)
        except ValueError as exc:
            raise DriverError(f"the screenshot could not be read ({exc})") from None
        if not fits_model(size):
            raise DriverError(f"the screenshot is {size.width}x{size.height} pixels, more than the model takes")
        return data, size

    def _tool(self, args: list[str], name: str) -> None:
        try:
            done = self._run(args, **_quiet(TOOL_TIMEOUT_S))
        except subprocess.TimeoutExpired:
            raise DriverError(f"{name} did not finish within {TOOL_TIMEOUT_S:g} seconds") from None
        except (OSError, subprocess.SubprocessError) as exc:
            raise DriverError(f"{name} could not run ({type(exc).__name__})") from None
        if done.returncode != 0:
            raise DriverError(f"{name} failed with exit code {done.returncode}")


class MacDriver(MacScreen):
    """The Driver of the main display of this Mac: the reads of MacScreen, and the mouse and keyboard.
    ``quartz`` (a Quartz by default), ``run``, ``sleep`` and ``temp_root`` are seams for tests."""

    def __init__(
        self,
        quartz: Any = None,
        *,
        run: Runner = subprocess.run,
        sleep: Callable[[float], None] = time.sleep,
        temp_root: Path | None = None,
    ) -> None:
        super().__init__(Quartz() if quartz is None else quartz, run=run, temp_root=temp_root)
        self._sleep = sleep
        self._lock = threading.Lock()  # guards the held sets: release_all may run in another thread
        self._held_buttons: dict[Button, Point] = {}
        self._held_keys: set[int] = set()

    # Input.

    def move(self, to: Point) -> None:
        self._require_accessibility()
        self._quartz.post_mouse(MOUSE_MOVED, to, MOUSE_BUTTON["left"], 0)

    def click(self, at: Point, *, button: Button, count: int, modifiers: frozenset[Modifier]) -> None:
        if count not in (1, 2):
            raise DriverError(f"{count} clicks at once are not supported")
        self._require_accessibility()
        flags = flags_of(modifiers)
        self._quartz.post_mouse(MOUSE_MOVED, at, MOUSE_BUTTON["left"], flags)
        for state in range(1, count + 1):
            self._button(button, at, flags, down=True, click_state=state)
            self._button(button, at, flags, down=False, click_state=state)

    def drag(self, start: Point, end: Point, *, modifiers: frozenset[Modifier], stop: threading.Event) -> None:
        self._require_accessibility()
        flags = flags_of(modifiers)
        self._quartz.post_mouse(MOUSE_MOVED, start, MOUSE_BUTTON["left"], flags)
        self._button("left", start, flags, down=True, click_state=1)
        at = start
        try:
            for step in range(1, DRAG_STEPS + 1):
                self._sleep(DRAG_STEP_S)
                if stop.is_set():
                    break
                fraction = step / DRAG_STEPS
                at = Point(start.x + (end.x - start.x) * fraction, start.y + (end.y - start.y) * fraction)
                self._quartz.post_mouse(LEFT_MOUSE_DRAGGED, at, MOUSE_BUTTON["left"], flags)
                with self._lock:
                    if "left" in self._held_buttons:
                        self._held_buttons["left"] = at
        finally:
            self._button("left", at, flags, down=False, click_state=1)

    def scroll(self, at: Point, *, direction: ScrollDirection, amount: int, modifiers: frozenset[Modifier]) -> None:
        self._require_accessibility()
        flags = flags_of(modifiers)
        self._quartz.post_mouse(MOUSE_MOVED, at, MOUSE_BUTTON["left"], flags)
        # Line units: wheel 1 is vertical, wheel 2 horizontal; a positive value scrolls up or left.
        vertical = {"up": amount, "down": -amount}.get(direction, 0)
        horizontal = {"left": amount, "right": -amount}.get(direction, 0)
        self._quartz.post_scroll(vertical, horizontal, flags)

    def type_text(self, text: str, *, stop: threading.Event) -> None:
        self._require_accessibility()
        for index, character in enumerate(text):
            if index:
                self._sleep(TYPE_INTERVAL_S)
            if stop.is_set():
                return
            if character == "\n":
                self._tap(RETURN_KEY, 0)
            elif character == "\t":
                self._tap(TAB_KEY, 0)
            else:
                self._tap(UNICODE_KEY, 0, character)

    def key(self, combo: KeyCombo) -> None:
        self._require_accessibility()
        self._press(combo)

    def release_all(self) -> None:
        with self._lock:
            buttons = dict(self._held_buttons)
            keys = set(self._held_keys)
        # Every release is tried; the first failure is raised after the others.
        failures: list[DriverError] = []
        for button, at in buttons.items():
            try:
                self._button(button, at, 0, down=False, click_state=1)
            except DriverError as exc:
                failures.append(exc)
        for code in keys:
            try:
                self._key(code, False, 0)
            except DriverError as exc:
                failures.append(exc)
        if failures:
            raise failures[0]

    # Internals.

    def _require_accessibility(self) -> None:
        if not self._quartz.accessibility_granted():
            raise DriverError(NO_ACCESSIBILITY)

    def _press(self, combo: KeyCombo) -> None:
        """Modifiers down in a fixed order, the key down and up, then the modifiers up in reverse; every
        key pressed here is released before this returns."""
        pressed: list[tuple[int, int]] = []  # (code, the flags while it is down)
        flags = 0
        try:
            for modifier in ("ctrl", "alt", "shift", "cmd"):
                if modifier in combo.modifiers:
                    flags |= FLAG_MASKS[modifier]
                    self._key(MODIFIER_KEY_CODES[modifier], True, flags)
                    pressed.append((MODIFIER_KEY_CODES[modifier], FLAG_MASKS[modifier]))
            self._tap(combo.code, flags)
        finally:
            for code, mask in reversed(pressed):
                flags &= ~mask
                self._key(code, False, flags)

    def _tap(self, code: int, flags: int, text: str | None = None) -> None:
        self._key(code, True, flags, text)
        self._key(code, False, flags, text)

    def _key(self, code: int, down: bool, flags: int, text: str | None = None) -> None:
        # Held from before the key-down is posted until its key-up was posted, so release_all can end it.
        if down:
            with self._lock:
                self._held_keys.add(code)
        self._quartz.post_key(code, down, flags, text)
        if not down:
            with self._lock:
                self._held_keys.discard(code)

    def _button(self, button: Button, at: Point, flags: int, *, down: bool, click_state: int) -> None:
        if down:
            with self._lock:
                self._held_buttons[button] = at
        self._quartz.post_mouse(MOUSE_DOWN[button] if down else MOUSE_UP[button], at, MOUSE_BUTTON[button], flags, click_state)
        if not down:
            with self._lock:
                self._held_buttons.pop(button, None)


def _quiet(timeout: float) -> dict[str, Any]:
    return {"stdin": subprocess.DEVNULL, "capture_output": True, "text": True, "timeout": timeout, "check": False}
