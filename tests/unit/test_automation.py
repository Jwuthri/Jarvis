import asyncio
import importlib.util
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

from jarvis.config import config_from, parse_start, resolve_start
from jarvis.tools.browser import Browser, check_url, explicit_fill_tab, public_route
from jarvis.tools.proactive import Proactive, first_due, matches
from jarvis.tools.registry import ToolFailure
from .test_session import SessionTestCase


class BrowserArgumentTest(unittest.TestCase):
    def test_fill_tab_requires_the_explicit_matching_field_and_value(self):
        args = {"label": "Town", "text": "Rome"}
        command = "In browser tab three, enter Rome in the town field."
        self.assertEqual(explicit_fill_tab(command, args), 3)
        self.assertEqual(explicit_fill_tab(command.replace("three", "42"), args), 42)
        for other in ("Do not " + command, command + " Then submit.", "Enter Rome in the town field.",
                      command.replace("Rome", "Lyon"), command.replace("town", "country")):
            self.assertIsNone(explicit_fill_tab(other, args))
        self.assertIsNone(explicit_fill_tab(command, {**args, "tab": 1}))


class AutomationSessionTest(SessionTestCase):
    async def test_approval_halt_and_standby(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self.make_session(options={"schedule_dir": Path(directory), "browser_downloads": Path(directory)})
            link = await self.attach()
            await self.start_live(link)
            names = {t["name"] for t in session._tools.declarations()}
            self.assertTrue({"browser_open", "watch_for_event", "schedule_task", "notify_user"} <= names)
            session._last_user_input = session._clock()
            session._tools.call("one", "schedule_task", {"message": "Tea", "delay_seconds": 1})
            card = await link.wait_for(lambda m: isinstance(m, dict) and m["type"] == "confirm.request")
            await self.text(link, {"type": "confirm.reply", "confirm_id": card["confirm_id"], "yes": True, "via": "click"})
            await link.wait_for(lambda m: isinstance(m, dict) and m.get("phase") == "ok")
            await session._enter_standby()
            self.assertEqual(session.live, "standby")
            await self.text(link, {"type": "halt"})
            await asyncio.sleep(1.1)
            self.assertTrue(session._proactive.items)
            await self.text(link, {"type": "resume"})
            await link.wait_for(lambda m: isinstance(m, dict) and m.get("text") == "Reminder — Tea")
            self.assertFalse(session._proactive.items)

    async def test_stopping_while_approval_pending(self):
        session = self.make_session(options={"browser_downloads": Path(".")})
        link = await self.attach()
        await self.start_live(link)
        session._last_user_input = session._clock()
        session._tools.call("open", "browser_open", {"url": "https://example.com"})
        await link.wait_for(lambda m: isinstance(m, dict) and m["type"] == "confirm.request")
        await asyncio.wait_for(self.text(link, {"type": "live.stop"}), timeout=2)
        self.assertIsNone(session._confirm)
        self.assertIsNone(session._browser.driver)

    async def test_browser_denied_without_launch(self):
        session = self.make_session(options={"browser_downloads": Path(".")})
        link = await self.attach()
        await self.start_live(link)
        session._last_user_input = session._clock()
        session._tools.call("open", "browser_open", {"url": "https://example.com"})
        card = await link.wait_for(lambda m: isinstance(m, dict) and m["type"] == "confirm.request")
        await self.text(link, {"type": "confirm.reply", "confirm_id": card["confirm_id"], "yes": False, "via": "click"})
        await link.wait_for(lambda m: isinstance(m, dict) and m.get("phase") == "error")
        self.assertIsNone(session._browser.driver)


class ScheduleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.notify = AsyncMock(return_value=True)
        self.browser = AsyncMock()
        self.jobs = []

    def service(self):
        return Proactive(self.path, AsyncMock(return_value=True), self.notify, lambda: True,
                         lambda goal: self.jobs.append(goal) is None, self.browser)

    def test_options_and_times(self):
        parser, args, start = parse_start(["serve", "--backend", "fake", "--proactive", "--allow-browser"])
        config = config_from(start, resolve_start(parser, args, start, None, 0))
        self.assertTrue(config.allow_browser and config.proactive)
        now = datetime(2026, 12, 25, 11)
        self.assertEqual(datetime.fromtimestamp(first_due({"daily": "08:30"}, now.timestamp())),
                         datetime(2026, 12, 26, 8, 30))
        with self.assertRaises(ToolFailure):
            first_due({"daily": "20:30", "delay_seconds": 1}, 100)
        self.assertTrue(matches({"below": 1300}, "€1,299.99"))
        with self.assertRaises(ValueError):
            matches({"below": 500}, "flight 32 €700")

    async def test_restart_coalesces_and_cancel(self):
        service = self.service()
        result = await service.run("schedule_task", {"delay_seconds": 1, "message": "Read report",
                                                     "every_seconds": 60, "kind": "read"})
        restored = self.service()
        now = time.time() + 10000
        await restored.tick(now)
        await restored.tick(now)
        self.assertEqual(self.jobs, ["Read report"])
        await restored.run("cancel_scheduled_task", {"id": result.result["id"]})
        self.assertFalse(self.service().items)

    async def test_watch_and_cancel_during_poll(self):
        service = self.service()
        args = {"url": "https://example.com", "message": "Changed"}
        await service.run("watch_for_event", args)
        self.browser.read_public.side_effect = ["original", "updated"]
        await service.tick(time.time())
        self.notify.assert_not_called()
        await service.tick(time.time() + 600)
        self.notify.assert_awaited_once_with("Changed")
        self.assertFalse(service.items)
        result = await service.run("watch_for_event", {**args, "contains": "found"})

        async def cancel(*_):
            await service.run("cancel_scheduled_task", {"id": result.result["id"]})
            return "found"

        self.browser.read_public.side_effect = cancel
        await service.tick(time.time())
        self.assertFalse(service.items)
        self.assertEqual(self.notify.await_count, 1)

    async def test_list_immediate_and_cancel(self):
        service = self.service()
        tools = {tool.name: tool.handler for tool in service.tools()}
        await tools["notify_user"]({"message": "Now"})
        self.notify.assert_awaited_once_with("Now")
        item = await tools["schedule_task"]({"message": "Later", "delay_seconds": 60})
        listed = await tools["list_scheduled_tasks"]({})
        self.assertTrue(item.result["verified"])
        self.assertEqual(listed.result["tasks"], [{k: v for k, v in item.result.items() if k not in {"verified", "verification"}}])
        await tools["cancel_scheduled_task"]({"id": item.result["id"]})
        self.assertFalse(self.service().items)

    async def test_invalid_arguments_and_local_routes(self):
        for bad in ["file:///tmp/test", "https://user@host", "javascript:alert(1)", "http://host:22"]:
            with self.assertRaises(ToolFailure):
                check_url(bad)
        route = AsyncMock()
        route.request.url = "http://127.0.0.1/"
        await public_route(route)
        route.abort.assert_awaited_once()
        tool = self.service().tools()[0]
        with self.assertRaises(ToolFailure):
            await tool.handler({"message": "test", "delay_seconds": True})


@unittest.skipUnless(importlib.util.find_spec("playwright"), "Install the browser extra")
class BrowserTest(unittest.IsolatedAsyncioTestCase):
    async def test_named_controls_pin_unique_targets_and_skip_completed_changes(self):
        approve = AsyncMock(return_value=True)
        browser = Browser(approve, Path("."), headless=True)
        self.addAsyncCleanup(browser.close)
        browser.context = await browser.new_context()
        browser.context.on("page", browser.register)
        html = """<label>Subscribe<input type=checkbox></label><label>City<input></label>
                  <label>Last<input></label><label>Last<input></label>"""
        await browser.context.route("https://example.com/**", lambda r: r.fulfill(body=html, content_type="text/html"))
        page = await browser.context.new_page()
        await page.goto("https://example.com/")
        tools = {t.name: t.handler for t in browser.tools()}
        toggle = {"tab": 1, "checkbox": "subscribe", "state": "on"}
        check = await tools["browser_click"](toggle)
        self.assertTrue(check.result["verified"])
        again = await tools["browser_click"](toggle)
        self.assertTrue(again.result["already_done"])
        self.assertTrue(await page.get_by_label("Subscribe").is_checked())
        approve.assert_awaited_once()
        fill = {"tab": 1, "label": "City", "text": "Paris"}
        for bad in ({**fill, "label": "Last"}, {**fill, "label": "Cit"}, {**fill, "element": 1}):
            with self.assertRaises(ToolFailure):
                await tools["browser_fill"](bad)
        approve.assert_awaited_once()
        snapshot = await browser.run("browser_snapshot", {"tab": 1})
        box, field, *_ = snapshot.result["untrusted_elements"]
        with self.assertRaises(ToolFailure):
            await tools["browser_click"]({**toggle, "element": field["element"]})
        self.assertTrue((await tools["browser_click"]({**toggle, "element": box["element"]})).result["already_done"])
        approve.assert_awaited_once()
        self.assertTrue((await tools["browser_fill"](fill)).result["verified"])

        async def replace_on_approval(*_):
            await page.get_by_label("City").evaluate("e => e.replaceWith(e.cloneNode())")
            return True

        approve.side_effect = replace_on_approval
        with self.assertRaises(ToolFailure):
            await tools["browser_fill"]({**fill, "text": "Madrid"})
        self.assertNotEqual(await page.get_by_label("City").input_value(), "Madrid")

    async def test_local_fixture_in_chromium(self):
        with tempfile.TemporaryDirectory() as directory:
            browser = Browser(AsyncMock(return_value=True), Path(directory), headless=True)
            self.addAsyncCleanup(browser.close)
            await browser.start()
            browser.context = await browser.new_context()
            browser.context.on("page", browser.register)
            html = """<input placeholder="Name"><button onclick="setTimeout(()=>document.querySelector('p').textContent='Done',150)">Go</button>
                      <a download="report.txt" href="data:text/plain,hello">Report</a><p>Ready</p><input type="checkbox">"""
            await browser.context.route("https://example.com/**", lambda route: route.fulfill(body=html, content_type="text/html"))
            opened = await browser.run("browser_open", {"url": "https://example.com/"})
            tab = {"tab": opened.result["tab"]}
            self.assertEqual(len((await browser.run("browser_tabs", {})).result["tabs"]), 1)
            snapshot = await browser.run("browser_snapshot", tab)
            self.assertTrue(opened.result["verified"])
            field, button, link, box = snapshot.result["untrusted_elements"]
            filled = await browser.run("browser_fill", {**tab, "element": field["element"], "text": "Ada"})
            self.assertTrue(filled.result["verified"])
            clicked = await browser.run("browser_click", {**tab, "element": button["element"], "expect_text": "Done"})
            self.assertTrue(clicked.result["verified"])
            click = next(t.handler for t in browser.tools() if t.name == "browser_click")
            checked = await click({**tab, "element": box["element"], "expect_text": "", "expect_url": ""})
            self.assertTrue(checked.result["verified"])
            self.assertIs(checked.result["observed"]["checked"], True)
            await browser.tabs[tab["tab"]].locator("input[type=checkbox]").uncheck()
            again = await browser.verifier.run("verify_action", checked.result)
            self.assertEqual(again.result["verification"]["status"], "mismatch")
            # A label can stay visible even when a page rejects the checkbox change.
            await browser.tabs[tab["tab"]].locator("input[type=checkbox]").evaluate(
                "e => e.addEventListener('input', () => {e.checked = false})")
            rejected = await browser.run("browser_click", {**tab, "element": box["element"], "expect_text": "Done"})
            self.assertEqual(rejected.result["verification"]["status"], "mismatch")
            self.assertIn("Checkbox", rejected.result["verification"]["check"])
            self.assertEqual(rejected.result["observed"], {"checked": False, "expected_text_visible": True})
            repeated = await browser.verifier.run("verify_action", rejected.result)
            self.assertEqual(repeated.result["observed"], rejected.result["observed"])
            await browser.run("browser_wait", {**tab, "text": "Done"})
            self.assertEqual((await browser.run("browser_extract", {**tab, "selector": "p"})).result["untrusted_text"], "Done")
            result = await browser.run("browser_download", {**tab, "element": link["element"]})
            self.assertTrue(result.result["verified"])
            self.assertEqual(Path(result.result["saved"]).read_text(), "hello")
            await browser.run("browser_snapshot", tab)
            with self.assertRaises(ToolFailure):
                await browser.run("browser_click", {**tab, "element": button["element"]})
