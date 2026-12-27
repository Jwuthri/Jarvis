"""MacDriver with a recording stand-in for Quartz and a scripted runner for the three system tools.

No real Quartz call, screenshot, event or system tool runs here: ``Quartz`` is never instantiated.
"""

import os
import stat
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from jarvis.control import native_capture
from jarvis.control.driver import DriverError, WindowArea
from jarvis.control.geometry import ImageSize, Point, ScreenSize
from jarvis.control.keys import parse_combo
from jarvis.control.macos import (
    LSAPPINFO,
    NO_ACCESSIBILITY,
    NO_SCREEN_RECORDING,
    SCREENCAPTURE,
    SIPS,
    MacDriver,
    parse_bundle_id,
    parse_front_asn,
)

from tests.unit.test_control_geometry import jpeg

SHIFT, CTRL, ALT, CMD = 0x20000, 0x40000, 0x80000, 0x100000

# lsappinfo output as macOS prints it (the bundle id replaced by an example).
FRONT = "ASN:0x0-0xb90b9:\n"
INFO = '[ NULL ]  ASN:0x0-0xb90b9: (in front) \n    bundleID="com.example.Editor"\n    bundle path=[ NULL ] \n'


class FakeQuartz:
    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []
        self.capture = True
        self.trusted = True
        self.fail_on: int | None = None  # the index of the posted event that raises

    def screen_capture_granted(self) -> bool:
        return self.capture

    def accessibility_granted(self) -> bool:
        return self.trusted

    def secure_input(self) -> bool:
        return False

    def main_display_size(self) -> ScreenSize:
        return ScreenSize(1512.0, 982.0)

    def pointer(self) -> Point:
        return Point(1.0, 2.0)

    def _post(self, event: tuple[Any, ...]) -> None:
        if self.fail_on is not None and len(self.events) == self.fail_on:
            self.fail_on = None
            raise DriverError("Quartz could not create an input event")
        self.events.append(event)

    def post_mouse(self, kind: int, at: Point, button: int, flags: int, click_state: int = 0) -> None:
        self._post(("mouse", kind, at.x, at.y, button, flags, click_state))

    def post_key(self, code: int, down: bool, flags: int, text: str | None = None) -> None:
        self._post(("key", code, down, flags, text))

    def post_scroll(self, vertical: int, horizontal: int, flags: int) -> None:
        self._post(("scroll", vertical, horizontal, flags))


class Runner:
    """Plays screencapture, sips and lsappinfo: writes the files they would write, records the folder's mode."""

    def __init__(self, image: bytes = jpeg(1280, 831)) -> None:
        self.image = image
        self.calls: list[list[str]] = []
        self.folder_modes: list[int] = []
        self.fail: str | None = None  # "screencapture", "sips", "timeout" or "missing"
        self.front = FRONT
        self.info = INFO

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        assert kwargs["check"] is False and kwargs["timeout"] > 0 and kwargs["stdin"] == subprocess.DEVNULL
        if args[0] == LSAPPINFO:
            return subprocess.CompletedProcess(args, 0, self.front if args[1] == "front" else self.info, "")
        if self.fail == "timeout":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if self.fail == "missing":
            raise FileNotFoundError(args[0])
        if args[0] == SCREENCAPTURE:
            out = Path(args[-1])
            self.folder_modes.append(stat.S_IMODE(os.stat(out.parent).st_mode))
            if self.fail == "screencapture":
                return subprocess.CompletedProcess(args, 1, "", "could not create image from display")
            out.write_bytes(b"\x89PNG\r\n\x1a\nPIXELS")
            return subprocess.CompletedProcess(args, 0, "", "")
        assert args[0] == SIPS
        if self.fail == "sips":
            return subprocess.CompletedProcess(args, 13, "", "")
        Path(args[-1]).write_bytes(self.image)
        return subprocess.CompletedProcess(args, 0, "", "")


class DriverFixture(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp_root = Path(tmp.name)
        self.quartz = FakeQuartz()
        self.runner = Runner()
        self.sleeps: list[float] = []
        self.driver = MacDriver(self.quartz, run=self.runner, sleep=self.sleeps.append, temp_root=self.temp_root)


class ScreenshotTest(DriverFixture):
    def test_window_filter_reuse_is_limited_to_one_unchanged_window_and_job(self) -> None:
        filters = native_capture.WindowFilter()
        area = WindowArea(7, Point(0, 20), ScreenSize(500, 400))
        filters.bind(area)
        def create(wid: int) -> object:
            return object()

        first = filters.source(7, create)
        filters.bind(area)
        self.assertIs(filters.source(7, create), first)
        self.assertIsNot(filters.source(8, create), first)
        filters.bind(WindowArea(7, area.origin, ScreenSize(500, 450)))
        resized = filters.source(7, create)
        self.assertIsNot(resized, first)
        filters.bind(None)
        filters.bind(area)
        self.assertIsNot(filters.source(7, create), resized)

    def test_window_filter_expires_even_when_captures_are_frequent(self) -> None:
        filters = native_capture.WindowFilter()
        filters.bind(WindowArea(7, Point(0, 20), ScreenSize(500, 400)))
        with patch.object(native_capture.time, "monotonic", return_value=0.0) as clock:
            first = filters.source(7, lambda wid: object())
            clock.return_value = 4.9
            self.assertIs(filters.source(7, lambda wid: object()), first)
            clock.return_value = 5.1
            self.assertIsNot(filters.source(7, lambda wid: object()), first)

    def test_offscreen_capture_keeps_window_id_and_rechecks_permission(self) -> None:
        def hidden(*args: Any) -> Any:
            self.assertEqual(args[0], 7)
            raise native_capture.OffscreenWindow

        self.driver._native = hidden
        self.driver._capture(7, 1280)
        self.assertEqual(self.runner.calls[0][:6], [SCREENCAPTURE, "-x", "-o", "-l", "7", "-t"])
        self.assertIs(self.driver._native, hidden)
        self.runner.calls.clear()
        with patch.object(self.quartz, "screen_capture_granted", side_effect=[True, False]):
            with self.assertRaisesRegex(DriverError, NO_SCREEN_RECORDING):
                self.driver._capture(7, 1280)
        self.assertEqual(self.runner.calls, [])

    def test_timeout_and_permission_loss_discard_the_window_filter(self) -> None:
        filters = self.driver._filters
        area = WindowArea(7, Point(0, 20), ScreenSize(500, 400))
        filters.bind(area)
        first = filters.source(7, lambda wid: object())
        self.driver._native = self._timeout_capture
        with self.assertLogs("jarvis.control.macos", "WARNING"):
            self.driver._capture(7, 1280)
        filters.bind(area)
        second = filters.source(7, lambda wid: object())
        self.assertIsNot(first, second)
        self.quartz.capture = False
        with self.assertRaisesRegex(DriverError, NO_SCREEN_RECORDING):
            self.driver._capture(7, 1280)
        filters.bind(area)
        self.assertIsNot(second, filters.source(7, lambda wid: object()))

    @staticmethod
    def _timeout_capture(*_: Any) -> Any:
        raise TimeoutError()

    def test_native_capture_uses_memory_and_never_bypasses_permission(self) -> None:
        calls = []
        image = jpeg(1280, 831)
        def native(*args: Any) -> tuple[bytes, ImageSize]:
            calls.append(args)
            return image, ImageSize(1280, 831)

        self.driver._native = native
        self.assertEqual(self.driver.screenshot(1280).data, image)
        self.quartz.capture = False
        with self.assertRaisesRegex(DriverError, NO_SCREEN_RECORDING):
            self.driver.screenshot(1280)
        self.assertEqual(calls, [(None, 1280, 80)])
        self.assertEqual(self.runner.calls, [])
        self.assertFalse(list(self.temp_root.iterdir()))

    def test_timeout_falls_back_once_and_an_explicit_png_uses_the_original_path(self) -> None:
        def timeout(*_: Any) -> Any:
            raise TimeoutError()

        self.driver._native = timeout
        saved = self.temp_root / "keep.png"
        self.driver._capture(None, 1280, keep=saved)
        self.assertTrue(saved.is_file())
        self.assertIs(self.driver._native, timeout)
        with self.assertLogs("jarvis.control.macos", "WARNING"):
            self.assertEqual(self.driver.screenshot(1280).data, self.runner.image)
        self.assertIsNone(self.driver._native)

    def test_private_png_can_be_scaled_in_process_and_is_removed(self) -> None:
        def scale(path: str, edge: int, quality: int) -> tuple[bytes, ImageSize]:
            self.assertTrue(Path(path).is_file())
            self.assertEqual((edge, quality), (1280, 80))
            return self.runner.image, ImageSize(1280, 831)

        self.driver._scale_png = scale
        self.assertEqual(self.driver.screenshot(1280).data, self.runner.image)
        self.assertEqual(len(self.runner.calls), 1)
        self.assertFalse(list(self.temp_root.iterdir()))

    def test_failed_in_process_scaling_still_uses_system_resizer(self) -> None:
        def fail(*_: Any) -> Any:
            raise ValueError()

        self.driver._scale_png = fail
        with self.assertLogs("jarvis.control.macos", "WARNING"):
            self.assertEqual(self.driver.screenshot(1280).data, self.runner.image)
        self.assertIsNone(self.driver._scale_png)
        self.assertFalse(list(self.temp_root.iterdir()))

    def test_a_screenshot_is_captured_shrunk_read_and_removed(self) -> None:
        shot = self.driver.screenshot(1280)
        self.assertEqual(shot.size, ImageSize(1280, 831))
        self.assertEqual(shot.media_type, "image/jpeg")
        self.assertEqual(shot.data, jpeg(1280, 831))
        capture, shrink = self.runner.calls
        self.assertEqual(capture[:-1], [SCREENCAPTURE, "-x", "-m", "-t", "png"])
        self.assertEqual(shrink[:9], [SIPS, "-s", "format", "jpeg", "-s", "formatOptions", "80", "-Z", "1280"])
        self.assertEqual(shrink[9], capture[-1])
        self.assertEqual(shrink[10], "--out")
        self.assertEqual(self.runner.folder_modes, [0o700])
        self.assertEqual(list(self.temp_root.iterdir()), [])  # the private folder and both files are gone

    def test_every_failure_removes_the_files(self) -> None:
        for failure, message in (
            ("screencapture", "screencapture failed with exit code 1"),
            ("sips", "sips failed with exit code 13"),
            ("timeout", "screencapture did not finish within 15 seconds"),
            ("missing", "screencapture could not run"),
        ):
            with self.subTest(failure=failure):
                self.runner.fail = failure
                with self.assertRaisesRegex(DriverError, message):
                    self.driver.screenshot(1280)
                self.assertEqual(list(self.temp_root.iterdir()), [])

    def test_an_image_the_model_would_reject_or_cannot_read_is_an_error(self) -> None:
        for image, message in ((jpeg(3000, 2000), "3000x2000 pixels, more than the model takes"), (b"not a jpeg", "could not be read")):
            with self.subTest(message=message):
                self.runner.image = image
                with self.assertRaisesRegex(DriverError, message):
                    self.driver.screenshot(1280)
                self.assertEqual(list(self.temp_root.iterdir()), [])

    def test_without_screen_recording_nothing_runs(self) -> None:
        self.quartz.capture = False
        with self.assertRaisesRegex(DriverError, NO_SCREEN_RECORDING):
            self.driver.screenshot(1280)
        self.assertEqual(self.runner.calls, [])


class FrontmostTest(DriverFixture):
    def test_the_bundle_id_comes_from_lsappinfo(self) -> None:
        self.assertEqual(self.driver.frontmost_app(), "com.example.Editor")
        self.assertEqual(self.runner.calls, [[LSAPPINFO, "front"], [LSAPPINFO, "info", "-only", "bundleid", "ASN:0x0-0xb90b9:"]])

    def test_unreadable_output_is_unknown(self) -> None:
        self.runner.front = "no application\n"
        self.assertIsNone(self.driver.frontmost_app())
        self.runner.front = FRONT
        self.runner.info = "[ NULL ]  ASN:0x0-0xb90b9: (in front) \n"
        self.assertIsNone(self.driver.frontmost_app())

    def test_the_parsers(self) -> None:
        self.assertEqual(parse_front_asn(FRONT), "ASN:0x0-0xb90b9:")
        self.assertEqual(parse_bundle_id(INFO), "com.example.Editor")
        self.assertEqual(parse_bundle_id('"CFBundleIdentifier"="com.example.Other"'), "com.example.Other")
        self.assertIsNone(parse_bundle_id('bundleID=[ NULL ]'))


class InputTest(DriverFixture):
    def test_a_double_click_with_shift(self) -> None:
        self.driver.click(Point(10.0, 20.0), button="left", count=2, modifiers=frozenset({"shift"}))
        self.assertEqual(self.quartz.events, [
            ("mouse", 5, 10.0, 20.0, 0, SHIFT, 0),
            ("mouse", 1, 10.0, 20.0, 0, SHIFT, 1), ("mouse", 2, 10.0, 20.0, 0, SHIFT, 1),
            ("mouse", 1, 10.0, 20.0, 0, SHIFT, 2), ("mouse", 2, 10.0, 20.0, 0, SHIFT, 2),
        ])

    def test_a_right_click(self) -> None:
        self.driver.click(Point(1.0, 1.0), button="right", count=1, modifiers=frozenset())
        self.assertEqual([event[1] for event in self.quartz.events], [5, 3, 4])
        self.assertEqual({event[4] for event in self.quartz.events[1:]}, {1})

    def test_a_drag_moves_in_steps_and_releases(self) -> None:
        self.driver.drag(Point(0.0, 0.0), Point(120.0, 60.0), modifiers=frozenset(), stop=threading.Event())
        kinds = [event[1] for event in self.quartz.events]
        self.assertEqual(kinds, [5, 1, *[6] * 12, 2])
        self.assertEqual(self.quartz.events[-1][2:4], (120.0, 60.0))

    def test_a_stopped_drag_releases_where_it_is(self) -> None:
        stop = threading.Event()
        self.driver._sleep = lambda seconds: stop.set() if len(self.quartz.events) >= 4 else None  # noqa: SLF001
        self.driver.drag(Point(0.0, 0.0), Point(120.0, 60.0), modifiers=frozenset(), stop=stop)
        kinds = [event[1] for event in self.quartz.events]
        self.assertEqual(kinds[-1], 2)
        self.assertLess(kinds.count(6), 12)
        self.assertEqual(self.quartz.events[-1][2:4], self.quartz.events[-2][2:4])

    def test_a_failure_in_a_drag_still_releases_the_button(self) -> None:
        self.quartz.fail_on = 4
        with self.assertRaises(DriverError):
            self.driver.drag(Point(0.0, 0.0), Point(10.0, 10.0), modifiers=frozenset(), stop=threading.Event())
        self.assertEqual(self.quartz.events[-1][1], 2)
        self.driver.release_all()
        self.assertEqual(self.quartz.events[-1][1], 2)  # nothing left to release
        self.assertEqual(sum(1 for event in self.quartz.events if event[1] == 2), 1)

    def test_scrolling_moves_the_pointer_then_scrolls_lines(self) -> None:
        for direction, wheels in (("up", (3, 0)), ("down", (-3, 0)), ("left", (0, 3)), ("right", (0, -3))):
            with self.subTest(direction=direction):
                self.quartz.events.clear()
                self.driver.scroll(Point(5.0, 6.0), direction=direction, amount=3, modifiers=frozenset({"cmd"}))
                self.assertEqual(self.quartz.events, [("mouse", 5, 5.0, 6.0, 0, CMD, 0), ("scroll", *wheels, CMD)])

    def test_typing_sends_characters_and_return_and_tab_as_keys(self) -> None:
        self.driver.type_text("é\n\t😀", stop=threading.Event())
        self.assertEqual(self.quartz.events, [
            ("key", 0, True, 0, "é"), ("key", 0, False, 0, "é"),
            ("key", 0x24, True, 0, None), ("key", 0x24, False, 0, None),
            ("key", 0x30, True, 0, None), ("key", 0x30, False, 0, None),
            ("key", 0, True, 0, "😀"), ("key", 0, False, 0, "😀"),
        ])

    def test_typing_stops_between_characters(self) -> None:
        stop = threading.Event()
        self.driver._sleep = lambda seconds: stop.set()  # noqa: SLF001
        self.driver.type_text("abc", stop=stop)
        self.assertEqual([event[4] for event in self.quartz.events], ["a", "a"])

    def test_a_combination_presses_and_releases_its_modifiers_in_order(self) -> None:
        self.driver.key(parse_combo("cmd+shift+t"))
        self.assertEqual(self.quartz.events, [
            ("key", 0x38, True, SHIFT, None), ("key", 0x37, True, SHIFT | CMD, None),
            ("key", 0x11, True, SHIFT | CMD, None), ("key", 0x11, False, SHIFT | CMD, None),
            ("key", 0x37, False, SHIFT, None), ("key", 0x38, False, 0, None),
        ])

    def test_a_failed_key_press_releases_the_modifiers_it_pressed(self) -> None:
        self.quartz.fail_on = 2  # the key itself
        with self.assertRaises(DriverError):
            self.driver.key(parse_combo("ctrl+alt+d"))
        self.assertEqual(self.quartz.events[-2:], [("key", 0x3A, False, CTRL, None), ("key", 0x3B, False, 0, None)])

    def test_release_all_releases_what_a_failed_release_left_down(self) -> None:
        self.quartz.fail_on = 2  # the mouse-up of a click
        with self.assertRaises(DriverError):
            self.driver.click(Point(3.0, 4.0), button="left", count=1, modifiers=frozenset())
        self.driver.release_all()
        self.assertEqual(self.quartz.events[-1], ("mouse", 2, 3.0, 4.0, 0, 0, 1))
        self.driver.release_all()
        self.assertEqual(len(self.quartz.events), 3)

    def test_without_accessibility_nothing_is_posted(self) -> None:
        self.quartz.trusted = False
        stop = threading.Event()
        for action in (
            lambda: self.driver.move(Point(1.0, 1.0)),
            lambda: self.driver.click(Point(1.0, 1.0), button="left", count=1, modifiers=frozenset()),
            lambda: self.driver.drag(Point(1.0, 1.0), Point(2.0, 2.0), modifiers=frozenset(), stop=stop),
            lambda: self.driver.scroll(Point(1.0, 1.0), direction="up", amount=1, modifiers=frozenset()),
            lambda: self.driver.type_text("a", stop=stop),
            lambda: self.driver.key(parse_combo("a")),
        ):
            with self.assertRaisesRegex(DriverError, NO_ACCESSIBILITY):
                action()
        self.assertEqual(self.quartz.events, [])

    def test_three_clicks_at_once_are_not_supported(self) -> None:
        with self.assertRaises(DriverError):
            self.driver.click(Point(1.0, 1.0), button="left", count=3, modifiers=frozenset())
        self.assertEqual(self.quartz.events, [])


if __name__ == "__main__":
    unittest.main()
