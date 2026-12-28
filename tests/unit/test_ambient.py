import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from jarvis.decide import Answer
from jarvis.tools.ambient import ActivityMemory, Ambient, Target, classify
from jarvis.tools.registry import ToolFailure


class AmbientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ready = self.idle = True
        self.target = Target("example.app", 1, 123)
        self.enterContext(patch("jarvis.tools.ambient.resolve", return_value=self.target))
        self.sensor = self.enterContext(patch("jarvis.tools.ambient.observe", return_value=("build", "running")))
        self.model = AsyncMock()
        self.model.name = "real"
        self.answer = Answer("ambient_alert", "choice", choice="blocker", backend="real")
        self.model.decide.return_value = [self.answer]
        self.notify = AsyncMock(return_value=True)
        self.approve = AsyncMock(return_value=True)
        self.service = Ambient(self.folder, self.model, self.approve, self.notify,
                               lambda: self.ready, lambda: self.idle, frozenset())
        self.addAsyncCleanup(self.service.close)
        self.tools = {t.name: t.handler for t in self.service.tools()}
        self.args = dict(app="Example", project="Atlas", goal="both")

    async def until(self, check):
        async with asyncio.timeout(3):
            while not check():
                await asyncio.sleep(.02)

    def test_scope(self):
        self.assertEqual(classify("Atlas tests passed", "atlas"), ("test", "finished"))
        self.assertEqual(classify("Build failed | Atlas", "atlas"), ("build", "blocked"))
        for title in ["AtlasX build failed", "Atlas build not completed", "Atlas build passed?",
                      "Atlas job failed and tests passed", "Atlas build failed password=example123456",
                      "Atlas build passed but failed", "Atlas meeting finished"]:
            self.assertIsNone(classify(title, "atlas"), title)

    async def test_approval_and_denial(self):
        self.approve.return_value = False
        with self.assertRaises(ToolFailure):
            await self.tools["ambient_start"](self.args)
        self.service.denied = frozenset([self.target.bundle])
        with self.assertRaises(ToolFailure):
            await self.tools["ambient_start"](self.args)
        self.approve.assert_awaited_once()
        self.sensor.assert_not_called()
        self.ready = False
        with self.assertRaises(ToolFailure):
            await self.tools["recall_activity"]({"project": "Atlas"})

    async def test_transition_and_reload(self):
        await self.tools["ambient_start"](self.args)
        self.sensor.return_value = ("build", "blocked")
        await self.until(lambda: self.notify.await_count)
        await asyncio.sleep(.4)
        self.notify.assert_awaited_once_with("atlas build needs attention.")
        self.model.decide.assert_awaited_once()
        self.assertEqual(json.loads(self.model.decide.call_args.kwargs["text"]),
                         dict(goal="both", prior=["running"], activity="build", current="blocked"))
        await self.tools["ambient_stop"]({})
        memory = ActivityMemory(self.folder)
        self.assertEqual([e["state"] for e in memory.history("atlas")], ["running", "blocked"])
        self.assertEqual(memory.path.stat().st_mode & 0o777, 0o600)
        await self.tools["ambient_start"](self.args)
        await asyncio.sleep(.4)
        self.notify.assert_awaited_once()
        memory.record("other", "app", "test", "finished")
        self.approve.return_value = False
        with self.assertRaises(ToolFailure):
            await self.tools["forget_activity"]({"project": "Atlas"})
        self.assertEqual(len(memory.history("atlas")), 2)
        self.approve.return_value = True
        await self.tools["forget_activity"]({"project": "Atlas"})
        self.assertFalse(self.service.watch)
        self.assertEqual(memory.history("atlas"), [])
        self.assertTrue(memory.history("other"))

    async def test_busy_user_and_stale_alert(self):
        self.idle = False
        await self.tools["ambient_start"](self.args)
        self.sensor.return_value = ("build", "blocked")
        await self.until(lambda: self.model.decide.await_count)
        self.sensor.return_value = ("build", "running")
        await self.until(lambda: len(self.service.memory.history("atlas")) == 3)
        self.idle = True
        await asyncio.sleep(.35)
        self.notify.assert_not_awaited()

    async def test_fallback_and_changed_title(self):
        event = ("build", "blocked")
        self.answer.backend = "heuristic"
        self.sensor.return_value = event

        async def consider():
            return await self.service._consider(self.target, "atlas", "both", event, [], float("inf"))

        self.assertFalse(await consider())
        self.answer.backend = "real"
        self.sensor.return_value = None
        self.assertFalse(await consider())
        self.notify.assert_not_awaited()

    async def test_halt_during_inference(self):
        cancelled = asyncio.Event()

        async def slow(*args, **kw):
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.set()

        self.model.decide.side_effect = slow
        await self.tools["ambient_start"](self.args)
        self.sensor.return_value = ("build", "blocked")
        await self.until(lambda: self.model.decide.await_count)
        self.service.pause()
        await self.service.close()
        self.assertTrue(cancelled.is_set())
        self.notify.assert_not_awaited()
        self.assertFalse(self.service.watch)

    async def test_initial_and_unrequested_status_quiet(self):
        self.sensor.return_value = ("test", "blocked")
        await self.tools["ambient_start"]({**self.args, "goal": "blockers"})
        self.sensor.return_value = ("test", "finished")
        await self.until(lambda: len(self.service.memory.history("atlas")) == 2)
        self.model.decide.assert_not_awaited()
        self.notify.assert_not_awaited()

    async def test_prior_session_in_decision(self):
        ActivityMemory(self.folder).record("atlas", self.target.bundle, "build", "blocked")
        self.answer.choice = "recovered"
        await self.tools["ambient_start"](self.args)
        self.sensor.return_value = ("build", "finished")
        await self.until(lambda: self.notify.await_count)
        self.notify.assert_awaited_once_with("atlas build recovered.")
        data = json.loads(self.model.decide.call_args.kwargs["text"])
        self.assertEqual(data["prior"], ["blocked", "running"])

    async def test_watch_ends_on_sensor_failure(self):
        await self.tools["ambient_start"](self.args)
        self.sensor.side_effect = ToolFailure("Desktop locked")
        with self.assertLogs("jarvis.tools.ambient", level="WARNING"):
            await self.until(lambda: not self.service.watch)
        self.model.decide.assert_not_awaited()
        self.notify.assert_not_awaited()
