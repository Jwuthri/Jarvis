"""ControlWorker in background mode with a fake BackgroundDriver: one target app, its window alone, Jarvis's
own cursor, and the guards of the mode. Also the cursor messages of drive mode."""

import base64
import threading
import unittest
from typing import Any

from jarvis.control.driver import BackgroundDriver, DriverError, Screenshot, WindowArea
from jarvis.control.geometry import ImageSize, Point, ScreenSize
from jarvis.control.loop import (
    NO_POSITION_YET,
    NO_REACTION_LIMIT,
    NOT_IN_BACKGROUND,
    VIA_RESULT,
    WINDOW_MOVED,
    ControlStopped,
    ControlWorker,
    system_prompt,
)
from jarvis.control.guards import ControlLimits
from jarvis.control.target import ControlTarget, TargetError
from jarvis.worker.agent import WorkerFailed

from tests.unit.test_control_geometry import jpeg
from tests.unit.test_control_loop import SUMMARY, ControlFixture, shot
from tests.unit.test_worker_agent import ScriptedModel, text_turn, tool_turn

NOTES = ControlTarget("com.apple.Notes", "Notes", 501)
USERS_APP = "com.apple.Safari"
WINDOW = WindowArea(4711, Point(300.0, 80.0), ScreenSize(900.0, 640.0))


class FakeBackground(BackgroundDriver):
    """A BackgroundDriver for tests: Notes's 900x640-point window at (300, 80), screenshots of 900x640 pixels
    (one point per pixel), the user's Safari in front. It has no pointer: reading or moving the real
    pointer would fail."""

    def __init__(self) -> None:
        self.target: ControlTarget | None = None
        self.resolved: list[str | None] = []
        self.ended = 0
        self.area: WindowArea | None = WINDOW
        self.shots: list[bytes] = []  # the data of the next screenshots; the same IMAGE when empty
        self.front: str | None = USERS_APP
        self.gone: str | None = None
        self.keyboard: str | None = None
        self.keyboard_asked: list[bool] = []
        self.via = "accessibility"
        self.begin_error: DriverError | None = None
        self.during_input: Any = None
        self.posted: list[tuple[Any, ...]] = []
        self.released = 0
        self.last_via: str | None = None

    def resolve(self, name: str | None) -> ControlTarget:
        self.resolved.append(name)
        if name == "Terminal":
            return ControlTarget("com.apple.Terminal", "Terminal", 77)
        return NOTES

    def begin(self, target: ControlTarget, stop: threading.Event) -> ControlTarget:
        if self.begin_error is not None:
            raise self.begin_error
        self.target = target
        return target

    def end(self) -> None:
        self.ended += 1

    def window(self) -> WindowArea | None:
        return self.area

    def screenshot(self, long_edge: int) -> Screenshot:
        assert self.area is not None
        data = self.shots.pop(0) if self.shots else jpeg(900, 640)
        self.posted.append(("screenshot", self.area.window_id))
        return Screenshot(data, ImageSize(900, 640), window=self.area)

    def frontmost_app(self) -> str | None:
        return self.front

    def target_refusal(self) -> str | None:
        return self.gone

    def keyboard_refusal(self, *, typing: bool) -> str | None:
        self.keyboard_asked.append(typing)
        return self.keyboard

    def _input(self, *event: Any, via: str | None = None) -> None:
        if self.during_input is not None:
            self.during_input()
        self.posted.append(event)
        self.last_via = via or self.via

    def move(self, to: Point) -> None:
        self._input("move", to.x, to.y, via="cursor")

    def click(self, at: Point, *, button: str, count: int, modifiers: frozenset[str]) -> None:
        self._input("click", at.x, at.y, button, count, tuple(sorted(modifiers)))

    def drag(self, start: Point, end: Point, *, modifiers: frozenset[str], stop: threading.Event) -> None:
        self._input("drag", start.x, start.y, end.x, end.y)

    def scroll(self, at: Point, *, direction: str, amount: int, modifiers: frozenset[str]) -> None:
        self._input("scroll", at.x, at.y, direction, amount)

    def type_text(self, text: str, *, stop: threading.Event) -> None:
        self._input("type", text)

    def key(self, combo: Any) -> None:
        self._input("key", "+".join(combo.names))

    def release_all(self) -> None:
        self.released += 1


class BackgroundFixture(ControlFixture):
    def setUp(self) -> None:
        super().setUp()
        self.background = FakeBackground()
        self.cursor: list[dict[str, Any]] = []
        self.frames: list[dict[str, Any]] = []

    async def on_cursor(self, message: dict[str, Any]) -> None:
        (self.frames if message["type"] == "job.frame" else self.cursor).append(message)

    def background_worker(self, model: ScriptedModel, **kwargs: Any) -> ControlWorker:
        kwargs.setdefault("clock", self.clock)
        kwargs.setdefault("sleep", self.clock.sleep)
        return ControlWorker(model, self.background, self.audit, **kwargs)

    async def run_background(self, model: ScriptedModel, target: ControlTarget = NOTES, **kwargs: Any) -> Any:
        worker = self.background_worker(model, **kwargs)
        return await worker.run("job-1", "add milk to the list", self.on_step, stop=self.stop, target=target, on_cursor=self.on_cursor)

    def inputs(self) -> list[tuple[Any, ...]]:
        return [event for event in self.background.posted if event[0] != "screenshot"]


class BackgroundRunTest(BackgroundFixture):
    async def test_a_job_acts_in_the_target_window_only(self) -> None:
        model = ScriptedModel([
            tool_turn(shot()),
            tool_turn(("left_click", {"coordinate": [100, 50]}), ("type", {"text": "milk"}), ("key", {"text": "Return"})),
            text_turn(SUMMARY),
        ])
        result = await self.run_background(model)
        self.assertEqual(result.summary, "I opened the page and filled in the form.")
        # Pixel (100, 50) of the window's screenshot is global point (300 + 100, 80 + 50).
        self.assertEqual(self.inputs(), [("click", 400.0, 130.0, "left", 1, ()), ("type", "milk"), ("key", "return")])
        self.assertEqual(self.background.target, NOTES)
        self.assertEqual((self.background.ended, self.background.released), (1, 1))
        system = model.requests[0][0]
        self.assertEqual(system[0]["text"], system_prompt(ControlLimits(), mode="background"))
        self.assertIn("moving the mouse", system_prompt(ControlLimits(), mode="dry-run"))
        self.assertNotIn("moving the mouse", system[0]["text"])
        self.assertEqual(system[1]["text"], "The app this job works in: Notes (com.apple.Notes).\nThe goal, in the user's words:\nadd milk to the list")
        for block in self.results(model, 2):
            self.assertEqual(block["content"], [{"type": "text", "text": VIA_RESULT["accessibility"]}])
        self.assertEqual([line.get("via") for line in self.actions()], [None, "accessibility", "accessibility", "accessibility"])
        self.assertEqual(self.actions()[1]["frontmost"], USERS_APP)

    async def test_a_background_frame_shows_the_target_window_alone(self) -> None:
        await self.run_background(ScriptedModel([tool_turn(shot()), text_turn(SUMMARY)]))
        self.assertEqual(len(self.frames), 1)
        self.assertEqual(self.frames[0]["area"], {"x": 300.0, "y": 80.0, "w": 900.0, "h": 640.0})

    async def test_the_cursor_messages_name_the_window_and_never_the_typed_text(self) -> None:
        model = ScriptedModel([
            tool_turn(shot()),
            tool_turn(("left_click", {"coordinate": [100, 50]}), ("type", {"text": "a secret note"})),
            text_turn(SUMMARY),
        ])
        await self.run_background(model)
        window = {"id": 4711, "app": "Notes", "bundle_id": "com.apple.Notes", "x": 300.0, "y": 80.0, "w": 900.0, "h": 640.0}
        self.assertEqual(self.cursor[0], {
            "type": "cursor", "job_id": "job-1", "phase": "begin", "mode": "background", "x": 400.0, "y": 130.0,
            "label": "click at 100, 50", "window": window,
        })
        self.assertEqual(self.cursor[1]["phase"], "end")
        self.assertEqual(self.cursor[1]["outcome"], "done")
        # Typing happens where Jarvis's cursor last acted.
        self.assertEqual((self.cursor[2]["x"], self.cursor[2]["y"], self.cursor[2]["label"]), (400.0, 130.0, "type 13 characters"))
        self.assertNotIn("secret", repr(self.cursor))

    async def test_the_target_is_required_in_background_mode_and_refused_elsewhere(self) -> None:
        worker = self.background_worker(ScriptedModel([text_turn(SUMMARY)]))
        with self.assertRaisesRegex(ValueError, "target app in background mode"):
            await worker.run("job-1", "goal", self.on_step, stop=self.stop)
        drive = self.worker(ScriptedModel([text_turn(SUMMARY)]))
        with self.assertRaisesRegex(ValueError, "target app in background mode"):
            await drive.run("job-1", "goal", self.on_step, stop=self.stop, target=NOTES)

    async def test_a_target_that_cannot_be_started_ends_the_job(self) -> None:
        self.background.begin_error = DriverError("Notes did not start within 10 seconds")
        with self.assertRaisesRegex(WorkerFailed, "could not start working in Notes: Notes did not start"):
            await self.run_background(ScriptedModel([text_turn(SUMMARY)]))
        self.assertEqual(self.background.ended, 1)

    async def test_a_stop_while_binding_the_target_stops_the_job(self) -> None:
        def stopped_begin(target: ControlTarget, stop: threading.Event) -> ControlTarget:
            stop.set()
            return target

        self.background.begin = stopped_begin  # type: ignore[method-assign]
        with self.assertRaises(ControlStopped):
            await self.run_background(ScriptedModel([text_turn(SUMMARY)]))


class BackgroundGuardTest(BackgroundFixture):
    async def test_global_shortcuts_are_refused(self) -> None:
        model = ScriptedModel([
            tool_turn(shot()),
            tool_turn(("key", {"text": "cmd+Tab"})),
            tool_turn(("key", {"text": "cmd+q"})),
            tool_turn(("key", {"text": "cmd+shift+4"})),
            tool_turn(("key", {"text": "cmd+c"})),
            text_turn(SUMMARY),
        ])
        await self.run_background(model)
        for request, effect in ((2, "switch apps"), (3, "quit the app"), (4, "take a screenshot")):
            block = self.results(model, request)[0]
            self.assertTrue(block["is_error"])
            self.assertIn(f"it would {effect}", block["content"])
        self.assertEqual(self.inputs(), [("key", "cmd+c")])
        self.assertEqual([line["verdict"] for line in self.actions()[1:4]], ["denied"] * 3)

    async def test_drags_and_right_clicks_are_refused(self) -> None:
        model = ScriptedModel([
            tool_turn(shot()),
            tool_turn(("left_click_drag", {"start_coordinate": [10, 10], "coordinate": [50, 50]})),
            tool_turn(("right_click", {"coordinate": [10, 10]})),
            text_turn(SUMMARY),
        ])
        await self.run_background(model)
        self.assertEqual(self.results(model, 2)[0]["content"], NOT_IN_BACKGROUND["left_click_drag"])
        self.assertEqual(self.results(model, 3)[0]["content"], NOT_IN_BACKGROUND["right_click"])
        self.assertEqual(self.inputs(), [])

    async def test_jarvis_keeps_out_of_the_target_while_it_is_in_front(self) -> None:
        self.background.front = "com.apple.Notes"
        model = ScriptedModel([tool_turn(shot()), tool_turn(("left_click", {"coordinate": [100, 50]}), ("type", {"text": "x"})), text_turn(SUMMARY)])
        await self.run_background(model)
        self.assertIn("Notes is in front, so the user may be using it", self.results(model, 2)[0]["content"])
        self.assertEqual(self.inputs(), [])

    async def test_typing_asks_for_a_text_field_and_keys_only_for_a_safe_focus(self) -> None:
        model = ScriptedModel([tool_turn(shot()), tool_turn(("type", {"text": "x"}), ("key", {"text": "cmd+c"})), text_turn(SUMMARY)])
        await self.run_background(model)
        self.assertEqual(self.background.keyboard_asked, [True, False])

    async def test_more_global_shortcuts_are_refused(self) -> None:
        model = ScriptedModel([
            tool_turn(shot()), tool_turn(("key", {"text": "ctrl+2"})), tool_turn(("key", {"text": "ctrl+cmd+f"})),
            tool_turn(("key", {"text": "ctrl+F2"})), text_turn(SUMMARY),
        ])
        await self.run_background(model)
        for request in (2, 3, 4):
            self.assertTrue(self.results(model, request)[0]["is_error"])
        self.assertEqual(self.inputs(), [])

    async def test_the_users_pointer_is_never_read_and_moving_the_cursor_posts_nothing(self) -> None:
        model = ScriptedModel([tool_turn(shot()), tool_turn(("mouse_move", {"coordinate": [10, 10]})), text_turn(SUMMARY)])
        await self.run_background(model)  # FakeBackground has no pointer(): reading it would raise
        self.assertEqual(self.inputs(), [("move", 310.0, 90.0)])
        self.assertEqual(self.results(model, 2)[0]["content"], [{"type": "text", "text": VIA_RESULT["cursor"]}])

    async def test_a_click_without_a_coordinate_needs_a_cursor_position_first(self) -> None:
        model = ScriptedModel([tool_turn(shot()), tool_turn(("left_click", {})), text_turn(SUMMARY)])
        await self.run_background(model)
        self.assertEqual(self.results(model, 2)[0]["content"], NO_POSITION_YET)
        self.assertEqual(self.inputs(), [])

    async def test_a_window_that_moved_refuses_pointed_actions_until_a_new_screenshot(self) -> None:
        model = ScriptedModel([
            tool_turn(shot()),
            tool_turn(("left_click", {"coordinate": [100, 50]})),
            tool_turn(shot()),
            tool_turn(("left_click", {"coordinate": [100, 50]})),
            text_turn(SUMMARY),
        ])

        async def on_step(step: Any) -> None:
            # The user drags the window away right after the first screenshot.
            if step.note.startswith("click") and self.background.area == WINDOW:
                self.background.area = WindowArea(4711, Point(500.0, 80.0), ScreenSize(900.0, 640.0))

        worker = self.background_worker(model)
        await worker.run("job-1", "goal", on_step, stop=self.stop, target=NOTES, on_cursor=self.on_cursor)
        self.assertEqual(self.results(model, 2)[0]["content"], WINDOW_MOVED)
        # After the new screenshot the click maps into the window where it is now.
        self.assertEqual(self.inputs(), [("click", 600.0, 130.0, "left", 1, ())])

    async def test_typing_is_refused_where_the_driver_refuses_the_keyboard(self) -> None:
        self.background.keyboard = "a password field has the focus, so Jarvis does not type or press keys now"
        model = ScriptedModel([tool_turn(shot()), tool_turn(("type", {"text": "hunter2"})), tool_turn(("key", {"text": "Return"})), text_turn(SUMMARY)])
        await self.run_background(model)
        self.assertEqual(self.inputs(), [])
        self.assertIn("password field", self.results(model, 2)[0]["content"])
        self.assertIn("password field", self.results(model, 3)[0]["content"])

    async def test_an_app_that_comes_to_the_front_ends_the_job(self) -> None:
        def steal() -> None:
            self.background.front = "com.apple.Notes"

        self.background.during_input = steal
        model = ScriptedModel([tool_turn(shot()), tool_turn(("left_click", {"coordinate": [100, 50]})), text_turn(SUMMARY)])
        with self.assertRaisesRegex(WorkerFailed, "an app came to the front while Jarvis worked in Notes"):
            await self.run_background(model)
        self.assertEqual(self.cursor[-1]["outcome"], "failed")
        self.assertEqual(self.background.released, 1)

    async def test_an_app_that_does_not_react_ends_the_job(self) -> None:
        same = jpeg(900, 640) + b"THE-SAME-WINDOW"
        self.background.shots = [same] * (NO_REACTION_LIMIT + 1)
        self.background.via = "events"
        script: list[Any] = [tool_turn(shot())]
        for _ in range(NO_REACTION_LIMIT):
            script += [tool_turn(("left_click", {"coordinate": [100, 50]})), tool_turn(shot())]
        model = ScriptedModel([*script, text_turn(SUMMARY)])
        with self.assertRaisesRegex(WorkerFailed, "Notes did not react to Jarvis's background input"):
            await self.run_background(model)
        self.assertEqual(len(self.inputs()), NO_REACTION_LIMIT)

    async def test_a_window_that_changes_resets_the_count(self) -> None:
        same = jpeg(900, 640) + b"SAME"
        self.background.shots = [same, same, same, jpeg(900, 640) + b"CHANGED", jpeg(900, 640) + b"CHANGED"]
        script: list[Any] = [tool_turn(shot())]
        for _ in range(4):
            script += [tool_turn(("left_click", {"coordinate": [100, 50]})), tool_turn(shot())]
        model = ScriptedModel([*script, text_turn(SUMMARY)])
        result = await self.run_background(model)
        self.assertEqual(result.summary, "I opened the page and filled in the form.")

    async def test_screenshots_without_input_in_between_are_not_counted(self) -> None:
        same = jpeg(900, 640) + b"SAME"
        self.background.shots = [same] * 6
        model = ScriptedModel([tool_turn(shot(), shot(), shot(), shot(), shot(), shot()), text_turn(SUMMARY)])
        await self.run_background(model)

    async def test_a_target_that_quit_ends_the_job(self) -> None:
        self.background.gone = "Notes is no longer running as it was when the job started"
        model = ScriptedModel([tool_turn(shot()), tool_turn(("left_click", {"coordinate": [100, 50]})), text_turn(SUMMARY)])
        with self.assertRaisesRegex(WorkerFailed, "Notes is no longer running"):
            await self.run_background(model)
        self.assertEqual(self.inputs(), [])

    async def test_an_unknown_app_in_front_refuses_input(self) -> None:
        self.background.front = None
        model = ScriptedModel([tool_turn(shot()), tool_turn(("left_click", {"coordinate": [100, 50]})), text_turn(SUMMARY)])
        await self.run_background(model)
        self.assertIn("could not tell which app is in front", self.results(model, 2)[0]["content"])
        self.assertEqual(self.inputs(), [])


class TargetTest(BackgroundFixture):
    async def test_resolve_target_reads_the_driver_and_refuses_the_deny_list(self) -> None:
        worker = self.background_worker(ScriptedModel([]))
        self.assertEqual(await worker.resolve_target(None), NOTES)
        self.assertEqual(await worker.resolve_target("Notes"), NOTES)
        with self.assertRaisesRegex(TargetError, r"Jarvis does not work in Terminal \(com.apple.Terminal\)"):
            await worker.resolve_target("Terminal")
        self.assertEqual(self.background.resolved, [None, "Notes", "Terminal"])
        self.assertEqual(worker.mode, "background")

    async def test_a_denied_target_is_refused_again_when_the_job_starts(self) -> None:
        with self.assertRaisesRegex(WorkerFailed, "does not work in Terminal"):
            await self.run_background(ScriptedModel([text_turn(SUMMARY)]), target=ControlTarget("com.apple.Terminal", "Terminal", 77))
        self.assertIsNone(self.background.target)

    async def test_other_modes_have_no_target(self) -> None:
        drive = self.worker(ScriptedModel([]))
        self.assertIsNone(await drive.resolve_target(None))
        with self.assertRaisesRegex(TargetError, "only to control jobs in background mode"):
            await drive.resolve_target("Notes")


class DriveCursorTest(BackgroundFixture):
    async def test_drive_mode_reports_its_cursor_without_a_window(self) -> None:
        model = ScriptedModel([tool_turn(shot()), tool_turn(("left_click", {"coordinate": [640, 415]})), text_turn(SUMMARY)])
        await self.worker(model).run("job-1", "goal", self.on_step, stop=self.stop, on_cursor=self.on_cursor)
        self.assertEqual(self.cursor, [
            {"type": "cursor", "job_id": "job-1", "phase": "begin", "mode": "drive", "x": 756.0, "y": 491.0, "label": "click at 640, 415"},
            {"type": "cursor", "job_id": "job-1", "phase": "end", "mode": "drive", "x": 756.0, "y": 491.0, "label": "click at 640, 415", "outcome": "done"},
        ])

    async def test_each_screenshot_goes_to_the_client_as_a_frame_of_the_whole_screen(self) -> None:
        model = ScriptedModel([tool_turn(shot()), tool_turn(shot()), text_turn(SUMMARY)])
        await self.worker(model).run("job-1", "goal", self.on_step, stop=self.stop, on_cursor=self.on_cursor)
        self.assertEqual([(f["job_id"], f["step"], f["media_type"]) for f in self.frames], [("job-1", 1, "image/jpeg"), ("job-1", 2, "image/jpeg")])
        self.assertEqual(self.frames[0]["area"], {"x": 0.0, "y": 0.0, "w": 1512.0, "h": 982.0})
        self.assertEqual(base64.b64decode(self.frames[0]["data"]), self.driver.shot.data)

    async def test_no_frame_while_a_denied_app_is_in_front(self) -> None:
        self.driver.front = "com.apple.Terminal"
        model = ScriptedModel([tool_turn(shot()), text_turn(SUMMARY)])
        await self.worker(model).run("job-1", "goal", self.on_step, stop=self.stop, on_cursor=self.on_cursor)
        self.assertEqual(self.frames, [])

    async def test_no_frame_while_the_app_in_front_is_unknown(self) -> None:
        self.driver.front = None
        model = ScriptedModel([tool_turn(shot()), text_turn(SUMMARY)])
        await self.worker(model).run("job-1", "goal", self.on_step, stop=self.stop, on_cursor=self.on_cursor)
        self.assertEqual(self.frames, [])

    async def test_frames_are_never_written_to_the_audit_log(self) -> None:
        model = ScriptedModel([tool_turn(shot()), text_turn(SUMMARY)])
        await self.worker(model).run("job-1", "goal", self.on_step, stop=self.stop, on_cursor=self.on_cursor)
        written = "".join(path.read_text() for path in self.audit_dir.rglob("*") if path.is_file())
        self.assertNotIn(self.frames[0]["data"], written)

    async def test_a_failing_cursor_callback_does_not_stop_the_job(self) -> None:
        async def broken(message: dict[str, Any]) -> None:
            raise RuntimeError("the client went away")

        model = ScriptedModel([tool_turn(shot()), tool_turn(("left_click", {"coordinate": [640, 415]})), text_turn(SUMMARY)])
        with self.assertLogs("jarvis.control.loop", "ERROR"):
            result = await self.worker(model).run("job-1", "goal", self.on_step, stop=self.stop, on_cursor=broken)
        self.assertEqual(result.summary, "I opened the page and filled in the form.")


if __name__ == "__main__":
    unittest.main()
