"""MacWatchDriver (drive mode) with recording stand-ins: keys go to the app in front's process, and
the real pointer is borrowed for mouse actions, then put back."""

import subprocess
import threading
import unittest
from typing import Any

from jarvis.control.geometry import Point
from jarvis.control.keys import parse_combo
from jarvis.control.macos import MOUSE_MOVED, UNICODE_KEY
from jarvis.control.macos_watch import MacWatchDriver

from tests.unit.test_control_macos import FakeQuartz

APP_PID, OTHER_PID = 501, 777


class FakePid:
    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []

    def post_mouse(self, *args: Any) -> None:
        self.events.append(("mouse", *args))

    def post_key(self, pid: int, code: int, down: bool, flags: int, text: str | None = None) -> None:
        self.events.append(("key", pid, code, down, text))

    def post_scroll(self, *args: Any) -> None:
        self.events.append(("scroll", *args))


def lsappinfo(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
    out = "ASN:0x0-0x1a1a:\n" if args[1] == "front" else f'"CFBundleIdentifier"="com.example.Editor"\n"pid"={APP_PID}\n'
    return subprocess.CompletedProcess(args, 0, out, "")


class WatchDriverTest(unittest.TestCase):
    def setUp(self) -> None:
        self.hid, self.pid = FakeQuartz(), FakePid()
        self.driver = MacWatchDriver(self.hid, self.pid, run=lsappinfo, sleep=lambda _: None)
        self.assertEqual(self.driver.frontmost_app(), "com.example.Editor")

    def test_the_real_pointer_clicks_scrolls_and_drags_and_is_put_back(self) -> None:
        steps = {
            "click": lambda: self.driver.click(Point(310, 310), button="right", count=1, modifiers=frozenset()),
            "scroll": lambda: self.driver.scroll(Point(100, 100), direction="down", amount=3, modifiers=frozenset()),
            "drag": lambda: self.driver.drag(Point(10, 10), Point(20, 20), modifiers=frozenset(), stop=threading.Event()),
        }
        for name, step in steps.items():
            with self.subTest(name):
                self.hid.events.clear()
                step()
                self.assertGreater(len(self.hid.events), 2)
                self.assertEqual(self.hid.events[-1], ("mouse", MOUSE_MOVED, 1.0, 2.0, 0, 0, 0))  # back where the user left it
        self.assertEqual(self.pid.events, [])  # an app drops mouse events posted to its process alone

    def test_keys_go_to_the_app_in_front_and_system_shortcuts_to_the_hid_tap(self) -> None:
        self.driver.type_text("a", stop=threading.Event())
        self.driver.key(parse_combo("cmd+s"))
        self.assertEqual(self.pid.events[:2], [("key", APP_PID, UNICODE_KEY, True, "a"), ("key", APP_PID, UNICODE_KEY, False, "a")])
        self.assertEqual(len(self.pid.events), 6)
        self.assertEqual(self.hid.events, [])
        self.driver.key(parse_combo("cmd+space"))
        self.assertEqual(len(self.hid.events), 4)
        self.assertEqual(len(self.pid.events), 6)


if __name__ == "__main__":
    unittest.main()
