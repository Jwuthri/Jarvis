"""MacWatchDriver (drive mode) with recording stand-ins: input goes to the app in front's process, and
the real pointer is borrowed, then put back, only off that app's normal windows."""

import subprocess
import threading
import unittest
from typing import Any

from jarvis.control.driver import WindowArea
from jarvis.control.geometry import Point, ScreenSize
from jarvis.control.keys import parse_combo
from jarvis.control.macos import MOUSE_MOVED, UNICODE_KEY
from jarvis.control.macos_background import WindowInfo
from jarvis.control.macos_watch import MacWatchDriver

from tests.unit.test_control_macos import FakeQuartz

APP_PID, OTHER_PID = 501, 777


class FakePid:
    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []

    def post_mouse(self, pid: int, window_id: int, kind: int, at: Point, button: int, flags: int, click_state: int = 0) -> None:
        self.events.append(("mouse", pid, window_id, kind, at.x, at.y))

    def post_key(self, pid: int, code: int, down: bool, flags: int, text: str | None = None) -> None:
        self.events.append(("key", pid, code, down, text))

    def post_scroll(self, pid: int, at: Point, vertical: int, horizontal: int, flags: int) -> None:
        self.events.append(("scroll", pid, at.x, at.y, vertical))


def window(number: int, pid: int, layer: int, x: float, y: float, w: float, h: float) -> WindowInfo:
    return WindowInfo(number, pid, layer, 1.0, WindowArea(number, Point(x, y), ScreenSize(w, h)))


class FakeWindows:
    def __init__(self) -> None:
        # Front to back: Jarvis's cursor panel on the point, a menu of the app, the app's window, another app's.
        self.list = [
            window(9, 42, 25, 300, 300, 340, 48),
            window(5, APP_PID, 101, 600, 0, 200, 200),
            window(1, APP_PID, 0, 0, 0, 1000, 800),
            window(2, OTHER_PID, 0, 1000, 0, 500, 800),
        ]

    def windows(self) -> list[WindowInfo]:
        return self.list


def lsappinfo(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
    out = "ASN:0x0-0x1a1a:\n" if args[1] == "front" else f'"CFBundleIdentifier"="com.example.Editor"\n"pid"={APP_PID}\n'
    return subprocess.CompletedProcess(args, 0, out, "")


class WatchDriverTest(unittest.TestCase):
    def setUp(self) -> None:
        self.hid, self.pid = FakeQuartz(), FakePid()
        self.driver = MacWatchDriver(self.hid, self.pid, FakeWindows(), run=lsappinfo, sleep=lambda _: None)
        self.assertEqual(self.driver.frontmost_app(), "com.example.Editor")

    def test_a_click_on_the_app_in_front_goes_to_its_process_and_leaves_the_pointer(self) -> None:
        self.driver.click(Point(310, 310), button="left", count=1, modifiers=frozenset())  # under Jarvis's cursor panel
        self.assertEqual(self.hid.events, [])
        self.assertEqual({event[1:3] for event in self.pid.events}, {(APP_PID, 1)})
        self.assertEqual(len(self.pid.events), 3)  # move, down, up

    def test_off_the_app_in_front_the_pointer_is_borrowed_and_put_back(self) -> None:
        for at in (Point(1200, 100), Point(650, 50)):  # another app's window, the app's own menu
            with self.subTest(at=at):
                self.hid.events.clear()
                self.driver.click(at, button="left", count=1, modifiers=frozenset())
                self.assertEqual(self.hid.events[-1], ("mouse", MOUSE_MOVED, 1.0, 2.0, 0, 0, 0))  # back where the user left it
                self.assertEqual(len(self.hid.events), 4)
        self.driver.drag(Point(10, 10), Point(20, 20), modifiers=frozenset(), stop=threading.Event())
        self.assertEqual(self.hid.events[-1][:4], ("mouse", MOUSE_MOVED, 1.0, 2.0))
        self.assertEqual(self.pid.events, [])

    def test_keys_go_to_the_app_in_front_and_system_shortcuts_to_the_hid_tap(self) -> None:
        self.driver.type_text("a", stop=threading.Event())
        self.driver.key(parse_combo("cmd+s"))
        self.assertEqual(self.pid.events[:2], [("key", APP_PID, UNICODE_KEY, True, "a"), ("key", APP_PID, UNICODE_KEY, False, "a")])
        self.assertEqual(len(self.pid.events), 6)
        self.assertEqual(self.hid.events, [])
        self.driver.key(parse_combo("cmd+space"))
        self.assertEqual(len(self.hid.events), 4)
        self.assertEqual(len(self.pid.events), 6)

    def test_scroll_and_hover_on_the_app_in_front_go_to_its_process(self) -> None:
        self.driver.scroll(Point(100, 100), direction="down", amount=3, modifiers=frozenset())
        self.driver.move(Point(100, 100))
        self.driver.move(Point(1200, 100))  # another app: only Jarvis's cursor moves
        self.assertEqual(self.pid.events, [("scroll", APP_PID, 100, 100, -3), ("mouse", APP_PID, 1, MOUSE_MOVED, 100, 100)])
        self.assertEqual(self.hid.events, [])


if __name__ == "__main__":
    unittest.main()
