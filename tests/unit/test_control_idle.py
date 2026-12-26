"""A front-app task releases the screen promptly without interrupting a decision or an input."""
import asyncio
import unittest

from jarvis.control.live import LiveModel


class LiveIdleTest(unittest.IsolatedAsyncioTestCase):
    async def test_idle_deadline_releases_the_screen_without_an_extra_capture(self) -> None:
        model = LiveModel(idle_s=0.01, stream_s=1)
        await model.turn([], [{}], [])
        result = await asyncio.wait_for(model.turn([], [{}, {}], []), 1)
        self.assertEqual((result.stop_reason, result.tool_uses), ("end_turn", []))

    async def test_only_active_work_and_pending_answers_extend_an_idle_job(self) -> None:
        for waiting in (False, True):
            now = 10.0
            model = LiveModel(clock=lambda: now)
            await model.turn([], [{}], [])
            now += 13.0
            if waiting:
                model.wait_for_answer()
            else:
                model.in_action = lambda: True
            action = model.use("key", {"text": "Right"})
            pending = model.request([action])
            result = await model.turn([], [{}, {}], [])
            self.assertEqual(result.tool_uses, [action])
            model.in_action = lambda: False
            now += 13.0
            result = await model.turn([], [{}, {}], [])
            self.assertTrue(pending.done())
            self.assertEqual(result.stop_reason, "end_turn")
