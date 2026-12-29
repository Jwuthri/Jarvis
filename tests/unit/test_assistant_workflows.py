import asyncio
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jarvis.memory import MemoryStore
from jarvis.tools.agent_team import AgentTeam
from jarvis.tools.browser import Browser
from jarvis.tools.demonstration import Demonstrations
from jarvis.tools.native import NativeMac
from jarvis.tools.notifications import Notifications
from jarvis.tools.projects import ProjectStore
from jarvis.tools.registry import ToolFailure
from jarvis.tools.undo import UndoJournal
from jarvis.tools.verification import Verifier
from jarvis.worker.agent import WorkerFailed
from tests.unit.test_session import SessionTestCase
from tests.unit.test_worker_jobs import FakeWorker


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.approve = AsyncMock(return_value=True)
        self.projects = ProjectStore(self.root, self.approve)
        self.undo = UndoJournal(self.approve, lambda: True)
        self.notify = AsyncMock()

    async def test_project_persists_and_isolates_jobs(self):
        run = self.projects.tools()[0].handler
        await run(dict(operation="open",project="Orion"))
        await run(dict(operation="checkpoint",decision="Use SQLite",next="Test restart"))
        self.projects.track(SimpleNamespace(phase="started",job_id="one"))
        self.projects.track(SimpleNamespace(phase="done",job_id="one",text="Checked storage"))
        self.projects.track(SimpleNamespace(phase="started",job_id="two"))
        await run(dict(operation="open",project="Delta"))
        self.projects.track(SimpleNamespace(phase="done",job_id="two",text="Private result"))
        stored = ProjectStore(self.root,self.approve)
        self.assertIsNone(stored.active)
        self.assertEqual(stored.context("delta")["recent"], [])
        self.assertIn("Checked storage", str(stored.context("orion")))
        self.assertEqual(stored.context("orion")["latest"]["next"], "Test restart")
        self.assertEqual(stored.path.stat().st_mode & 0o777, 0o600)
        self.approve.return_value = False
        with self.assertRaises(ToolFailure):
            await run(dict(operation="delete",project="Orion"))
        self.assertIn("orion", stored.data["projects"])

    async def test_agent_concurrency_failure_and_billing(self):
        calls, charges = [], []
        async def worker(job, goal, step, *, access):
            self.assertEqual(access, "read")
            calls.append(job)
            await asyncio.sleep(.01)
            self.assertEqual(len(calls), 3)
            await step(SimpleNamespace(cost_usd=.1))
            if job.endswith("tests"):
                raise WorkerFailed("busy", cost_usd=.2)
            return SimpleNamespace(summary=goal, cost_usd=.3)

        team = AgentTeam(SimpleNamespace(run=worker),self.approve,lambda: True,self.notify,charges.append,None)
        result = await team.tools()[0].handler({"operation":"start","goal":"Review caching"})
        self.assertEqual(result.result["status"],"started")
        await team.task
        self.assertEqual(len(set(calls)), 3)
        self.assertAlmostEqual(sum(charges),.8)
        self.assertEqual(team.results["tests"]["state"], "failed")
        self.assertEqual(team.results["review"]["state"], "done")
        self.notify.assert_awaited_once()

    async def test_agent_decline_and_cancel(self):
        gate = asyncio.Event()
        async def hold(*args,**kwargs):
            await gate.wait()
        team = AgentTeam(SimpleNamespace(run=hold),self.approve,lambda: True,self.notify,lambda _:None,None)
        self.approve.return_value = False
        with self.assertRaises(ToolFailure):
            await team.run("",dict(operation="start",goal="Check files"))
        self.approve.return_value = True
        await team.run("",dict(operation="start",goal="Check files"))
        await asyncio.sleep(.01)
        with self.assertRaises(ToolFailure):
            await team.run("",dict(operation="start",goal="Another"))
        await team.close()
        self.notify.assert_not_awaited()

    async def test_digest_focus_busy_and_duplicate(self):
        now = [1]
        available = [True]
        notices = Notifications(lambda:available[0],self.notify,lambda: now[0])
        self.addCleanup(notices.reset)
        await notices.run("",dict(operation="focus",minutes=5))
        self.assertTrue(notices.hold("Updates"))
        self.assertTrue(notices.hold("updates"))
        self.assertFalse(notices.hold("Important reminder",reminder=True))
        self.assertEqual(len(notices.pending),1)
        now[0] += 310
        self.assertFalse(notices.hold("Another update"))
        available[0] = False
        self.assertTrue(notices.hold("No interruption",reminder=True))
        result = await notices.run("",dict(operation="digest"))
        self.assertIn("No interruption", result.result["untrusted_digest"])
        self.assertFalse(notices.pending)

    async def test_undo_refusal_and_stale_change(self):
        restore = AsyncMock(return_value=False)
        self.undo.add("first",restore)
        self.approve.return_value = False
        with self.assertRaises(ToolFailure):
            await self.undo.run("",dict(operation="undo"))
        restore.assert_not_awaited()
        self.approve.return_value = True
        with self.assertRaises(ToolFailure):
            await self.undo.run("",dict(operation="undo"))
        self.assertFalse(self.undo.changes)

    async def test_worker_undo_preserves_snapshot_identity(self):
        jobs = SimpleNamespace(undo=AsyncMock())
        self.undo.worker(jobs, SimpleNamespace(job_id="job-4"))
        change = (await self.undo.run("", {"operation":"list"})).result["changes"][0]
        await self.undo.run("", {"operation":"undo","id":change["id"]})
        jobs.undo.assert_awaited_once_with("job-4")
        with self.assertRaises(ToolFailure):
            await self.undo.run("", {"operation":"undo","id":change["id"]})

    async def test_focus_digest_delivered_only_when_idle(self):
        available = [False]
        notices = Notifications(lambda:available[0],self.notify)
        self.addCleanup(notices.reset)
        self.assertTrue(notices.hold("Build complete"))
        self.notify.assert_not_awaited()
        available[0] = True
        await asyncio.wait_for(notices.timer, 4)
        self.notify.assert_awaited_once()
        self.assertIn("Build complete",self.notify.await_args.args[0])

    async def test_audio_undo_uses_exact_state_and_declines_manual_edits(self):
        native = NativeMac(self.approve,Verifier())
        native.journal = self.undo
        state = {"volume":30, "muted":True}
        async def change(*args):
            state["volume"] = int(args[-1].split("volume ")[-1].split()[0])
        async def read():
            return state.copy()
        with patch("jarvis.tools.native.audio_state",read), patch("jarvis.tools.native.command",change):
            await native.run("mac_set_audio",{"volume":60})
            await self.undo.run("",{"operation":"undo"})
            self.assertEqual(state["volume"],30)
            await native.run("mac_set_audio",{"volume":60})
            state["volume"] = 50
            with self.assertRaises(ToolFailure):
                await self.undo.run("",{"operation":"undo"})
            self.assertEqual(state["volume"],50)

    @unittest.skipUnless(importlib.util.find_spec("playwright"),"Install the browser extra")
    async def test_chromium_demonstration_restart_replay_undo(self):
        browser = Browser(self.approve,self.root,headless=True)
        browser.journal = self.undo
        self.addAsyncCleanup(browser.close)
        browser.context = await browser.new_context()
        browser.context.on("page",browser.register)
        url = "https://example.com/form"
        html = """<label>City<input></label><label>Updates<input type=checkbox></label>
                  <label>Secret<input type=password></label>"""
        await browser.context.route("**/*",lambda r:r.fulfill(body=html,content_type="text/html"))
        page = await browser.context.new_page()
        await page.goto(url)
        demo = Demonstrations(browser,self.projects,self.approve,lambda: True)
        run = demo.tools()[0].handler
        await run(dict(operation="start",name="profile",tab=1))
        await page.get_by_label("City").fill("Lisbon")
        await page.get_by_label("Updates").check()
        await page.get_by_label("Secret").fill("example-secret")
        result = await run(dict(operation="finish"))
        self.assertEqual(result.result["steps"],2)
        self.assertNotIn("Lisbon",self.projects.path.read_text())
        self.assertNotIn("secret",self.projects.path.read_text().lower())
        await page.reload()
        run = Demonstrations(browser,ProjectStore(self.root,self.approve),self.approve,lambda:True).tools()[0].handler
        args = dict(operation="replay",name="profile",tab=1,values=json.dumps({"City":"Paris"}))
        result = await run(args)
        self.assertTrue(result.result["verified"])
        self.assertTrue(await page.get_by_label("Updates").is_checked())
        self.assertEqual(await page.get_by_label("City").input_value(),"Paris")
        await self.undo.run("",{"operation":"undo"})
        self.assertFalse(await page.get_by_label("Updates").is_checked())
        await page.get_by_label("City").fill("London")
        with self.assertRaises(ToolFailure):
            await self.undo.run("",{"operation":"undo"})
        self.assertEqual(await page.get_by_label("City").input_value(),"London")
        await page.goto(url+"-other")
        with self.assertRaises(ToolFailure):
            await run(args)


class SessionTests(SessionTestCase):
    async def test_registration_and_schedule_undo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = self.make_session(worker=FakeWorker(),options={"assistant":True,"memory":MemoryStore(root),
                "schedule_dir":root, "browser_downloads":root})
            link = await self.attach()
            model = await self.start_live(link)
            names = {t["name"] for t in model.config.tools}
            self.assertTrue({"agent_team","project_context","teach_workflow","notifications","undo_action"} <= names)
            session._proactive.approve = session._journal.approve = AsyncMock(return_value=True)
            await session._proactive.run("schedule_task",dict(delay_seconds=90,message="Call"))
            await session._journal.run("",dict(operation="undo"))
            self.assertFalse(session._proactive.items)
            fact = session._memory.add("Sample")
            await session._on_remembered(fact)
            await session._journal.run("",dict(operation="undo"))
            self.assertFalse(session._memory.facts())
