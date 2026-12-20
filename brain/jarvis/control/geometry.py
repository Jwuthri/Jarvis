"""Screen geometry for control jobs: the mapping from screenshot pixels to screen points, and image sizes.

The model sees screenshots of the main display, shrunk so that their long edge is at most
``SCREENSHOT_LONG_EDGE`` pixels, and answers with pixel coordinates in the latest screenshot. Quartz
posts events in points of the global display space, whose origin is the top-left corner of the main
display. On a Retina display the captured image has two pixels per point before it is shrunk, so the
scale between the two is the ratio of the sizes, never a fixed factor.

Everything here is pure: tests cover the scale, the rounding and the refusal of coordinates outside
the screenshot.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# The long edge of the screenshots the model sees. The computer use documentation recommends display
# sizes around 1280x800 for desktop and web tasks and nothing above 1920x1080, and a screenshot of
# 1280 px stays within the stricter per-image limit that applies once a request holds more than 20
# images. Every screenshot stays in the conversation, so a small one also keeps a job's tokens down.
SCREENSHOT_LONG_EDGE = 1280

# The image limits of the models that take the computer_toolset_20260801 tool (Claude vision and
# computer use documentation): the toolset rejects a larger image instead of
# shrinking it, so a screenshot that breaks them is an error before it is sent.
MODEL_MAX_LONG_EDGE = 2576
MODEL_MAX_VISUAL_TOKENS = 4784
_PATCH = 28


@dataclass(frozen=True, slots=True)
class ImageSize:
    """A screenshot's size in pixels."""

    width: int
    height: int


@dataclass(frozen=True, slots=True)
class ScreenSize:
    """The main display's size in points."""

    width: float
    height: float


@dataclass(frozen=True, slots=True)
class Point:
    """A position in screen points, origin at the top-left corner of the main display."""

    x: float
    y: float

    def distance(self, other: Point) -> float:
        return math.hypot(self.x - other.x, self.y - other.y)


@dataclass(frozen=True, slots=True)
class Frame:
    """What the latest screenshot showed: its size in pixels, and the size in points of the area it shows
    (the main display, or in background mode one window), whose top-left corner is ``origin`` in global
    screen points."""

    image: ImageSize
    screen: ScreenSize
    origin: Point = Point(0.0, 0.0)


class OutOfRange(ValueError):
    """A coordinate the model sent is not a pixel of the latest screenshot."""


def visual_tokens(size: ImageSize) -> int:
    """The image's cost in visual tokens: one per 28x28 patch."""
    return math.ceil(size.width / _PATCH) * math.ceil(size.height / _PATCH)


def fits_model(size: ImageSize) -> bool:
    """Whether the model takes the image as it is."""
    return (
        0 < size.width <= MODEL_MAX_LONG_EDGE
        and 0 < size.height <= MODEL_MAX_LONG_EDGE
        and visual_tokens(size) <= MODEL_MAX_VISUAL_TOKENS
    )


def pixel(value: object, name: str) -> list[int]:
    """``value`` as an [x, y] pair of whole numbers, or OutOfRange naming the field ``name``.

    A number further from 0 than the longest image the model takes is refused here, so no message or
    note ever formats an arbitrarily large number from the model.
    """
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or not all(isinstance(item, int) and not isinstance(item, bool) and abs(item) <= MODEL_MAX_LONG_EDGE for item in value)
    ):
        raise OutOfRange(f"{name} must be [x, y] in whole pixels of the latest screenshot")
    return [value[0], value[1]]


def to_screen(xy: list[int], frame: Frame) -> Point:
    """The global screen point at the centre of pixel ``xy`` of the latest screenshot.

    A point is whole when the scale is at least one point per pixel; on a Retina display that was not
    shrunk (two pixels per point) both pixels of a point map to that point. Raises OutOfRange for a
    pixel outside the screenshot: the model must not reach past what it was shown.
    """
    x, y = xy
    image, screen = frame.image, frame.screen
    if not (0 <= x < image.width and 0 <= y < image.height):
        raise OutOfRange(f"[{x}, {y}] is outside the screenshot, which is {image.width}x{image.height} pixels")
    return Point(
        frame.origin.x + _axis(x, screen.width / image.width, screen.width),
        frame.origin.y + _axis(y, screen.height / image.height, screen.height),
    )


def _axis(value: int, scale: float, extent: float) -> float:
    # The centre of the pixel, rounded down to a whole point, kept inside the display.
    return float(min(math.floor((value + 0.5) * scale), math.ceil(extent) - 1))


def jpeg_size(data: bytes) -> ImageSize:
    """The width and height in a JPEG's start-of-frame segment. Raises ValueError when there is none."""
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG image")
    index = 2
    while index + 4 <= len(data):
        if data[index] != 0xFF:
            raise ValueError("a damaged JPEG image")
        marker = data[index + 1]
        if marker == 0xFF:  # fill byte
            index += 1
            continue
        if marker in (0x01, *range(0xD0, 0xD8)):  # markers without a length
            index += 2
            continue
        length = int.from_bytes(data[index + 2 : index + 4], "big")
        if length < 2:
            raise ValueError("a damaged JPEG image")
        # Start of frame: every SOFn except DHT (C4), JPG (C8) and DAC (CC).
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if index + 9 > len(data):
                break
            height = int.from_bytes(data[index + 5 : index + 7], "big")
            width = int.from_bytes(data[index + 7 : index + 9], "big")
            if width == 0 or height == 0:
                raise ValueError("a JPEG image without a size")
            return ImageSize(width, height)
        index += 2 + length
    raise ValueError("a JPEG image without a start-of-frame segment")
