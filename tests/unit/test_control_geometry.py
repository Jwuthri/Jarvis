"""Screenshot pixels to screen points (Retina scale, rounding, out-of-range refused), image sizes and key names."""

import unittest

from jarvis.control.geometry import (
    SCREENSHOT_LONG_EDGE,
    Frame,
    ImageSize,
    OutOfRange,
    Point,
    ScreenSize,
    fits_model,
    jpeg_size,
    pixel,
    to_screen,
    visual_tokens,
)
from jarvis.control.keys import ForbiddenKey, KeyRefused, parse_combo, parse_modifiers


def jpeg(width: int, height: int) -> bytes:
    """A JPEG header with an APP0 segment and a baseline start-of-frame segment; no image data."""
    app0 = b"\xff\xe0" + (16).to_bytes(2, "big") + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0" + (17).to_bytes(2, "big") + b"\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x03" + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


MACBOOK = ScreenSize(1512.0, 982.0)  # points of a 14-inch MacBook Pro at its default scale


class MappingTest(unittest.TestCase):
    def test_a_shrunk_retina_screenshot_maps_to_points(self) -> None:
        frame = Frame(ImageSize(1280, 831), MACBOOK)
        self.assertEqual(to_screen([0, 0], frame), Point(0.0, 0.0))
        self.assertEqual(to_screen([640, 415], frame), Point(756.0, 491.0))  # floor(640.5 * 1.18125), floor(415.5 * 1.1817)
        self.assertEqual(to_screen([1279, 830], frame), Point(1511.0, 981.0))

    def test_an_unshrunk_retina_screenshot_has_two_pixels_per_point(self) -> None:
        frame = Frame(ImageSize(3024, 1964), MACBOOK)
        self.assertEqual(to_screen([100, 100], frame), Point(50.0, 50.0))
        self.assertEqual(to_screen([101, 101], frame), Point(50.0, 50.0))
        self.assertEqual(to_screen([3023, 1963], frame), Point(1511.0, 981.0))

    def test_one_pixel_per_point(self) -> None:
        frame = Frame(ImageSize(1280, 800), ScreenSize(1280.0, 800.0))
        self.assertEqual(to_screen([10, 20], frame), Point(10.0, 20.0))
        self.assertEqual(to_screen([1279, 799], frame), Point(1279.0, 799.0))

    def test_coordinates_outside_the_screenshot_are_refused(self) -> None:
        frame = Frame(ImageSize(1280, 831), MACBOOK)
        for xy in ([-1, 0], [0, -1], [1280, 0], [0, 831], [5000, 5000]):
            with self.subTest(xy=xy), self.assertRaisesRegex(OutOfRange, "outside the screenshot, which is 1280x831"):
                to_screen(xy, frame)

    def test_only_whole_pixel_pairs_are_coordinates(self) -> None:
        self.assertEqual(pixel([3, 4], "coordinate"), [3, 4])
        self.assertEqual(pixel((3, 4), "coordinate"), [3, 4])
        for value in (None, [1], [1, 2, 3], [1.5, 2], [True, 2], ["1", "2"], "1,2", {"x": 1}):
            with self.subTest(value=value), self.assertRaisesRegex(OutOfRange, "start_coordinate must be"):
                pixel(value, "start_coordinate")


class ImageTest(unittest.TestCase):
    def test_the_size_is_read_from_the_start_of_frame(self) -> None:
        self.assertEqual(jpeg_size(jpeg(1280, 831)), ImageSize(1280, 831))

    def test_a_progressive_frame_is_read_too(self) -> None:
        data = jpeg(800, 600).replace(b"\xff\xc0", b"\xff\xc2")
        self.assertEqual(jpeg_size(data), ImageSize(800, 600))

    def test_bad_images_are_errors(self) -> None:
        for data in (b"", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff\xd9", jpeg(0, 10), b"\xff\xd8\x00\x00\x00\x00"):
            with self.subTest(data=data[:8]), self.assertRaises(ValueError):
                jpeg_size(data)

    def test_the_model_limits(self) -> None:
        self.assertEqual(visual_tokens(ImageSize(1280, 831)), 46 * 30)
        self.assertTrue(fits_model(ImageSize(SCREENSHOT_LONG_EDGE, SCREENSHOT_LONG_EDGE)))
        self.assertFalse(fits_model(ImageSize(2577, 100)))
        self.assertFalse(fits_model(ImageSize(2576, 2576)))  # within the edge, over the visual tokens
        self.assertFalse(fits_model(ImageSize(0, 10)))


class KeysTest(unittest.TestCase):
    def test_names_and_combinations(self) -> None:
        combo = parse_combo("cmd+shift+T")
        self.assertEqual((combo.modifiers, combo.key, combo.code), (frozenset({"cmd", "shift"}), "t", 0x11))
        self.assertEqual(combo.names, ["shift", "cmd", "t"])
        self.assertEqual(parse_combo("Return").code, 0x24)
        self.assertEqual(parse_combo("Enter").key, "return")
        self.assertEqual(parse_combo("super+space").modifiers, frozenset({"cmd"}))
        self.assertEqual(parse_combo("alt+Tab").names, ["alt", "tab"])
        self.assertEqual(parse_combo("Page_Down").code, 0x79)

    def test_delete_is_forward_delete_and_backspace_the_mac_delete_key(self) -> None:
        self.assertEqual(parse_combo("Delete").code, 0x75)
        self.assertEqual(parse_combo("BackSpace").code, 0x33)

    def test_a_modifier_alone_is_a_key(self) -> None:
        combo = parse_combo("shift")
        self.assertEqual((combo.modifiers, combo.key, combo.code), (frozenset(), "shift", 0x38))

    def test_unknown_keys_are_refused(self) -> None:
        for text in ("", "+", "ctrl++", "hyper", "a+b", "ctrl+", None, 5, "x" * 200):
            with self.subTest(text=text), self.assertRaises(KeyRefused) as caught:
                parse_combo(text)
            self.assertNotIsInstance(caught.exception, ForbiddenKey)
            self.assertLess(len(str(caught.exception)), 140)

    def test_log_out_lock_force_quit_and_power_keys_are_forbidden(self) -> None:
        for text in (
            "cmd+shift+q", "cmd+alt+shift+q", "ctrl+cmd+q", "cmd+option+escape", "cmd+alt+shift+Escape",
            "super+alt+esc", "power", "ctrl+cmd+power", "ctrl+opt+cmd+eject", "XF86PowerOff",
        ):
            with self.subTest(text=text), self.assertRaises(ForbiddenKey):
                parse_combo(text)
        self.assertEqual(parse_combo("cmd+q").names, ["cmd", "q"])  # quitting one application is allowed

    def test_click_modifiers(self) -> None:
        self.assertEqual(parse_modifiers(None), frozenset())
        self.assertEqual(parse_modifiers("ctrl+shift"), frozenset({"ctrl", "shift"}))
        self.assertEqual(parse_modifiers("Command"), frozenset({"cmd"}))
        for text in ("", "a", "shift+a", 3):
            with self.subTest(text=text), self.assertRaises(KeyRefused):
                parse_modifiers(text)


if __name__ == "__main__":
    unittest.main()
