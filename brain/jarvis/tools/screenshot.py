"""The take_screenshot voice tool: save a screenshot of the window in front, or of the whole screen, and show it to the voice.

The PNG is saved at full size in ~/Pictures/Jarvis, named the way macOS names its own screenshots. A copy shrunk
for the model goes to the voice as one image, after a label line, as a control job's last screenshot does
(``Session._show_image``), so the voice can say what is on the screen now. Nothing is captured while an app on the
control deny list is in front (password stores, terminals, System Settings): its window, or the whole screen with
it in front, is never saved or sent.

``Grabber`` is the seam tests replace; the real one is ``control.macos_background.MacFrontScreen``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from jarvis.control.driver import DriverError, Screenshot
from jarvis.control.geometry import SCREENSHOT_LONG_EDGE
from jarvis.control.guards import DENIED_APPS
from jarvis.control.target import ControlTarget
from jarvis.tools.registry import Tool, ToolFailure, ToolOutcome

log = logging.getLogger(__name__)

NAME = "take_screenshot"
FOLDER = Path.home() / "Pictures" / "Jarvis"
DEADLINE_S = 40.0  # screencapture and sips may take 15 s each, then the image waits for the rate gate
DESCRIPTION = (
    "Take a screenshot of the user's screen now: save it as a picture file on their Mac and show it to you, "
    "so you can describe what is on the screen right now. Use it when the user asks for a screenshot, or "
    "asks what is on their screen or in an app now. It takes the window in front unless the user asks for "
    "the whole screen. It also posts the picture in this chat. To show the same picture again, "
    "set resend_last to true. That only reposts the last screenshot without capturing a new one."
)
PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "whole_screen": {"type": "boolean", "description": "True for the whole screen; false (the default) for the window in front."},
        "resend_last": {"type": "boolean", "description": "Repost this session's last screenshot in chat without taking another."},
    },
    "additionalProperties": False,
}
START_TEXT = "Taking a screenshot"
UNKNOWN_FRONT = "Jarvis could not tell which app is in front, so it takes no screenshot now."
DENIED = "Jarvis takes no screenshots while {app} is in front. Tell the user to bring another app to the front first."
SHOWN_NOTE = "The image of it is in the conversation now, after a [screenshot] line: describe it when the user asks what it shows."
NOT_SHOWN_NOTE = "You could not be shown the image; tell the user where it was saved."

Show = Callable[[Screenshot, str], Awaitable[bool]]  # (the shrunk copy, what it shows) -> whether the voice got it
Post = Callable[[Screenshot | None, str], Awaitable[bool]]  # None requests the last capture, never a disk lookup


class Grabber(Protocol):
    def front_app(self) -> ControlTarget | None:
        """The app in front, with its process id, or None when it cannot be told."""
        ...

    def grab(self, path: Path, *, pid: int | None, long_edge: int) -> Screenshot:
        """Save a full-size PNG at ``path`` of process ``pid``'s front window, or of the main display for None,
        and return a copy shrunk for the model. Raises DriverError."""
        ...


def free_path(folder: Path, now: datetime) -> Path:
    """``Screenshot 2026-12-20 at 21.12.37.png`` in ``folder``, with " (2)" and up when that name is taken."""
    stem = f"Screenshot {now:%Y-%m-%d} at {now:%H.%M.%S}"
    path, n = folder / f"{stem}.png", 2
    while path.exists():
        path, n = folder / f"{stem} ({n}).png", n + 1
    return path


def spoken_path(path: Path) -> str:
    """``path`` with the home folder written as ~."""
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def take_screenshot_tool(
    grabber: Grabber, denied: frozenset[str], show: Show, *, post: Post | None = None,
    folder: Path | None = None, now: Callable[[], datetime] = datetime.now
) -> Tool:
    """``denied``: the bundle ids of the control deny list in force (``guards.deny_list``); ``folder``: FOLDER,
    read at each call, when None."""

    async def handler(args: dict[str, Any]) -> ToolOutcome:
        if args.get("resend_last") is True:
            if post is not None and await post(None, ""):
                return ToolOutcome({"posted_in_chat": True, "note": "The previous screenshot is in chat again."}, "Sent screenshot again")
            return ToolOutcome(
                {"posted_in_chat": False, "error": "No screenshot available to resend in this session. Ask before taking a new one."},
                "No screenshot to resend", phase="denied",
            )
        whole = args.get("whole_screen") is True
        front = await asyncio.to_thread(grabber.front_app)
        if front is None:
            log.warning("take_screenshot refused: the app in front is unknown")
            return ToolOutcome({"error": UNKNOWN_FRONT}, "No screenshot: the app in front is unknown", phase="denied")
        if front.bundle_id in denied:
            app = DENIED_APPS.get(front.bundle_id, front.name)
            log.info("take_screenshot refused: %s is in front", front.bundle_id)
            return ToolOutcome({"error": DENIED.format(app=app)}, f"No screenshot while {app} is in front", phase="denied")
        what = "the whole screen" if whole else f"the {front.name} window"
        try:
            (folder or FOLDER).mkdir(parents=True, exist_ok=True)
            path = free_path(folder or FOLDER, now())
        except OSError as exc:
            raise ToolFailure(f"the Pictures folder could not be used ({type(exc).__name__})") from None
        try:
            shot = await asyncio.to_thread(grabber.grab, path, pid=None if whole else front.pid, long_edge=SCREENSHOT_LONG_EDGE)
        except DriverError as exc:
            log.warning("take_screenshot failed: %s", exc.reason)
            path.unlink(missing_ok=True)  # a PNG whose copy failed is not kept: a failure leaves no file
            raise ToolFailure(exc.reason) from None
        posted = await post(shot, path.name) if post is not None else False
        shown = await show(shot, what)
        log.info("take_screenshot: %s saved (%d bytes for the voice, %s)", path.name, len(shot.data), "shown" if shown else "not shown")
        result: dict[str, Any] = {"saved_to": spoken_path(path), "shows": what, "note": SHOWN_NOTE if shown else NOT_SHOWN_NOTE}
        if post is not None:
            result["posted_in_chat"] = posted
        return ToolOutcome(result, "Screenshot sent in chat" if posted else f"Saved {path.name}")

    return Tool(
        name=NAME,
        description=DESCRIPTION,
        parameters=PARAMETERS,
        handler=handler,
        scheduling="when_idle",  # as look_closely: the result must not cut the spoken preamble of the call
        start_text=START_TEXT,
        deadline_s=DEADLINE_S,
    )
