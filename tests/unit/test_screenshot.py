"""take_screenshot with a fake capture: the saved file, the deny list, a failed capture and the hand-off to the voice."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from jarvis.control.driver import DriverError, Screenshot
from jarvis.control.geometry import ImageSize
from jarvis.control.guards import deny_list
from jarvis.control.target import ControlTarget
from jarvis.tools.registry import ToolFailure
from jarvis.tools.screenshot import NOT_SHOWN_NOTE, SHOWN_NOTE, free_path, take_screenshot_tool

GMAIL = ControlTarget("com.google.Chrome", "Google Chrome", 4242)
NOW = datetime(2026, 12, 20, 21, 12, 37)
SHOT = Screenshot(b"\xff\xd8JPEG", ImageSize(1280, 800))


class FakeGrabber:
    def __init__(self, front: ControlTarget | None = GMAIL) -> None:
        self.front = front
        self.grabs: list[tuple[Path | None, int | None]] = []
        self.fails: str | None = None

    def front_app(self) -> ControlTarget | None:
        return self.front

    def grab(self, path: Path | None, *, pid: int | None, long_edge: int) -> Screenshot:
        self.grabs.append((path, pid))
        if path is not None:
            path.write_bytes(b"\x89PNG")
        if self.fails is not None:
            raise DriverError(self.fails)
        return SHOT


class ScreenshotToolTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "Pictures" / "Jarvis"  # created by the tool
        self.grabber = FakeGrabber()
        self.shown: list[tuple[Screenshot, str]] = []
        self.accepts = True
        self.tool = take_screenshot_tool(self.grabber, deny_list(), self.show, folder=self.folder, now=lambda: NOW)

    async def show(self, shot: Screenshot, what: str) -> bool:
        self.shown.append((shot, what))
        return self.accepts

    async def test_the_front_window_is_saved_and_shown_to_the_voice(self) -> None:
        outcome = await self.tool.handler({})
        path = self.folder / "Screenshot 2026-12-20 at 21.12.37.png"
        self.assertEqual(self.grabber.grabs, [(path, GMAIL.pid)])
        self.assertEqual(path.read_bytes(), b"\x89PNG")
        self.assertEqual(self.shown, [(SHOT, "the Google Chrome window")])
        self.assertEqual(outcome.result, {"saved_to": str(path), "shows": "the Google Chrome window", "note": SHOWN_NOTE})
        self.assertEqual(outcome.phase, "ok")

    async def test_the_whole_screen_when_asked_and_a_second_one_gets_its_own_name(self) -> None:
        await self.tool.handler({})
        outcome = await self.tool.handler({"whole_screen": True})
        self.assertEqual(self.grabber.grabs[1], (self.folder / "Screenshot 2026-12-20 at 21.12.37 (2).png", None))
        self.assertEqual(outcome.result["shows"], "the whole screen")

    async def test_a_voice_that_did_not_get_the_image_is_told_to_say_where_it_went(self) -> None:
        self.accepts = False
        self.assertEqual((await self.tool.handler({})).result["note"], NOT_SHOWN_NOTE)

    async def test_nothing_is_taken_while_a_denied_app_is_in_front(self) -> None:
        self.grabber.front = ControlTarget("com.1password.1password", "1Password", 7)
        outcome = await self.tool.handler({"whole_screen": True})
        self.assertEqual(outcome.phase, "denied")
        self.assertIn("no screenshots while 1Password is in front", outcome.result["error"])
        self.assertEqual((self.grabber.grabs, self.shown), ([], []))
        self.assertFalse(self.folder.exists())

    async def test_an_allowed_app_follows_the_allow_list(self) -> None:
        self.grabber.front = ControlTarget("com.apple.Terminal", "Terminal", 7)
        tool = take_screenshot_tool(self.grabber, deny_list(["com.apple.Terminal"]), self.show, folder=self.folder, now=lambda: NOW)
        self.assertEqual((await tool.handler({})).phase, "ok")

    async def test_an_unknown_front_app_is_refused(self) -> None:
        self.grabber.front = None
        self.assertEqual((await self.tool.handler({})).phase, "denied")
        self.assertEqual(self.grabber.grabs, [])

    async def test_a_failed_capture_leaves_no_file(self) -> None:
        self.grabber.fails = "sips failed with exit code 1"
        with self.assertRaisesRegex(ToolFailure, "sips failed"):
            await self.tool.handler({})
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual(self.shown, [])

    def test_free_path_counts_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "Screenshot 2026-12-20 at 21.12.37.png").touch()
            (folder / "Screenshot 2026-12-20 at 21.12.37 (2).png").touch()
            self.assertEqual(free_path(folder, NOW).name, "Screenshot 2026-12-20 at 21.12.37 (3).png")
