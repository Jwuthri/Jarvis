"""One in-memory ScreenCaptureKit snapshot per request, on the driver's capture thread.

The caller checks Screen Recording permission first. Never replace a window filter with a display
filter. Only a short-lived single-window filter is reused. Every request gets new pixels.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from jarvis.control.driver import WindowArea
from jarvis.control.geometry import ImageSize, fits_model, jpeg_size


class OffscreenWindow(Exception):
    """Use the bounded system window capture when a target has no onscreen surface."""


def _wait(start: Callable[..., None], *args: Any, timeout: float = 0.4) -> Any:
    result: Future[Any] = Future()

    def complete(value: Any, error: Any) -> None:
        if error is not None or value is None:
            result.set_exception(RuntimeError("ScreenCaptureKit could not capture this source"))
        else:
            result.set_result(value)

    start(*args, complete)
    return result.result(timeout=timeout)


class WindowFilter:
    """One driver, one bound window. Never cache images or display filters."""

    def __init__(self) -> None:
        self._area: WindowArea | None = None
        self._source: Any = None
        self._expires = 0.0

    def bind(self, area: WindowArea | None) -> None:
        if area != self._area or area is None:
            self._source = None
            self._area = area

    def source(self, window_id: int, create: Callable[[int], Any]) -> Any:
        if self._area is None or self._area.window_id != window_id:
            return create(window_id)
        if self._source is None or time.monotonic() >= self._expires:
            self._source = create(window_id)
            self._expires = time.monotonic() + 5.0
        return self._source


def capture(window_id: int | None, long_edge: int, quality: int, *, filters: WindowFilter | None = None,
            timeout: float = 0.4) -> tuple[bytes, ImageSize]:
    # Lazy imports keep non-Mac brains and control-off sessions independent of PyObjC.
    import objc
    import Quartz as cg
    import ScreenCaptureKit as sc

    with objc.autorelease_pool():
        # Initialize the window server connection before creating a filter on a worker thread.
        main = cg.CGMainDisplayID()
        if window_id is not None:
            # Query only this window. Hidden windows and other Spaces can stall
            # enumeration or yield a stale surface. Let the existing -l path
            # capture the exact ID, without waiting on an unrelated display.
            info = cg.CGWindowListCopyWindowInfo(cg.kCGWindowListOptionIncludingWindow, window_id)
            if not info or not info[0].get(cg.kCGWindowIsOnscreen, False):
                raise OffscreenWindow
        enumerate_sources = sc.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_

        def window_filter(wid: int) -> Any:
            content = _wait(enumerate_sources, True, True, timeout=timeout)
            window = next((w for w in content.windows() if w.windowID() == wid), None)
            if window is None:
                raise LookupError("bound window unavailable")
            return sc.SCContentFilter.alloc().initWithDesktopIndependentWindow_(window)

        if window_id is None:
            content = _wait(enumerate_sources, True, True, timeout=timeout)
            display = next(d for d in content.displays() if d.displayID() == main)
            source = sc.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])
        else:
            source = filters.source(window_id, window_filter) if filters is not None else window_filter(window_id)
        size = source.contentRect().size
        scale = long_edge / max(size.width, size.height)
        target = ImageSize(max(1, round(size.width * scale)), max(1, round(size.height * scale)))
        if not fits_model(target):
            raise ValueError("invalid capture size")
        config = sc.SCStreamConfiguration.alloc().init()
        config.setWidth_(target.width)
        config.setHeight_(target.height)
        config.setShowsCursor_(False)
        config.setScalesToFit_(True)
        config.setIgnoreShadowsSingleWindow_(True)
        image = _wait(sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_, source, config, timeout=timeout)
        return _jpeg(image, target, quality)


def _jpeg(image: Any, target: ImageSize, quality: int) -> tuple[bytes, ImageSize]:
    import Quartz as cg
    from Foundation import NSMutableData

    buffer = NSMutableData.data()
    dest = cg.CGImageDestinationCreateWithData(buffer, "public.jpeg", 1, None)
    cg.CGImageDestinationAddImage(dest, image, {cg.kCGImageDestinationLossyCompressionQuality: quality / 100})
    if not cg.CGImageDestinationFinalize(dest):
        raise RuntimeError("JPEG encoding failed")
    data = bytes(buffer)
    if jpeg_size(data) != target:
        raise ValueError("unexpected JPEG geometry")
    return data, target


def scale_png(path: str, long_edge: int, quality: int) -> tuple[bytes, ImageSize]:
    """Scale the private screencapture PNG in process when the window is absent from ScreenCaptureKit."""
    import objc
    import Quartz as cg
    from Foundation import NSURL

    with objc.autorelease_pool():
        source = cg.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(path), None)
        if not source:
            raise ValueError("missing screenshot")
        image = cg.CGImageSourceCreateImageAtIndex(source, 0, None)
        if not image:
            raise ValueError("invalid screenshot")
        width, height = cg.CGImageGetWidth(image), cg.CGImageGetHeight(image)
        scale = long_edge / max(width, height)
        target = ImageSize(max(1, round(width * scale)), max(1, round(height * scale)))
        if not fits_model(target):
            raise ValueError("invalid capture size")
        canvas = cg.CGBitmapContextCreate(None, target.width, target.height, 8, 0,
                                          cg.CGColorSpaceCreateWithName(cg.kCGColorSpaceSRGB),
                                          cg.kCGImageAlphaNoneSkipLast)
        if not canvas:
            raise RuntimeError("could not allocate screenshot buffer")
        cg.CGContextSetInterpolationQuality(canvas, cg.kCGInterpolationHigh)
        cg.CGContextDrawImage(canvas, cg.CGRectMake(0, 0, target.width, target.height), image)
        return _jpeg(cg.CGBitmapContextCreateImage(canvas), target, quality)
