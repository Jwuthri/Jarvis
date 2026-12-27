"""MacBackgroundDriver with stand-ins for accessibility, the window list, the per-process poster and the
system tools; and the ctypes bindings checked against a recording stand-in for the frameworks.

No real accessibility call, event, window list, screenshot or system tool runs here.
"""

import subprocess
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock
from typing import Any

from jarvis.control.driver import DriverError, WindowArea
from jarvis.control.geometry import ImageSize, Point, ScreenSize
from jarvis.control.keys import parse_combo
from jarvis.control.macos import LSAPPINFO, SCREENCAPTURE, SIPS, Frameworks, Quartz, QuartzEvents
from jarvis.control.macos_background import (
    FOCUSED,
    OPEN,
    PRESS,
    SECURE_SUBROLE,
    SELECTED_TEXT,
    SHOW_MENU,
    WINDOW_THAT_CAN_HANDLE_FIELD,
    WINDOW_UNDER_POINTER_FIELD,
    Accessibility,
    AccessibilityDenied,
    MacBackgroundDriver,
    MacFrontScreen,
    PidQuartz,
    WindowInfo,
)
from jarvis.control.target import ControlTarget, TargetError

from tests.unit.test_control_geometry import jpeg

PID = 501
OTHER_PID = 777
NOTES = ControlTarget("com.apple.Notes", "Notes", PID)
WINDOW = WindowArea(4711, Point(300.0, 80.0), ScreenSize(900.0, 640.0))
MOUSE_MOVED, LEFT_DOWN, LEFT_UP, RIGHT_DOWN, RIGHT_UP, DRAGGED = 5, 1, 2, 3, 4, 6


class FakeQuartz:
    """The per-process poster and the reads: records every event with the process it went to."""

    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []
        self.trusted = True

    def screen_capture_granted(self) -> bool:
        return True

    def accessibility_granted(self) -> bool:
        return self.trusted

    def post_mouse(self, pid: int, window_id: int, kind: int, at: Point, button: int, flags: int, click_state: int = 0) -> None:
        self.events.append(("mouse", pid, window_id, kind, at.x, at.y, button, flags, click_state))

    def post_key(self, pid: int, code: int, down: bool, flags: int, text: str | None = None) -> None:
        self.events.append(("key", pid, code, down, flags, text))

    def post_scroll(self, pid: int, at: Point, vertical: int, horizontal: int, flags: int) -> None:
        self.events.append(("scroll", pid, at.x, at.y, vertical, horizontal, flags))


class FakeAccessibility:
    """Elements are ints; ``tree`` holds their pid, role, subrole, actions, parent and settable attributes.
    Every handle it hands out is counted, and must be released."""

    def __init__(self) -> None:
        self.tree: dict[int, dict[str, Any]] = {}
        self.main_window: WindowArea | None = None
        self.at: int | None = None  # the element under any point
        self.focused: int | None = None
        self.performed: list[tuple[int, str]] = []
        self.set: list[tuple[int, str, Any]] = []
        self.handed: list[int] = []
        self.released: list[int] = []
        self.denied = False
        self.refuse_set = False

    def element(self, ref: int, *, pid: int = PID, role: str = "AXGroup", subrole: str | None = None,
                actions: tuple[str, ...] = (), parent: int | None = None, settable: tuple[str, ...] = ()) -> int:
        self.tree[ref] = {"pid": pid, "role": role, "subrole": subrole, "actions": list(actions), "parent": parent, "settable": set(settable)}
        return ref

    def _hand(self, ref: int | None) -> int | None:
        if ref is not None:
            self.handed.append(ref)
        return ref

    def application(self, pid: int) -> int:
        if self.denied:
            raise AccessibilityDenied()
        return self._hand(-pid)  # type: ignore[return-value]

    def release(self, element: int) -> None:
        self.released.append(element)

    def main_window_bounds(self, app: int) -> tuple[Point, ScreenSize] | None:
        return None if self.main_window is None else (self.main_window.origin, self.main_window.size)

    def element_at(self, app: int, at: Point) -> int | None:
        return self._hand(self.at)

    def pid(self, element: int) -> int | None:
        return self.tree[element]["pid"]

    def text_attribute(self, element: int, name: str) -> str | None:
        return {"AXRole": self.tree[element]["role"], "AXSubrole": self.tree[element]["subrole"]}.get(name, self.tree[element].get(name))

    def element_attribute(self, element: int, name: str) -> int | None:
        if name == "AXFocusedUIElement":
            return self._hand(self.focused)
        if name == "AXParent":
            return self._hand(self.tree[element]["parent"])
        raise AssertionError(name)

    def actions(self, element: int) -> list[str]:
        return list(self.tree[element]["actions"])

    def perform(self, element: int, action: str) -> bool:
        self.performed.append((element, action))
        return True

    def settable(self, element: int, name: str) -> bool:
        return name in self.tree[element]["settable"]

    def set_true(self, element: int, name: str) -> bool:
        self.set.append((element, name, True))
        return not self.refuse_set

    def set_text(self, element: int, name: str, text: str) -> bool:
        self.set.append((element, name, text))
        return not self.refuse_set


class FakeWindows:
    def __init__(self) -> None:
        self.list = [
            WindowInfo(1, OTHER_PID, 0, 1.0, WindowArea(1, Point(0.0, 0.0), ScreenSize(1512.0, 982.0))),  # the user's window, in front
            WindowInfo(2, PID, 0, 1.0, WindowArea(2, Point(0.0, 0.0), ScreenSize(20.0, 20.0))),  # too small to be the working window
            WindowInfo(3, PID, 3, 1.0, WindowArea(3, Point(0.0, 0.0), ScreenSize(400.0, 400.0))),  # a floating panel
            WindowInfo(WINDOW.window_id, PID, 0, 1.0, WINDOW),
        ]
        self.other_spaces: list[WindowInfo] = []

    def windows(self, *, all_spaces: bool = False) -> list[WindowInfo]:
        return self.list + (self.other_spaces if all_spaces else [])


class Tools:
    """Plays lsappinfo, open, screencapture and sips."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.running: dict[str, int] = {"com.apple.Notes": PID}
        self.names = {"com.apple.Notes": "Notes", "com.apple.Safari": "Safari"}
        self.front = "com.apple.Safari"
        self.opens_as: int | None = PID

    def _asn(self, bundle_id: str) -> str:
        return f"ASN:0x0-0x{abs(hash(bundle_id)) % 0xFFFFF:x}"

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        assert kwargs["check"] is False and kwargs["stdin"] == subprocess.DEVNULL
        if args[0] == LSAPPINFO:
            return subprocess.CompletedProcess(args, 0, self._lsappinfo(args[1:]), "")
        if args[0] == OPEN:
            if self.opens_as is not None:
                self.running[args[-1]] = self.opens_as
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == SCREENCAPTURE:
            Path(args[-1]).write_bytes(b"\x89PNG\r\n\x1a\nPIXELS")
            return subprocess.CompletedProcess(args, 0, "", "")
        assert args[0] == SIPS
        Path(args[-1]).write_bytes(jpeg(900, 640))
        return subprocess.CompletedProcess(args, 0, "", "")

    def _lsappinfo(self, args: list[str]) -> str:
        if args == ["front"]:
            return self._asn(self.front) + ":\n"
        if args[0] == "find":
            key, _, value = args[1].partition("=")
            ids = [value] if key == "bundleid" else [bundle_id for bundle_id, name in self.names.items() if name == value]
            return "".join(f'{self._asn(bundle_id)}-"{self.names.get(bundle_id, "?")}":\n' for bundle_id in ids if bundle_id in self.running or bundle_id == self.front)
        assert args[:3] == ["info", "-only", "name,pid,bundleid"]
        for bundle_id in [*self.running, self.front]:
            if self._asn(bundle_id) + ":" == args[3]:
                pid = self.running.get(bundle_id, 900)
                return f'"{self.names.get(bundle_id, bundle_id)}" {args[3]} \n    bundleID="{bundle_id}"\n    pid = {pid} !cgsConnection\n'
        return "[ NULL ]\n"


class DriverFixture(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.quartz = FakeQuartz()
        self.ax = FakeAccessibility()
        self.windows = FakeWindows()
        self.tools = Tools()
        self.installed: dict[str, list[ControlTarget]] = {"notes": [ControlTarget("com.apple.Notes", "Notes")]}
        self.now = 0.0
        self.driver = MacBackgroundDriver(
            self.quartz, accessibility=self.ax, windows=self.windows, run=self.tools, sleep=self._sleep, clock=lambda: self.now,
            installed=lambda name: self.installed.get(name.casefold(), []), temp_root=Path(tmp.name),
        )
        self.stop = threading.Event()

    def _sleep(self, seconds: float) -> None:
        self.now += seconds

    def bound(self) -> None:
        self.assertEqual(self.driver.begin(NOTES, self.stop), NOTES)

    def assertBalanced(self) -> None:
        self.assertEqual(sorted(self.ax.handed), sorted(self.ax.released), "every accessibility handle is released")


class ToolbarMenuTest(unittest.TestCase):
    def test_only_one_enabled_menu_owned_by_the_same_window_is_eligible(self) -> None:
        ax = Mock()
        children = [20]
        ax._value.side_effect = lambda elem, key: nullcontext(children if key == "AXChildren" else 11)
        ax._cf.items.side_effect = lambda items: items
        ax._cf.equal.side_effect = lambda a, b: a == b
        ax._cf.retain.side_effect = lambda ref: ref
        ax.text_attribute.return_value = "AXMenuButton"
        ax.actions.return_value = ["AXPress"]
        ax.pid.return_value = PID

        def resolve(owner: int = 11) -> int | None:
            return Accessibility._toolbar_menu(ax, 10, owner, PID, Point(1, 2))

        self.assertEqual(resolve(), 20)
        self.assertIsNone(resolve(12))
        ax._available.return_value = False
        self.assertIsNone(resolve())
        ax._available.return_value = True
        children.append(21)
        self.assertIsNone(resolve())
        self.assertEqual(ax.release.call_count, 2)
        ax._contains.return_value = False
        self.assertIsNone(resolve())


class ClickTest(DriverFixture):
    def test_a_button_is_pressed_through_accessibility_and_no_event_is_posted(self) -> None:
        self.bound()
        self.ax.element(10, role="AXStaticText", parent=11)
        self.ax.element(11, role="AXButton", actions=(PRESS,))
        self.ax.at = 10
        self.driver.click(Point(400.0, 130.0), button="left", count=1, modifiers=frozenset())
        self.assertEqual(self.ax.performed, [(11, PRESS)])
        self.assertEqual(self.quartz.events, [])
        self.assertEqual(self.driver.last_via, "accessibility")
        self.assertBalanced()

    def test_a_calendar_event_gets_a_single_click_instead_of_opening_the_editor(self) -> None:
        self.tools.running["com.apple.iCal"] = PID
        self.tools.names["com.apple.iCal"] = "Calendar"
        self.driver.begin(ControlTarget("com.apple.iCal", "Calendar", PID), self.stop)
        self.ax.at = self.ax.element(10, role="AXStaticText", actions=(PRESS,))
        self.ax.tree[10]["AXRoleDescription"] = "Event"
        self.ax.focused = self.ax.element(11, role="AXPopover", actions=("AXCancel",))
        self.driver.click(Point(400.0, 130.0), button="left", count=1, modifiers=frozenset())
        self.assertEqual(self.ax.performed, [(10, PRESS), (11, "AXCancel")])
        self.assertFalse(self.quartz.events)
        self.assertBalanced()

    def test_calendar_sidebar_label_is_never_a_keyboard_target(self) -> None:
        self.tools.running["com.apple.iCal"] = PID
        self.tools.names["com.apple.iCal"] = "Calendar"
        self.driver.begin(ControlTarget("com.apple.iCal", "Calendar", PID), self.stop)
        self.ax.at = self.ax.focused = self.ax.element(10, role="AXTextField", settable=(FOCUSED, SELECTED_TEXT))
        self.ax.tree[10]["AXIdentifier"] = "calendarlist-title-field:Home"
        self.driver.click(Point(400.0, 130.0), button="left", count=1, modifiers=frozenset())
        for typing in (True, False):
            self.assertIn("calendar name", self.driver.keyboard_refusal(typing=typing))
        with self.assertRaisesRegex(DriverError, "calendar name"):
            self.driver.type_text("Planning", stop=self.stop)
        self.assertFalse(self.ax.set)
        self.ax.tree[10]["AXIdentifier"] = "ToolBarSearchField"
        self.assertIsNone(self.driver.keyboard_refusal(typing=True))
        self.assertBalanced()

    def test_a_text_field_gets_the_focus(self) -> None:
        self.bound()
        self.ax.element(10, role="AXTextField", settable=(FOCUSED,))
        self.ax.at = 10
        self.driver.click(Point(400.0, 130.0), button="left", count=1, modifiers=frozenset())
        self.assertEqual(self.ax.set, [(10, FOCUSED, True)])
        self.assertEqual(self.quartz.events, [])
        self.assertBalanced()

    def test_a_right_click_shows_the_menu(self) -> None:
        self.bound()
        self.ax.element(10, role="AXRow", actions=(SHOW_MENU, PRESS))
        self.ax.at = 10
        self.driver.click(Point(400.0, 130.0), button="right", count=1, modifiers=frozenset())
        self.assertEqual(self.ax.performed, [(10, SHOW_MENU)])
        self.assertEqual(self.quartz.events, [])

    def test_without_an_element_to_press_the_click_goes_to_the_target_process_alone(self) -> None:
        self.bound()
        self.ax.element(10, role="AXGroup", parent=11)
        self.ax.element(11, role="AXGroup", parent=None)
        self.ax.at = 10
        self.driver.click(Point(400.0, 130.0), button="left", count=1, modifiers=frozenset())
        self.assertEqual(self.quartz.events, [
            ("mouse", PID, WINDOW.window_id, MOUSE_MOVED, 400.0, 130.0, 0, 0, 0),
            ("mouse", PID, WINDOW.window_id, LEFT_DOWN, 400.0, 130.0, 0, 0, 1),
            ("mouse", PID, WINDOW.window_id, LEFT_UP, 400.0, 130.0, 0, 0, 1),
        ])
        self.assertEqual(self.driver.last_via, "events")
        self.assertBalanced()

    def test_the_climb_stops_after_four_parents(self) -> None:
        self.bound()
        for ref in range(10, 16):
            self.ax.element(ref, parent=ref + 1 if ref < 15 else None)
        self.ax.element(15, role="AXButton", actions=(PRESS,))
        self.ax.at = 10
        self.driver.click(Point(400.0, 130.0), button="left", count=1, modifiers=frozenset())
        self.assertEqual(self.ax.performed, [])  # 15 is five parents up
        self.assertEqual(self.driver.last_via, "events")
        self.assertBalanced()

    def test_an_element_of_another_app_is_never_pressed(self) -> None:
        self.bound()
        self.ax.element(10, pid=OTHER_PID, role="AXButton", actions=(PRESS,))
        self.ax.at = 10
        self.driver.click(Point(400.0, 130.0), button="left", count=1, modifiers=frozenset())
        self.assertEqual(self.ax.performed, [])
        self.assertEqual({event[1] for event in self.quartz.events}, {PID})
        self.assertBalanced()

    def test_double_clicks_and_modified_clicks_are_events(self) -> None:
        self.bound()
        self.ax.element(10, role="AXButton", actions=(PRESS,))
        self.ax.at = 10
        self.driver.click(Point(400.0, 130.0), button="left", count=2, modifiers=frozenset())
        self.driver.click(Point(400.0, 130.0), button="left", count=1, modifiers=frozenset({"cmd"}))
        self.assertEqual(self.ax.performed, [])
        states = [event[8] for event in self.quartz.events if event[3] in (LEFT_DOWN, LEFT_UP)]
        self.assertEqual(states, [1, 1, 2, 2, 1, 1])
        self.assertEqual(self.quartz.events[-1][7], 0x100000)

    def test_accessibility_refused_by_macos_fails_the_action(self) -> None:
        self.bound()
        self.ax.denied = True
        with self.assertRaises(DriverError):
            self.driver.click(Point(400.0, 130.0), button="left", count=1, modifiers=frozenset())
        self.assertEqual(self.quartz.events, [])

    def test_input_needs_accessibility_and_a_bound_target(self) -> None:
        with self.assertRaisesRegex(DriverError, "no target app"):
            self.driver.click(Point(400.0, 130.0), button="left", count=1, modifiers=frozenset())
        self.bound()
        self.quartz.trusted = False
        with self.assertRaisesRegex(DriverError, "Accessibility is not granted"):
            self.driver.key(parse_combo("Return"))
        self.assertEqual(self.quartz.events, [])

    def test_drag_scroll_and_release_go_to_the_target(self) -> None:
        self.bound()
        self.driver.drag(Point(310.0, 90.0), Point(410.0, 190.0), modifiers=frozenset(), stop=self.stop)
        kinds = [event[3] for event in self.quartz.events]
        self.assertEqual((kinds[0], kinds[1], kinds[-1]), (MOUSE_MOVED, LEFT_DOWN, LEFT_UP))
        self.assertEqual(kinds.count(DRAGGED), 12)
        self.driver.scroll(Point(400.0, 130.0), direction="down", amount=3, modifiers=frozenset())
        self.assertEqual(self.quartz.events[-1], ("scroll", PID, 400.0, 130.0, -3, 0, 0))
        self.assertEqual({event[1] for event in self.quartz.events}, {PID})


class KeyboardTest(DriverFixture):
    def test_text_is_inserted_through_accessibility_when_the_field_allows_it(self) -> None:
        self.bound()
        self.ax.focused = self.ax.element(20, role="AXTextArea", settable=(SELECTED_TEXT,))
        self.driver.type_text("milk", stop=self.stop)
        self.assertEqual(self.ax.set, [(20, SELECTED_TEXT, "milk")])
        self.assertEqual(self.quartz.events, [])
        self.assertEqual(self.driver.last_via, "accessibility")
        self.assertBalanced()

    def test_otherwise_text_is_typed_as_key_events_to_the_target(self) -> None:
        self.bound()
        self.ax.focused = self.ax.element(20, role="AXTextArea")
        self.driver.type_text("ok", stop=self.stop)
        self.driver.type_text("\n", stop=self.stop)
        self.assertEqual(self.quartz.events, [
            ("key", PID, 0, True, 0, "o"), ("key", PID, 0, False, 0, "o"),
            ("key", PID, 0, True, 0, "k"), ("key", PID, 0, False, 0, "k"),
            ("key", PID, 0x24, True, 0, None), ("key", PID, 0x24, False, 0, None),
        ])
        self.assertEqual(self.driver.last_via, "events")
        self.assertBalanced()

    def test_a_combination_presses_and_releases_its_modifiers_on_the_target(self) -> None:
        self.bound()
        self.driver.key(parse_combo("cmd+shift+n"))
        codes = [(event[2], event[3]) for event in self.quartz.events]
        self.assertEqual(codes, [(0x38, True), (0x37, True), (0x2D, True), (0x2D, False), (0x37, False), (0x38, False)])
        self.assertEqual({event[1] for event in self.quartz.events}, {PID})

    def test_the_keyboard_is_refused_without_a_known_plain_field_of_the_target(self) -> None:
        self.bound()
        for typing in (True, False):
            self.ax.focused = None
            self.assertIn("cannot tell which field of Notes has the focus", self.driver.keyboard_refusal(typing=typing))
            self.ax.focused = self.ax.element(20, pid=OTHER_PID, role="AXTextField")
            self.assertIn("not in Notes", self.driver.keyboard_refusal(typing=typing))
            self.ax.focused = self.ax.element(21, role="AXTextField", subrole=SECURE_SUBROLE)
            self.assertIn("password field", self.driver.keyboard_refusal(typing=typing))
            self.ax.focused = self.ax.element(22, role="AXTextField")
            self.assertIsNone(self.driver.keyboard_refusal(typing=typing))
        # A focused element whose role is not a known text field: keys may be pressed, nothing is typed.
        self.ax.focused = self.ax.element(23, role="AXWebArea")
        self.assertIn("not a text field Jarvis knows", self.driver.keyboard_refusal(typing=True))
        self.assertIsNone(self.driver.keyboard_refusal(typing=False))
        self.assertBalanced()

    def test_release_all_lets_go_of_what_a_failed_click_held(self) -> None:
        self.bound()
        original = self.quartz.post_mouse

        def fail_on_up(pid: int, window_id: int, kind: int, *rest: Any) -> None:
            if kind == LEFT_UP:
                raise DriverError("Quartz could not create an input event")
            original(pid, window_id, kind, *rest)

        self.quartz.post_mouse = fail_on_up  # type: ignore[method-assign]
        with self.assertRaises(DriverError):
            self.driver.click(Point(400.0, 130.0), button="left", count=2, modifiers=frozenset())
        self.quartz.post_mouse = original  # type: ignore[method-assign]
        self.driver.release_all()
        self.assertEqual(self.quartz.events[-1][:4], ("mouse", PID, WINDOW.window_id, LEFT_UP))


class TargetTest(DriverFixture):
    def test_temporary_missing_window_retries_only_the_read(self) -> None:
        self.bound()
        windows = self.windows.list
        self.windows.list = []
        self.driver._sleep = lambda _: setattr(self.windows, "list", windows)
        self.assertEqual(self.driver.window(), WINDOW)
        self.windows.list = []
        self.driver._sleep = lambda _: self.driver.end()
        self.assertIsNone(self.driver.window())


    def test_the_app_in_front_is_the_default_target(self) -> None:
        self.tools.running["com.apple.Safari"] = 900
        self.assertEqual(self.driver.resolve(None), ControlTarget("com.apple.Safari", "Safari", 900))

    def test_an_app_by_name_installed_or_running(self) -> None:
        self.assertEqual(self.driver.resolve("notes"), NOTES)
        del self.tools.running["com.apple.Notes"]
        self.assertEqual(self.driver.resolve(" Notes "), ControlTarget("com.apple.Notes", "Notes", None))
        with self.assertRaisesRegex(TargetError, "found no app named 'Pages'"):
            self.driver.resolve("Pages")
        self.installed["notes"].append(ControlTarget("com.example.Notes", "Notes"))
        with self.assertRaisesRegex(TargetError, "more than one app"):
            self.driver.resolve("Notes")
        with self.assertRaisesRegex(TargetError, "by its name"):
            self.driver.resolve("Notes\x07")
        self.assertFalse(any(call[0] == OPEN for call in self.tools.calls), "choosing a target never opens it")

    def test_begin_opens_a_target_that_does_not_run_without_bringing_it_to_the_front(self) -> None:
        del self.tools.running["com.apple.Notes"]
        target = ControlTarget("com.apple.Notes", "Notes", None)
        self.assertEqual(self.driver.begin(target, self.stop), NOTES)
        self.assertIn([OPEN, "-g", "-b", "com.apple.Notes"], self.tools.calls)

    def test_begin_refuses_a_restarted_app_one_that_does_not_start_and_one_without_a_window(self) -> None:
        with self.assertRaisesRegex(DriverError, "restarted"):
            self.driver.begin(ControlTarget("com.apple.Notes", "Notes", 42), self.stop)
        del self.tools.running["com.apple.Notes"]
        self.tools.opens_as = None
        with self.assertRaisesRegex(DriverError, "did not start within 10 seconds"):
            self.driver.begin(ControlTarget("com.apple.Notes", "Notes", None), self.stop)
        self.tools.running["com.apple.Notes"] = PID
        self.windows.list = self.windows.list[:3]
        with self.assertRaisesRegex(DriverError, "has no window Jarvis can see"):
            self.driver.begin(NOTES, self.stop)
        with self.assertRaisesRegex(DriverError, "no target app"):
            self.driver.window()

    def test_bound_app_with_a_single_window_on_another_space(self) -> None:
        self.ax.main_window = WINDOW
        panel = WindowArea(124, Point(10, 10), ScreenSize(500, 500))
        self.windows.other_spaces = [WindowInfo(124, PID, 0, 1.0, panel), self.windows.list.pop()]
        self.assertIsNone(self.driver._front_window(PID), "no off-screen lookup outside a job")
        self.bound()
        self.assertEqual(self.driver.screenshot(1280).window, WINDOW)
        self.assertIsNone(self.driver._front_window(999))
        self.driver.end()
        self.assertIsNone(self.driver._front_window(PID))

    def test_other_spaces_do_not_override_the_visible_window_or_guess_between_hidden_windows(self) -> None:
        other = WindowArea(4712, Point(10, 10), ScreenSize(850, 560))
        self.windows.other_spaces = [WindowInfo(other.window_id, PID, 0, 1, other)]
        self.bound()
        self.assertEqual(self.driver.window(), WINDOW)
        self.windows.other_spaces.append(self.windows.list.pop())
        self.assertIsNone(self.driver.window(), "no main window reported by accessibility")
        self.ax.main_window = WINDOW
        self.assertEqual(self.driver.window(), WINDOW)
        self.windows.other_spaces.append(WindowInfo(5234, PID, 0, 1, WindowArea(5234, WINDOW.origin, WINDOW.size)))
        self.assertIsNone(self.driver.window())
        with self.assertRaisesRegex(DriverError, "no window"):
            self.driver.screenshot(1280)

    def test_window_filter_is_reused_but_pixels_are_fresh_and_end_forgets_the_filter(self) -> None:
        sources = []

        def capture(wid: int, edge: int, quality: int) -> tuple[bytes, ImageSize]:
            sources.append(self.driver._filters.source(wid, lambda _: object()))
            return jpeg(edge, 910) + bytes([len(sources)]), ImageSize(edge, 910)

        self.driver._native = capture
        self.bound()
        first = self.driver.screenshot(1280)
        second = self.driver.screenshot(1280)
        self.assertNotEqual(first.data, second.data)
        self.assertIs(sources[0], sources[1])
        self.driver.end()
        self.bound()
        self.driver.screenshot(1280)
        self.assertIsNot(sources[1], sources[2])

    def test_recaptures_after_move_but_never_switches_windows(self) -> None:
        self.bound()
        moved = WindowArea(WINDOW.window_id, Point(25, 35), WINDOW.size)
        replacement = WindowArea(7177, moved.origin, moved.size)
        self.driver.window = Mock(side_effect=[WINDOW, moved, moved, moved, replacement])
        self.driver._native = Mock(return_value=(jpeg(1280, 910), ImageSize(1280, 910)))
        self.assertEqual(self.driver.screenshot(1280).window, moved)
        self.assertEqual(self.driver._native.call_count, 2)
        with self.assertRaisesRegex(DriverError, "changed during capture"):
            self.driver.screenshot(1280)
        self.assertEqual(self.driver._native.call_count, 3)
        self.assertEqual({c.args[0] for c in self.driver._native.call_args_list}, {WINDOW.window_id})

    def test_native_and_fallback_are_bound_to_the_same_window(self) -> None:
        self.bound()
        calls = []

        def unavailable(*args: Any) -> Any:
            calls.append(args)
            raise RuntimeError()

        self.driver._native = unavailable
        with self.assertLogs("jarvis.control.macos", "WARNING"):
            self.assertEqual(self.driver.screenshot(1280).window, WINDOW)
        self.assertEqual(calls, [(WINDOW.window_id, 1280, 80)])
        capture = next(call for call in self.tools.calls if call[0] == SCREENCAPTURE)
        self.assertEqual(capture[:6], [SCREENCAPTURE, "-x", "-o", "-l", str(WINDOW.window_id), "-t"])

    def test_the_screenshot_is_of_the_targets_front_window_alone(self) -> None:
        self.bound()
        shot = self.driver.screenshot(1280)
        self.assertEqual(shot.window, WINDOW)
        capture = next(call for call in self.tools.calls if call[0] == SCREENCAPTURE)
        self.assertEqual(capture[:6], [SCREENCAPTURE, "-x", "-o", "-l", "4711", "-t"])
        self.windows.list = self.windows.list[:1]
        with self.assertRaisesRegex(DriverError, "Notes has no window on screen"):
            self.driver.screenshot(1280)

    def test_target_refusal_notices_a_quit_or_a_restart(self) -> None:
        self.bound()
        self.assertIsNone(self.driver.target_refusal())
        self.tools.running["com.apple.Notes"] = 999
        self.assertIn("no longer running as it was", self.driver.target_refusal())
        del self.tools.running["com.apple.Notes"]
        self.assertIn("no longer running as it was", self.driver.target_refusal())


class FakeFunction:
    def __init__(self, name: str) -> None:
        self.name = name
        self.restype: Any = None
        self.argtypes: Any = None

    def __call__(self, *args: Any) -> Any:
        raise AssertionError(f"{self.name} must not be called while binding")


class FakeLibrary:
    """A framework whose functions are recorded as they are bound."""

    def __init__(self) -> None:
        self.bound: set[str] = set()

    def __getattr__(self, name: str) -> FakeFunction:
        self.bound.add(name)
        return FakeFunction(name)


def frameworks() -> Frameworks:
    return Frameworks(FakeLibrary(), FakeLibrary(), FakeLibrary(), FakeLibrary())


class BindingTest(unittest.TestCase):
    def test_background_mode_binds_the_post_to_one_process_and_never_the_post_at_the_hid_tap(self) -> None:
        bound = frameworks()
        PidQuartz(bound)
        self.assertIn("CGEventPostToPid", bound.core_graphics.bound)
        self.assertNotIn("CGEventPost", bound.core_graphics.bound)
        self.assertNotIn("CGWarpMouseCursorPosition", bound.core_graphics.bound)

    def test_event_creation_binds_no_post_and_drive_mode_binds_the_hid_tap(self) -> None:
        creation, drive = frameworks(), frameworks()
        QuartzEvents(creation)
        Quartz(drive)
        self.assertFalse({"CGEventPost", "CGEventPostToPid"} & creation.core_graphics.bound)
        self.assertIn("CGEventPost", drive.core_graphics.bound)

    def test_the_window_fields_are_the_public_ones(self) -> None:
        self.assertEqual((WINDOW_UNDER_POINTER_FIELD, WINDOW_THAT_CAN_HANDLE_FIELD), (91, 92))


if __name__ == "__main__":
    unittest.main()


class FrontScreenTest(unittest.TestCase):
    """take_screenshot's capture: the app in front, and a full-size PNG kept where it is asked for."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.tools = Tools()
        self.tools.front = "com.apple.Notes"
        self.screen = MacFrontScreen(FakeQuartz(), windows=FakeWindows(), run=self.tools, temp_root=self.folder)

    def test_the_app_in_front_as_macos_prints_it_and_the_one_behind_jarvis(self) -> None:
        # What `lsappinfo info -only name,pid,bundleid` prints on macOS 26.
        told = {
            "ASN:0x0-0x1:": f'"LSDisplayName"="Notes"\n"pid"={PID}\n"CFBundleIdentifier"="com.apple.Notes"\n',
            "ASN:0x0-0x2:": '"LSDisplayName"="Jarvis"\n"pid"=77\n"CFBundleIdentifier"="dev.jarvis.app"\n',
        }
        front = ["ASN:0x0-0x1:"]

        def run(command: list[str], **_: Any) -> Any:
            out = {"front": front[0] + "\n", "find": 'ASN:0x0-0x1-"Notes": \n'}.get(command[1]) or told[command[-1]]
            return subprocess.CompletedProcess(command, 0, out, "")

        screen = MacFrontScreen(FakeQuartz(), windows=FakeWindows(), run=run, temp_root=self.folder)
        self.assertEqual(screen.front_app(), ControlTarget("com.apple.Notes", "Notes", PID))
        front[0], screen._own_pid = "ASN:0x0-0x2:", 77
        self.assertEqual(screen.front_app(), ControlTarget("com.apple.Notes", "Notes", PID))

    def test_the_front_window_is_saved_as_a_png_and_shrunk_for_the_model(self) -> None:
        self.assertEqual(self.screen.front_app(), NOTES)
        path = self.folder / "Screenshot.png"
        shot = self.screen.grab(path, pid=PID, long_edge=1280)
        self.assertEqual(path.read_bytes(), b"\x89PNG\r\n\x1a\nPIXELS")  # kept at full size
        self.assertEqual(shot.window, WINDOW)
        self.assertEqual(shot.data, jpeg(900, 640))
        capture = next(call for call in self.tools.calls if call[0] == SCREENCAPTURE)
        self.assertEqual(capture, [SCREENCAPTURE, "-x", "-o", "-l", "4711", "-t", "png", str(path)])
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["Screenshot.png"])  # the shrunk copy is gone

    def test_the_whole_screen_is_the_main_display(self) -> None:
        path = self.folder / "Whole.png"
        self.screen.grab(path, pid=None, long_edge=1280)
        capture = next(call for call in self.tools.calls if call[0] == SCREENCAPTURE)
        self.assertEqual(capture, [SCREENCAPTURE, "-x", "-m", "-t", "png", str(path)])
        self.assertTrue(path.exists())

    def test_an_app_without_a_window_is_refused(self) -> None:
        with self.assertRaisesRegex(DriverError, "has no window on screen"):
            self.screen.grab(self.folder / "x.png", pid=12345, long_edge=1280)
