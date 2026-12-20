"""The dry-run driver: reads pass through, input methods post nothing and keep nothing, and the read
side of the real driver holds nothing that can post an event.

No real Quartz call runs here: the frameworks are stand-ins that record which functions are bound.
"""

import threading
import unittest
from typing import Any

from jarvis.control.driver import Screenshot
from jarvis.control.dry_run import DRY_RUN_MARK, DryRunDriver
from jarvis.control.geometry import ImageSize, Point, ScreenSize
from jarvis.control.keys import parse_combo
from jarvis.control.macos import Frameworks, MacDriver, MacScreen, Quartz, QuartzReader

POSTING = ("move", "click", "drag", "scroll", "type_text", "key", "release_all")
READS = ("screen_size", "screenshot", "pointer", "frontmost_app", "secure_input")
SECRET_TEXT = "hunter2-TYPED-TEXT-MARKER"


class RealDriverThatMustNotPost:
    """A full Driver whose every posting method fails the test; its reads answer and are counted."""

    def __init__(self, test: unittest.TestCase) -> None:
        self.test = test
        self.reads: list[str] = []
        self.shot = Screenshot(b"jpeg", ImageSize(1280, 831))

    def screen_size(self) -> ScreenSize:
        self.reads.append("screen_size")
        return ScreenSize(1512.0, 982.0)

    def screenshot(self, long_edge: int) -> Screenshot:
        self.reads.append(f"screenshot {long_edge}")
        return self.shot

    def pointer(self) -> Point:
        self.reads.append("pointer")
        return Point(3.0, 4.0)

    def frontmost_app(self) -> str | None:
        self.reads.append("frontmost_app")
        return "com.google.Chrome"

    def secure_input(self) -> bool:
        self.reads.append("secure_input")
        return True

    def _posted(self, name: str) -> None:
        self.test.fail(f"the dry run called the real driver's {name}")

    def move(self, *args: Any, **kwargs: Any) -> None:
        self._posted("move")

    def click(self, *args: Any, **kwargs: Any) -> None:
        self._posted("click")

    def drag(self, *args: Any, **kwargs: Any) -> None:
        self._posted("drag")

    def scroll(self, *args: Any, **kwargs: Any) -> None:
        self._posted("scroll")

    def type_text(self, *args: Any, **kwargs: Any) -> None:
        self._posted("type_text")

    def key(self, *args: Any, **kwargs: Any) -> None:
        self._posted("key")

    def release_all(self) -> None:
        self._posted("release_all")


class DryRunDriverTest(unittest.TestCase):
    def setUp(self) -> None:
        self.real = RealDriverThatMustNotPost(self)
        self.driver = DryRunDriver(self.real)

    def test_reads_pass_through(self) -> None:
        self.assertEqual(self.driver.screen_size(), ScreenSize(1512.0, 982.0))
        self.assertIs(self.driver.screenshot(1280), self.real.shot)
        self.assertEqual(self.driver.pointer(), Point(3.0, 4.0))
        self.assertEqual(self.driver.frontmost_app(), "com.google.Chrome")
        self.assertTrue(self.driver.secure_input())
        self.assertEqual(self.real.reads, ["screen_size", "screenshot 1280", "pointer", "frontmost_app", "secure_input"])

    def test_every_posting_method_posts_nothing_and_keeps_nothing(self) -> None:
        stop = threading.Event()
        before = dict(vars(self.driver))
        for _ in range(3):  # a long-lived brain runs many jobs: nothing may pile up
            self.assertIsNone(self.driver.move(Point(10.0, 20.0)))
            self.assertIsNone(self.driver.click(Point(1.0, 2.0), button="right", count=2, modifiers=frozenset({"shift", "cmd"})))
            self.assertIsNone(self.driver.drag(Point(1.0, 2.0), Point(5.0, 6.0), modifiers=frozenset(), stop=stop))
            self.assertIsNone(self.driver.scroll(Point(7.0, 8.0), direction="down", amount=3, modifiers=frozenset({"alt"})))
            self.assertIsNone(self.driver.type_text(SECRET_TEXT, stop=stop))
            self.assertIsNone(self.driver.key(parse_combo("cmd+c")))
            self.assertIsNone(self.driver.release_all())
        self.assertEqual(vars(self.driver), before)
        self.assertEqual(self.real.reads, [])

    def test_the_wrapper_holds_only_the_screen(self) -> None:
        self.assertEqual(set(vars(self.driver)), {"_screen"})
        for name in (*READS, *POSTING):
            self.assertTrue(callable(getattr(self.driver, name)), name)

    def test_the_mark(self) -> None:
        self.assertEqual(DRY_RUN_MARK, "(dry run: nothing was clicked or typed)")


class Function:
    """A stand-in for a ctypes function: it takes restype and argtypes and is never called here."""

    restype: Any = None
    argtypes: Any = None


class Library:
    """A stand-in for a loaded framework that records the name of every function taken from it."""

    def __init__(self, bound: list[str]) -> None:
        self._bound = bound

    def __getattr__(self, name: str) -> Function:
        self._bound.append(name)
        return Function()


def frameworks(bound: list[str]) -> Frameworks:
    return Frameworks(Library(bound), Library(bound), Library(bound), Library(bound))


EVENT_FUNCTIONS = {
    "CGEventPost", "CGEventCreateMouseEvent", "CGEventCreateKeyboardEvent", "CGEventCreateScrollWheelEvent2",
    "CGEventSetFlags", "CGEventSetIntegerValueField", "CGEventKeyboardSetUnicodeString",
}


class ReadSideTest(unittest.TestCase):
    def test_the_reader_binds_no_function_that_creates_or_posts_an_input_event(self) -> None:
        bound: list[str] = []
        reader = QuartzReader(frameworks(bound))
        self.assertEqual(set(bound) & EVENT_FUNCTIONS, set())
        self.assertIn("CGPreflightScreenCaptureAccess", bound)
        for name in ("post_mouse", "post_key", "post_scroll", "_post", "_send"):
            self.assertFalse(hasattr(reader, name), name)
        # It keeps only the read functions it bound, never a framework to take another one from.
        self.assertFalse(any(isinstance(value, (Frameworks, Library)) for value in vars(reader).values()))

    def test_the_full_bindings_add_the_input_functions(self) -> None:
        bound: list[str] = []
        quartz = Quartz(frameworks(bound))
        self.assertEqual(set(bound) & EVENT_FUNCTIONS, EVENT_FUNCTIONS)
        self.assertTrue(callable(quartz.post_mouse))

    def test_the_screen_has_the_reads_and_no_input_method(self) -> None:
        for name in READS:
            self.assertTrue(callable(getattr(MacScreen, name)), name)
        for name in POSTING:
            self.assertFalse(hasattr(MacScreen, name), name)
            self.assertTrue(callable(getattr(MacDriver, name)), name)


if __name__ == "__main__":
    unittest.main()
