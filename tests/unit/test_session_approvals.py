"""Approvals through the session: the setting per access level, the card's "Allow for this session", what a
permission covers, STOP and approval.revoke, and a background control job end to end with its cursor
messages. Real ControlWorker, a fake driver, a scripted model and fake backends."""

import asyncio
from datetime import datetime, timezone
from typing import Any

from jarvis.control.dry_run import DryRunDriver
from jarvis.control.loop import ControlWorker
from jarvis.control.live import loop_gate
from jarvis.decide import LocalDecider
from jarvis.session import CONTROL_BACKGROUND_QUESTION
from jarvis.tools.tasks import ALLOWED_NOTE, RUN_TASK_STARTED_SCHEDULING, TASK_RESULT_SCHEDULING, WAITING_NOTE
from jarvis.worker.agent import WriteScope
from jarvis.worker.approval import ApprovalPolicy, control_scope
from jarvis.worker.audit import AuditLog

from tests.unit.test_control_background_loop import NOTES, FakeBackground
from tests.unit.test_control_loop import FakeClock, FakeDriver, shot
from tests.unit.test_session import MemoryLink, is_type, until
from tests.unit.test_session_integration import GOAL, READY, SUMMARY, LiveCase, temporary_folder
from tests.unit.test_worker_agent import ScriptedModel, text_turn, tool_turn
from tests.unit.test_worker_jobs import Clock, FakeWorker

WAITING = {"job_id": "job-1", "status": "waiting_for_approval", "note": WAITING_NOTE}


class ApprovalCase(LiveCase):
    async def live(self, approvals: ApprovalPolicy, *, turns: int = 3, background: FakeBackground | None = None, script: list[Any] | None = None) -> MemoryLink:
        folder = temporary_folder(self)
        audit = AuditLog(folder / "audit", clock=lambda: datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc))
        self.model = ScriptedModel(script if script is not None else [text_turn(SUMMARY)] * turns)
        clock = FakeClock()
        self.background = background
        driver = background if background is not None else DryRunDriver(FakeDriver())
        control = ControlWorker(self.model, driver, audit, clock=clock, sleep=clock.sleep)
        self.make_session(script=[READY], worker=FakeWorker(), clock=Clock(), options={"control": control, "approvals": approvals})
        link = await self.attach()
        await self.start_live(link)
        return link

    async def ask_job(self, call_id: str, args: dict[str, Any] | None = None) -> tuple[str, str, dict[str, Any], str]:
        self.said()
        self.call(call_id, "run_task", {"goal": GOAL, "access": "control", **(args or {})})
        return await self.result(call_id)

    async def ended(self, link: MemoryLink, job_id: str) -> dict[str, Any]:
        return await link.wait_for(lambda m: is_type("task")(m) and m["job_id"] == job_id and m["phase"] in ("done", "failed", "stopped"))

    def started(self, link: MemoryLink, job_id: str) -> dict[str, Any]:
        return next(m for m in link.messages("task") if m["job_id"] == job_id and m["phase"] == "started")


class FullJobPermissionsTest(ApprovalCase):
    async def deletion(self, *, automatic: bool = False) -> tuple[MemoryLink, FakeDriver]:
        driver = FakeDriver()
        driver.front = "com.apple.iCal"
        policy = ApprovalPolicy(control="session", control_mode="drive", automatic=("control",) if automatic else ())
        if not automatic:
            policy.grant(control_scope("drive", None))
        model = ScriptedModel([tool_turn(shot()), tool_turn(("key", {"text": "backspace"})), text_turn(SUMMARY)])

        async def confirm(note: str, front: str | None) -> bool:
            return await self.session.confirm_control_step(note, front)

        gate = loop_gate(LocalDecider(), automatic=lambda: policy.automatic("control"), confirm=confirm)
        control = ControlWorker(model, driver, AuditLog(temporary_folder(self)), gate=gate)
        self.make_session(script=[READY], worker=FakeWorker(), options={"control": control, "approvals": policy})
        link = await self.attach()
        await self.start_live(link)
        await self.ask_job("delete", {"goal": "Delete the random meeting"})
        return link, driver

    async def test_auto_skips_both_prompts_in_full_jobs(self) -> None:
        link, driver = await self.deletion(automatic=True)
        await self.ended(link, "job-1")
        self.assertEqual(driver.posted.count(("key", "backspace")), 1)
        self.assertEqual(link.messages("confirm.request"), [])

    async def test_session_grant_still_asks_for_one_risky_step(self) -> None:
        link, driver = await self.deletion()
        request = await link.wait_for(is_type("confirm.request"))
        self.assertEqual(request["action"], "worker.control.step")
        self.assertIn("Delete the random meeting", request["question"])
        self.assertNotIn("options", request)
        self.assertNotIn(("key", "backspace"), driver.posted)
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": True, "via": "click"})
        await self.ended(link, "job-1")
        self.assertEqual(driver.posted.count(("key", "backspace")), 1)
        self.assertEqual(len(link.messages("confirm.request")), 1)

    async def test_denial_stops_the_paused_job(self) -> None:
        link, driver = await self.deletion()
        request = await link.wait_for(is_type("confirm.request"))
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": False, "via": "click"})
        self.assertEqual((await self.ended(link, "job-1"))["phase"], "stopped")
        self.assertNotIn(("key", "backspace"), driver.posted)

    async def test_an_allow_cannot_land_in_a_different_app(self) -> None:
        link, driver = await self.deletion()
        request = await link.wait_for(is_type("confirm.request"))
        driver.front = "com.apple.Mail"
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": True, "via": "click"})
        await self.ended(link, "job-1")
        self.assertNotIn(("key", "backspace"), driver.posted)

    async def test_auto_write_uses_only_the_enabled_scope(self) -> None:
        worker = FakeWorker(write_scope=WriteScope((str(temporary_folder(self)),), network=False))
        policy = ApprovalPolicy(automatic=("write",))
        self.make_session(script=[READY], worker=worker, options={"approvals": policy})
        link = await self.attach()
        await self.start_live(link)
        await self.ask_job("write", {"access": "write"})
        await self.ended(link, "job-1")
        self.assertEqual(worker.accesses, ["write"])
        self.assertEqual(link.messages("confirm.request"), [])
        self.assertFalse(policy.automatic("control"))


class SessionPermissionTest(ApprovalCase):
    async def test_fresh_chat_ends_session_grants(self) -> None:
        policy = ApprovalPolicy(control="session")
        link = await self.live(policy)
        policy.grant(control_scope("dry-run", None))
        await self.text(link, {"type": "live.stop"})
        await self.text(link, {"type": "live.start", "fresh": True})
        self.assertEqual(policy.active(), [])
        self.assertEqual((await link.wait_for(is_type("approvals")))["approvals"], [])

    async def test_allow_for_this_session_lets_later_jobs_start_without_a_card(self) -> None:
        link = await self.live(ApprovalPolicy(control="session"))
        self.assertEqual(await self.ask_job("call_1"), ("call_1", "run_task", WAITING, TASK_RESULT_SCHEDULING))
        request = await link.wait_for(is_type("confirm.request"))
        self.assertEqual(request["options"], ["once", "session"])
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": True, "via": "click", "remember": "session"})
        approvals = await link.wait_for(is_type("approvals"))
        self.assertEqual(approvals["approvals"], [{"access": "control", "until": "brain_stop", "text": "see the whole screen and show what it would do (dry run)"}])
        await self.ended(link, "job-1")
        self.assertEqual(self.started(link, "job-1")["approval"], "click")
        # The second job starts at once: no card, and the voice model is told so.
        started = {"job_id": "job-2", "status": "started", "note": ALLOWED_NOTE}
        self.assertEqual(await self.ask_job("call_2"), ("call_2", "run_task", started, RUN_TASK_STARTED_SCHEDULING))
        await self.ended(link, "job-2")
        self.assertEqual(len(link.messages("confirm.request")), 1)
        self.assertEqual(self.started(link, "job-2")["approval"], "session")

    async def test_allow_once_keeps_asking(self) -> None:
        link = await self.live(ApprovalPolicy(control="session"))
        await self.ask_job("call_1")
        request = await link.wait_for(is_type("confirm.request"))
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": True, "via": "click"})
        await self.ended(link, "job-1")
        self.assertEqual(await self.ask_job("call_2"), ("call_2", "run_task", {**WAITING, "job_id": "job-2"}, TASK_RESULT_SCHEDULING))
        self.assertEqual(len(await until(lambda: link.messages("confirm.request")[1:] or None)), 1)
        self.assertEqual(link.messages("approvals"), [])

    async def test_remember_is_refused_where_the_card_does_not_offer_it(self) -> None:
        link = await self.live(ApprovalPolicy())
        await self.ask_job("call_1")
        request = await link.wait_for(is_type("confirm.request"))
        self.assertNotIn("options", request)
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": True, "via": "click", "remember": "session"})
        error = await link.wait_for(is_type("error"))
        self.assertEqual(error["code"], "bad_message")
        self.assertEqual(self.session._jobs.waiting_job_id, "job-1")  # the card stays open
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": False, "via": "click"})

    async def test_stop_and_revoke_end_the_permissions(self) -> None:
        link = await self.live(ApprovalPolicy(control="session"))
        await self.ask_job("call_1")
        request = await link.wait_for(is_type("confirm.request"))
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": True, "via": "click", "remember": "session"})
        await self.ended(link, "job-1")
        await self.text(link, {"type": "halt", "reason": "stop button"})
        cleared = await until(lambda: [m for m in link.messages("approvals") if m["approvals"] == []] or None)
        self.assertEqual(len(cleared), 1)
        await self.text(link, {"type": "resume"})
        self.assertEqual((await self.ask_job("call_2"))[2], {**WAITING, "job_id": "job-2"})

    async def test_never_starts_without_a_card_until_revoked(self) -> None:
        link = await self.live(ApprovalPolicy(control="never"))
        self.assertEqual((await self.ask_job("call_1"))[2], {"job_id": "job-1", "status": "started", "note": ALLOWED_NOTE})
        await self.ended(link, "job-1")
        self.assertEqual(self.started(link, "job-1")["approval"], "setting")
        self.assertEqual(link.messages("confirm.request"), [])
        await self.text(link, {"type": "approval.revoke", "access": "control"})
        self.assertEqual((await link.wait_for(is_type("approvals")))["approvals"], [])
        self.assertEqual((await self.ask_job("call_2"))[2], {**WAITING, "job_id": "job-2"})

    async def test_a_control_job_allowed_without_a_click_still_needs_every_way_to_stop_it(self) -> None:
        link = await self.live(ApprovalPolicy(control="never"))
        await self.text(link, {"type": "media.state", "mic": "muted", "screen": "off", "camera": "off"})
        await self.ask_job("call_1")
        stopped = await self.ended(link, "job-1")
        self.assertEqual(stopped["phase"], "stopped")
        self.assertEqual(self.model.requests, [])

    async def test_the_welcome_lists_the_approvals_in_force(self) -> None:
        link = await self.live(ApprovalPolicy(control="never"))
        welcome = link.messages("welcome")[0]
        self.assertEqual(welcome["sync"]["approvals"], [{"access": "control", "until": "setting", "text": "every control job starts without asking"}])


class BackgroundSessionTest(ApprovalCase):
    async def test_a_background_job_names_its_app_and_sends_its_cursor(self) -> None:
        background = FakeBackground()
        link = await self.live(
            ApprovalPolicy(control="session", control_mode="background"), background=background,
            script=[tool_turn(shot()), tool_turn(("left_click", {"coordinate": [100, 50]})), text_turn(SUMMARY)],
        )
        assert self.backend.config is not None
        run_task = next(t for t in self.backend.config.tools if t["name"] == "run_task")
        self.assertIn("app", run_task["parameters"]["properties"])
        self.assertIn("with Jarvis's own cursor", run_task["description"])
        await self.ask_job("call_1", {"app": "Notes"})
        self.assertEqual(background.resolved, ["Notes"])
        request = await link.wait_for(is_type("confirm.request"))
        self.assertEqual(request["question"], f"{CONTROL_BACKGROUND_QUESTION.format(app='Notes', provider='Anthropic')} Goal: {GOAL}")
        waiting = link.messages("task")[0]
        self.assertEqual((waiting["phase"], waiting["app"]), ("waiting", "Notes"))
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": True, "via": "click", "remember": "session"})
        approvals = await link.wait_for(is_type("approvals"))
        self.assertEqual(approvals["approvals"][0]["app"], "Notes")
        await self.ended(link, "job-1")
        self.assertEqual(background.target, NOTES)
        phases = [(m["phase"], m["x"], m["y"], m["window"]["app"]) for m in link.messages("cursor")]
        self.assertEqual(phases, [("begin", 400.0, 130.0, "Notes"), ("end", 400.0, 130.0, "Notes")])
        await self.session.detach(link)
        again = await self.attach(session_id=self.session.session_id)
        (job,) = again.messages("welcome")[0]["sync"]["jobs"]
        self.assertEqual((job["access"], job["app"]), ("control", "Notes"))

    async def test_a_permission_for_one_app_does_not_cover_another(self) -> None:
        background = FakeBackground()
        link = await self.live(ApprovalPolicy(control="session", control_mode="background"), background=background, turns=2)
        await self.ask_job("call_1")
        request = await link.wait_for(is_type("confirm.request"))
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": True, "via": "click", "remember": "session"})
        await self.ended(link, "job-1")
        background.resolve = lambda name: background_target(name)  # type: ignore[method-assign]
        self.assertEqual((await self.ask_job("call_2", {"app": "Mail"}))[2], {**WAITING, "job_id": "job-2"})
        second = await until(lambda: link.messages("confirm.request")[1:] or None)
        self.assertIn("work in Mail in the background", second[0]["question"])
        await self.text(link, {"type": "confirm.reply", "confirm_id": second[0]["confirm_id"], "yes": False, "via": "click"})

    async def test_a_denied_or_unknown_app_is_refused_before_anything_waits(self) -> None:
        await self.live(ApprovalPolicy(control_mode="background"), background=FakeBackground(), turns=0)
        call_id, name, result, _ = await self.ask_job("call_1", {"app": "Terminal"})
        self.assertIn("Jarvis does not work in Terminal", result["error"])
        await asyncio.sleep(0.02)
        self.assertIsNone(self.session._jobs.snapshot())

    async def test_app_is_refused_outside_background_mode(self) -> None:
        await self.live(ApprovalPolicy(), turns=0)
        _, _, result, _ = await self.ask_job("call_1", {"app": "Notes"})
        self.assertIn('"app" applies only to control jobs', result["error"])


def background_target(name: str | None) -> Any:
    from jarvis.control.target import ControlTarget

    return ControlTarget(f"com.apple.{name}", str(name), 600)
