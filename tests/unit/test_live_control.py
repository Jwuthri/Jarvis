"""Live control: the voice model acts through tool calls, with a Decider; the control loop runs each step."""

from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
import time
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from jarvis import decide
from jarvis.config import voice_instructions
from jarvis.control.calendar_event import EventTarget
from jarvis.control.driver import Screenshot, WindowArea
from jarvis.control.elements import Element, ElementTable, to_pixel
from jarvis.control.geometry import Frame, ImageSize, Point, ScreenSize
from jarvis.control.guards import ControlLimits, deny_list
from jarvis.control.live import ACT_YOURSELF, DENIED_FRONT, FINISHED, NO_PLACE, LOOP_BUSY, NOT_STARTED, NOW_IN_FRONT, LiveControl, LiveModel, TwoPaths, loop_gate, match_score
from jarvis.control.live import _click_changed, _requested_app, _requested_labels
from jarvis.control.pointer import parse_point
from jarvis.control.loop import ControlWorker
from jarvis.control.target import ControlTarget
from jarvis.live.base import SpeechStopped, Transcript
from jarvis.session import now_us
from jarvis.tools.act import act_tools
from jarvis.tools.registry import SessionView
from jarvis.tools.tasks import NO_USER_INPUT_REASON, task_tools
from jarvis.worker.audit import AuditLog
from jarvis.worker.approval import ApprovalPolicy, control_scope
from jarvis.worker.jobs import JobManager

from tests.unit.test_control_geometry import jpeg
from tests.unit.test_control_loop import FakeDriver, shot
from tests.unit.test_session import is_type
from tests.unit.test_session_integration import READY, LiveCase, temporary_folder
from tests.unit.test_tools import until
from tests.unit.test_worker_agent import BLOCK, ScriptedModel, text_turn, tool_turn
from tests.unit.test_worker_jobs import FakeWorker

SEND = Element("AXButton", "Send", 100.0, 100.0, 80.0, 30.0)
TO = Element("AXTextField", "To", 100.0, 200.0, 300.0, 30.0)


class PidDriver(FakeDriver):
    front_pid = 42


class FakeElements:
    def __init__(self, elements: Sequence[Element] = (SEND, TO)) -> None:
        self.elements = list(elements)
        self.focus: str | tuple[object, ...] | None = None
        self.under: list[tuple[str, str]] | None = None  # what the re-check finds; None: the listed elements
        self.behind: list[Element] | None = None  # the app behind Jarvis's own window, while that is in front
        self.state: tuple[int, str] | None = None

    def click_state(self, pid: int, element: Element) -> tuple[int, str] | None:
        return self.state

    def list(self, pid: int) -> list[Element]:
        return list(self.elements)

    def focus_key(self, pid: int) -> tuple[object, ...] | None:
        return self.focus if isinstance(self.focus, tuple) else (self.focus,) if self.focus else None

    def leave_jarvis(self) -> bool:
        if self.behind is None:
            return False
        self.elements, self.behind = self.behind, None
        return True

    def at(self, pid: int, point: Point) -> list[tuple[str, str]]:
        if self.under is not None:
            return self.under
        return [(e.role, e.name) for e in self.elements if e.x <= point.x < e.x + e.w and e.y <= point.y < e.y + e.h]


class FakeDecider:
    """Answers from tables; records every question."""

    name = "fake"

    def __init__(self) -> None:
        self.risk = 0.0
        self.addressed = 0.9
        self.choice: str | None = None
        self.route = "quick"
        self.replan = 0.1
        self.malformed = False
        self.asked: list[tuple[str, str]] = []

    async def decide(self, questions: Sequence[decide.Question], *, text: str = "", images: Sequence[bytes] = (), state: Any = None) -> list[decide.Answer]:
        self.asked += [(q.name, text) for q in questions]
        if self.malformed:
            raise decide.MalformedDecision("no usable answer to risk")
        out = []
        for q in questions:
            answer = decide.Answer(q.name, q.kind, backend=self.name)
            if q.kind == "score":
                answer.score = self.risk
            elif q.name == "approves_action":
                answer.probability = float(decide.simple_yes(text))
            elif q.name == "route":
                answer.choice, answer.probability = self.route, 0.8
            elif q.kind == "choice":
                answer.choice = self.choice or q.options[0]
            else:
                answer.probability = {"addressed_to_agent": self.addressed, "step_done": 0.9, "needs_replan": self.replan}[q.name]
            out.append(answer)
        return out


class FakePointer:
    name = "fake"

    def __init__(self, point: list[int] | None = None) -> None:
        self.at = point
        self.asked: list[str] = []

    async def point(self, jpeg: bytes, width: int, height: int, description: str) -> list[int] | None:
        self.asked.append(description)
        return self.at


class LiveTestCase(unittest.IsolatedAsyncioTestCase):
    LOOP_SCRIPT: list[Any] | None = None  # a full control job's model turns; None: no full control jobs
    OPTIONS: dict[str, Any] = {}

    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.driver = PidDriver()
        self.elements = FakeElements()
        self.decider = FakeDecider()
        self.allow: str | None = "session"
        self.inputs = 1
        self.text = "click send"
        self.shown: list[str] = []
        self.sent: list[dict[str, Any]] = []
        self.ran: list[list[str]] = []
        self.model = LiveModel(idle_s=30.0, stream_s=0.05)
        self.pointer = FakePointer()
        audit = AuditLog(Path(self.tmp.name))
        self.worker = ControlWorker(self.model, self.driver, audit, limits=ControlLimits(min_action_interval_s=0.0))
        control: Any = self.worker
        self.loop_model: ScriptedModel | None = None
        if self.LOOP_SCRIPT is not None:
            self.loop_model = ScriptedModel(list(self.LOOP_SCRIPT))
            loop = ControlWorker(self.loop_model, self.driver, audit, limits=ControlLimits(min_action_interval_s=0.0), gate=loop_gate(self.decider))
            control = TwoPaths(self.worker, loop)
        self.approvals = ApprovalPolicy(control="session", control_mode="drive")
        self.jobs = JobManager(FakeWorker(), on_task=self.ignore, on_finished=self.finished, consent=self.consent, control=control,
                               on_cursor=self.keep, approvals=self.approvals)
        self.live = LiveControl(
            self.jobs, self.model, self.decider, mode="drive", denied=deny_list(), elements=self.elements, show=self.show,
            user_inputs=lambda: self.inputs, last_user_text=lambda: self.text, audit=self.worker.audit_action,
            run=self.run_command, installed=self.installed, allow_wait_s=2.0, pointer=self.pointer,
            mark_live=getattr(control, "mark_live", lambda job_id: None), can_escalate=self.LOOP_SCRIPT is not None,
            **self.OPTIONS,
        )

    async def asyncTearDown(self) -> None:
        await self.jobs.close()

    async def ignore(self, *_: Any) -> None:
        return None

    async def finished(self, snapshot: Any) -> None:
        self.live.job_finished(snapshot)

    async def consent(self, snapshot: Any) -> str | None:
        return self.allow

    async def show(self, shot: Screenshot, label: str) -> bool:
        self.shown.append(label)
        return True

    def run_command(self, command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        self.ran.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    def installed(self, name: str) -> list[ControlTarget]:
        return {"notes": [ControlTarget("com.apple.Notes", "Notes")], "terminal": [ControlTarget("com.apple.Terminal", "Terminal")]}.get(name.lower(), [])

    async def keep(self, message: dict[str, Any]) -> None:
        self.sent.append(message)

    def clicks(self) -> list[tuple[Any, ...]]:
        return [event for event in self.driver.posted if event[0] == "click"]


class ClickVerificationTest(LiveTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.text = "Click Bold once"
        self.driver.front = "com.apple.TextEdit"
        self.elements.elements = [Element("AXCheckBox", "bold", 100, 100, 20, 20)]
        self.elements.state = (12, "off")
        self.driver.during_input = lambda: setattr(self.elements, "state", (12, "on"))

    async def test_one_toggle_across_concurrent_description_and_number_requests(self) -> None:
        first, second = await asyncio.gather(
            self.live.act("click", {"target": "the Bold button in TextEdit", "expect": "Bold is on"}),
            self.live.act("click", {"element": 1}),
        )
        self.assertTrue(first[0]["verified"])
        self.assertIn("on", first[0]["result"])
        self.assertTrue(second[0]["already_done"])
        self.assertEqual(len(self.clicks()), 1)
        self.assertEqual([q for q, _ in self.decider.asked], ["risk"])
        self.assertFalse(self.pointer.asked)
        self.inputs += 1
        self.driver.during_input = lambda: setattr(self.elements, "state", (12, "off"))
        result, _ = await self.live.act("click", {"element": 1})
        self.assertIn("off", result["result"])
        self.assertEqual(len(self.clicks()), 2)

    def test_scoped_clicks_keep_the_application_and_order(self) -> None:
        self.assertEqual(_requested_app("Please click Zoom Out in Preview.", "Zoom"), "Preview")
        self.assertEqual(_requested_app("Please click Zoom In in Preview.", "Zoom"), "Preview")
        self.assertEqual(_requested_app("Click Zoom Out in the toolbar", "Preview"), "Preview")
        self.assertEqual(_requested_app("If ready, click Zoom Out in Preview.", "Other"), "Other")
        self.assertEqual(_requested_labels("In text edit, click bold and then click italic.", "TextEdit"), ["bold", "italic"])
        self.assertEqual(_requested_labels("In Finder, open the group menu.", "Finder"), ["the group menu"])
        for text in ("In Mail, click Bold", "In TextEdit, click Bold twice", "In TextEdit, click Bold if available"):
            self.assertEqual(_requested_labels(text, "TextEdit"), [])

    async def test_mismatched_button_prefix_and_id_never_press_the_other_digit(self) -> None:
        self.driver.front = "com.apple.calculator"
        self.elements.elements = [Element("AXButton", "7", 100, 100, 20, 20), Element("AXButton", "3", 200, 100, 20, 20)]
        self.text = "Click the three button"
        refused, _ = await self.live.act("click", {"element": 1, "target": "button 3"})
        self.assertFalse(refused["ok"])
        self.assertEqual(self.clicks(), [])
        self.assertEqual(self.live._exact("three button", self.live._table), [2])

    async def test_late_change_must_settle_and_window_must_match(self) -> None:
        element = self.elements.elements[0]
        self.live._pid = 42
        off, on = (1, "off"), (1, "on")
        with patch.object(self.live, "_click_state", side_effect=[off, on, on]):
            self.assertEqual(await self.live._settled_state(element, off, 42), on)
        with patch.object(self.live, "_click_state", side_effect=[on, (2, "on")]):
            self.assertIsNone(await self.live._settled_state(element, off, 42))

    async def test_verified_result_keeps_the_proven_position(self) -> None:
        self.text = "In TextEdit, click the bottom Bold button once."
        self.elements.elements.append(Element("AXCheckBox", "bold", 100, 300, 20, 20))
        await self.live._ensure_job(None)
        self.live._target = ControlTarget("com.apple.TextEdit", "TextEdit", 42)
        out, _ = await self.live.act("click", {"target": "Bold"})
        self.assertTrue(out["verified"])
        self.assertIn("at the bottom", out["result"])
        self.assertEqual(round(self.clicks()[0][2]), 310)

    async def test_scoped_exact_transcript_recovers_an_unknown_tool_label(self) -> None:
        self.text = "In TextEdit, click the Bold button once."
        await self.live._ensure_job(None)
        self.live._target = ControlTarget("com.apple.TextEdit", "TextEdit", 42)
        out, _ = await self.live.act("click", {"target": "Bowl button"})
        self.assertTrue(out["verified"])
        self.assertEqual(len(self.clicks()), 1)
        self.assertFalse(self.pointer.asked)
        self.assertIn("risk", [q for q, _ in self.decider.asked])

    async def test_different_exact_tool_label_is_refused(self) -> None:
        self.text = "In TextEdit, click the Bold button once."
        self.elements.elements.append(Element("AXCheckBox", "italic", 140, 100, 20, 20))
        await self.live._ensure_job(None)
        self.live._target = ControlTarget("com.apple.TextEdit", "TextEdit", 42)
        out, _ = await self.live.act("click", {"target": "Italic"})
        self.assertFalse(out["ok"])
        self.assertFalse(self.clicks())

    async def test_failed_named_lookup_cannot_be_replaced_by_an_unrelated_retry(self) -> None:
        self.text = "In TextEdit, click the rose button once."
        await self.live._ensure_job(None)
        self.live._target = ControlTarget("com.apple.TextEdit", "TextEdit", 42)
        self.decider.choice = "none of these"
        self.pointer.at = None
        missing, _ = await self.live.act("click", {"target": "the rose or Close button"})
        self.assertFalse(missing["ok"])
        self.assertIn("exact label", missing["result"])
        other, _ = await self.live.act("click", {"element": 1, "target": "Bold"})
        self.assertFalse(other["ok"])
        self.assertEqual(self.clicks(), [])
        self.inputs += 1
        self.text = "In TextEdit, click Bold."
        corrected, _ = await self.live.act("click", {"target": "Bold"})
        self.assertTrue(corrected["ok"])
        self.assertEqual(len(self.clicks()), 1)

    async def _scoped_toggle(self, name: str, spoken: bool) -> None:
        self.text = "In TextEdit, click the rose button once."
        self.elements.elements = [Element("AXCheckBox", name, 100, 100, 20, 20, checked=False)]
        await self.live._ensure_job(None)
        self.live._target = ControlTarget("com.apple.TextEdit", "TextEdit", 42)
        self.live._spoken_input = lambda: spoken

    async def test_spoken_homophone_refreshes_and_checks_risk_before_press(self) -> None:
        await self._scoped_toggle("Rows", True)
        with patch.object(self.live, "_refresh_controls", wraps=self.live._refresh_controls) as refresh:
            out, _ = await self.live.act("click", {"target": "Rose button"})
        refresh.assert_awaited_once()
        self.assertTrue(out["verified"], out)
        self.assertEqual(len(self.clicks()), 1)
        self.assertIn("Rows", out["result"])
        self.assertEqual(out["acknowledgment"], "Rows is on.")
        self.assertIn("risk", [q for q, _ in self.decider.asked])

    async def test_spoken_inflection_requires_a_model_choice_and_risk_check(self) -> None:
        await self._scoped_toggle("Archived", True)
        self.text = "In TextEdit, click the archive checkbox."
        out, _ = await self.live.act("click", {"target": "Archive checkbox"})
        self.assertEqual(out["acknowledgment"], "Archived is on.")
        self.assertEqual([q for q, _ in self.decider.asked], ["target", "risk"])

    async def test_added_spoken_ending_needs_an_independent_exact_proposal(self) -> None:
        await self._scoped_toggle("Underline", True)
        self.text = "In TextEdit, click the underlined button."
        out, _ = await self.live.act("click", {"target": "Underline"})
        self.assertTrue(out.get("verified"), out)
        self.assertEqual([q for q, _ in self.decider.asked], ["target", "risk"])

    async def test_added_spoken_ending_cannot_redirect_a_different_proposal(self) -> None:
        await self._scoped_toggle("Underline", True)
        self.text = "In TextEdit, click the underlined button."
        out, _ = await self.live.act("click", {"target": "Bold"})
        self.assertTrue(out.get("clarify"), out)
        self.assertFalse(self.clicks())

    async def test_model_can_decline_an_inflected_spoken_label(self) -> None:
        await self._scoped_toggle("Archived", True)
        self.text = "In TextEdit, click the archive checkbox."
        self.decider.choice = "none of these"
        out, _ = await self.live.act("click", {"target": "Archive checkbox"})
        self.assertTrue(out["clarify"])
        self.assertFalse(self.clicks())

    def test_decoration_first_only_for_unordered_textedit_formatting(self) -> None:
        self.assertEqual(_requested_labels("In TextEdit, toggle italic and underline.", "TextEdit"),
                         ["underline", "italic"])
        self.assertEqual(_requested_labels("Toggle bold and strikethrough in TextEdit", "TextEdit"),
                         ["strikethrough", "bold"])
        self.assertEqual(_requested_labels("In TextEdit, click italic then click underline.", "TextEdit"),
                         ["italic", "underline"])
        self.assertNotEqual(_requested_labels("In Other, toggle italic and underline", "Other"),
                            ["underline", "italic"])

    async def test_finder_wait_only_when_busy(self) -> None:
        from jarvis.control.live import _menu_pause

        with patch("jarvis.control.live._finder_idle", side_effect=[1.0, 0.2, 1.0]), patch("asyncio.sleep") as sleep:
            await _menu_pause()
            sleep.assert_not_called()
            await _menu_pause()
            sleep.assert_awaited_once()
            self.assertAlmostEqual(sleep.await_args.args[0], 0.45)

    def test_closed_group_menu_does_not_treat_ax_failure_as_closed(self) -> None:
        from contextlib import nullcontext
        from jarvis.control.elements import MacElements

        reader = Mock()
        reader._name.return_value = nullcontext(1)
        reader._copy.return_value = -25212
        self.assertEqual(MacElements._menu_state(reader, 2, "AXMenuButton"), "closed")
        self.assertIsNone(MacElements._menu_state(reader, 2, "AXPopUpButton"))
        reader._copy.return_value = -25204
        self.assertIsNone(MacElements._menu_state(reader, 2, "AXMenuButton"))

    async def test_format_repair_requires_selection_and_every_verified_effect(self) -> None:
        from jarvis.control.live import _VerifiedClick

        earlier = Element("AXCheckBox", "italic", 100, 100, 20, 20, checked=False)
        latest = Element("AXCheckBox", "underline", 120, 100, 20, 20, checked=True)
        self.elements.elements = [earlier, latest]
        await self.live._ensure_job(None)
        self.live._target = ControlTarget("com.apple.TextEdit", "TextEdit", 42)
        self.live.mode = "background"
        self.live._shot = Mock(window=Mock(window_id=12))
        self.live._toggles = [_VerifiedClick(self.inputs, 42, earlier, (12, "on"))]
        self.live._format_selection = ("AXTextArea", "AXSelectedTextRange", 2, 8)
        params = (latest, (12, "on"), self.inputs, 42, ["italic", "underline"])
        with (patch.object(self.live, "_click_state", new_callable=AsyncMock) as state,
              patch.object(self.live, "_settled_state", return_value=(12, "on")),
              patch.object(self.model, "request", new_callable=AsyncMock, return_value=[{}, {}]) as post):
            state.side_effect = [(12, "off"), (12, "on")]
            self.elements.focus = ("AXTextArea", "AXSelectedTextRange", 10, 0)
            self.assertFalse(await self.live._restore_format(*params))
            post.assert_not_called()
            self.elements.focus = self.live._format_selection
            state.side_effect = [(12, "on")]
            self.assertFalse(await self.live._restore_format(*params))
            post.assert_not_called()
            state.side_effect = [(12, "off"), (12, "on"), (12, "on")]
            self.assertTrue(await self.live._restore_format(*params))
            post.assert_awaited_once()

    async def test_visual_reconciliation_requires_a_fresh_matching_tree_and_stable_state(self) -> None:
        toggle = Element("AXCheckBox", "bold", 100, 100, 20, 20, checked=True)
        self.elements.elements = [toggle]
        await self.live._ensure_job(None)
        self.live.mode = "background"
        area = WindowArea(12, Point(0, 0), ScreenSize(640, 480))
        before = Screenshot(b"before", ImageSize(640, 480), window=area)
        self.live._shot = Screenshot(b"after", before.size, window=area)
        args = (toggle, (12, "off"), self.inputs, 42, area, before)
        with (patch.object(self.live, "_refresh_controls", return_value=True) as refresh,
              patch.object(self.live, "_settled_state", return_value=None) as state):
            self.assertIsNone(await self.live._reconcile_toggle(*args))
            refresh.assert_awaited_once()
            state.return_value = (12, "on")
            self.assertEqual(await self.live._reconcile_toggle(*args), (12, "on"))
            state.return_value = (13, "on")
            self.assertIsNone(await self.live._reconcile_toggle(*args))
            self.assertEqual([q for q, _ in self.decider.asked], ["step_done"] * 3)
            self.inputs += 1
            self.assertIsNone(await self.live._reconcile_toggle(*args))
            self.assertEqual(refresh.await_count, 3)
        self.assertFalse(self.clicks())

    async def test_zoom_reversal_requires_model_agreement_and_never_overrides_a_number(self) -> None:
        self.driver.front = "com.apple.Preview"
        self.elements.elements = [Element("AXButton", name, x, 100, 20, 20)
                                  for name, x in (("zoom out", 100), ("zoom in", 150))]
        await self.live._ensure_job(None)
        self.live.mode = "background"
        self.live._routed_inputs = self.inputs
        self.live._spoken_input = lambda: True
        args = ("zoom out", 1, [2])
        self.assertFalse(await self.live._resolve_click_conflict(*args, 2))
        self.assertTrue(await self.live._resolve_click_conflict(*args, None))
        self.decider.choice = "none of these"
        self.assertFalse(await self.live._resolve_click_conflict(*args, None))
        self.assertEqual([q for q, _ in self.decider.asked], ["target", "target"])
        self.assertFalse(self.clicks())

    async def test_typed_label_is_not_corrected_by_sound(self) -> None:
        await self._scoped_toggle("Rows", False)
        self.decider.choice = "none of these"
        self.pointer.at = None
        with patch("jarvis.control.live.spoken_matches") as correct:
            out, _ = await self.live.act("click", {"target": "Rose"})
        correct.assert_not_called()
        self.assertFalse(out["ok"])
        self.assertFalse(self.clicks())

    async def test_multiple_spoken_candidates_require_clarification(self) -> None:
        await self._scoped_toggle("Rows", True)
        self.elements.elements.append(Element("AXCheckBox", "Rows", 100, 300, 20, 20, checked=False))
        out, _ = await self.live.act("click", {"target": "Rose"})
        self.assertTrue(out["clarify"])
        self.assertFalse(self.clicks())
        self.assertFalse(self.pointer.asked)

    async def test_sound_alone_cannot_authorize_an_unreadable_control(self) -> None:
        await self._scoped_toggle("Rows", True)
        self.elements.elements = [Element("AXButton", "Rows", 100, 100, 20, 20)]
        out, _ = await self.live.act("click", {"target": "Rose"})
        self.assertTrue(out["clarify"])
        self.assertFalse(self.clicks())

    async def test_read_only_recovery_can_confirm_a_delayed_effect(self) -> None:
        await self._scoped_toggle("Rose", True)
        with (patch.object(self.live, "_settled_state", side_effect=[None, (12, "on")]),
              patch.object(self.live, "_refresh_controls", wraps=self.live._refresh_controls) as refresh):
            out, _ = await self.live.act("click", {"target": "Rose"})
        refresh.assert_awaited_once()
        self.assertTrue(out["verified"])
        self.assertEqual(len(self.clicks()), 1)

    async def test_extra_switch_blocks_success_and_repeat_even_after_refresh(self) -> None:
        self.text = "In TextEdit, click Bold once."
        def toggles(checked: bool) -> list[Element]:
            return [Element("AXCheckBox", name, 100, y, 20, 20, checked=checked)
                    for name, y in (("Bold", 100), ("Italic", 200))]

        self.elements.elements = toggles(False)
        await self.live._ensure_job(None)
        self.live._target = ControlTarget("com.apple.TextEdit", "TextEdit", 42)

        def unexpected() -> None:
            self.elements.elements = toggles(True)
            self.elements.state = (12, "on")

        self.driver.during_input = unexpected
        out, _ = await self.live.act("click", {"target": "Bold"})
        self.assertFalse(out["verified"])
        self.assertIn("Italic", out["result"])
        again, _ = await self.live.act("click", {"target": "Bold"})
        self.assertFalse(again["ok"])
        self.assertEqual(len(self.clicks()), 1)

    async def test_unconfirmed_scoped_click_cannot_toggle_again(self) -> None:
        self.text = "In TextEdit, click Bold once."
        self.driver.during_input = None
        await self.live._ensure_job(None)
        self.live._target = ControlTarget("com.apple.TextEdit", "TextEdit", 42)
        first, _ = await self.live.act("click", {"target": "Bold"})
        second, _ = await self.live.act("click", {"target": "Bold"})
        self.assertTrue(first["ok"])
        self.assertIs(first["verified"], False)
        self.assertTrue(second["already_done"])
        self.assertFalse(second["ok"])
        self.assertEqual(len(self.clicks()), 1)

    async def test_empty_hit_test_can_recover_without_a_second_press(self) -> None:
        original = self.elements.at
        misses = [True]

        def hit(pid: int, point: Point) -> list[tuple[str, str]]:
            return [] if misses and misses.pop() else original(pid, point)

        with patch.object(self.elements, "at", side_effect=hit):
            result, _ = await self.live.act("click", {"target": "Bold"})
        self.assertTrue(result["verified"])
        self.assertEqual(len(self.clicks()), 1)

    async def test_control_covered_during_risk_check_is_not_pressed(self) -> None:
        original = self.live._gate

        async def gate(*args: Any) -> str | None:
            verdict = await original(*args)
            self.elements.under = [("AXButton", "Different")]
            return verdict

        with patch.object(self.live, "_gate", side_effect=gate):
            result, _ = await self.live.act("click", {"target": "Bold"})
        self.assertFalse(result["ok"])
        self.assertFalse(self.clicks())

    def test_effect_checks_use_the_direction_and_window(self) -> None:
        for role, label, old, new in (("AXButton", "zoom in", "400", "600"), ("AXButton", "zoom out", "600", "400"),
                                      ("AXButton", "Delete", "93", "9"), ("AXMenuButton", "View", "closed", "open")):
            element = Element(role, label, 100, 100, 20, 20)
            self.assertTrue(_click_changed(element, (2, old), (2, new)))
            self.assertFalse(_click_changed(element, (2, new), (2, old)))
            self.assertFalse(_click_changed(element, (2, old), (3, new)))

    async def test_repeat_requested_by_user_is_not_suppressed(self) -> None:
        self.text = "Click Bold twice"
        await self.live.act("click", {"element": 1})
        await self.live.act("click", {"element": 1})
        self.assertEqual(len(self.clicks()), 2)

    async def test_compound_toggle_matches_only_the_full_label(self) -> None:
        self.elements.elements = [Element("AXCheckBox", "strikethrough", 100, 100, 20, 20)]
        self.text = "Click the strike through button once"
        for name in ("Strike-through button", "the strike through button in TextEdit"):
            result, _ = await self.live.act("click", {"target": name})
            self.assertTrue(result["verified"])
        self.assertEqual(len(self.clicks()), 1)
        self.assertFalse(self.pointer.asked)
        self.assertNotIn("target", [q for q, _ in self.decider.asked])

    async def test_background_app_name_cannot_click_an_unrelated_number_or_icon(self) -> None:
        self.live._target = ControlTarget("com.apple.TextEdit", "TextEdit", 42)
        for label in ("TextEdit", "TextEdit app", "the TextEdit app icon"):
            point, _, refusal = await self.live._where({"target": label, "element": 1})
            self.assertIsNone(point)
            self.assertIn("already selected", refusal)
        self.assertFalse(self.pointer.asked)

    async def test_vision_hit_is_checked_at_the_real_point_and_not_repeated_by_number(self) -> None:
        self.pointer.at = [89, 90]
        self.decider.choice = "none of these"
        result, _ = await self.live.act("click", {"target": "the heavy type icon"})
        self.assertTrue(result["verified"], result)
        self.assertEqual(self.live.via["pointer"], 1)
        duplicate, _ = await self.live.act("click", {"element": 1})
        self.assertTrue(duplicate["already_done"])
        self.assertEqual(len(self.clicks()), 1)
        self.assertNotEqual(self.clicks()[0][1], self.elements.elements[0].centre.x)

    async def test_a_covered_pixel_does_not_verify_an_underlying_toggle(self) -> None:
        self.pointer.at = [89, 90]
        self.decider.choice = "none of these"
        self.elements.under = [("AXButton", "Overlay")]
        result, _ = await self.live.act("click", {"target": "the heavy type icon"})
        self.assertNotIn("verified", result)

    async def test_changed_state_prevents_reusing_success(self) -> None:
        await self.live.act("click", {"element": 1})
        self.elements.state = (12, "off")
        await self.live.act("click", {"element": 1})
        self.assertEqual(len(self.clicks()), 2)

    async def test_unreadable_unchanged_or_another_window_falls_back(self) -> None:
        for state in [None, (12, "off"), (13, "on")]:
            self.elements.state = (12, "off")
            self.driver.during_input = lambda: setattr(self.elements, "state", state)
            result, _ = await self.live.act("click", {"element": 1, "expect": "bold toggles"})
            self.assertNotIn("verified", result)
            self.assertTrue(result["expected_effect_seen"])
        self.assertEqual(len(self.clicks()), 3)

    async def test_numeric_label_must_match_and_display_must_append_exact_digit(self) -> None:
        self.driver.front = "com.apple.calculator"
        self.text = "Click 2"
        self.elements.elements = [Element("AXButton", "2", 100, 100, 30, 30), Element("AXButton", "All Clear", 200, 100, 30, 30)]
        refused, _ = await self.live.act("click", {"target": "2 button", "element": 2})
        self.assertFalse(refused["ok"])
        self.assertFalse(self.clicks())
        self.elements.state = (12, "0")
        self.driver.during_input = lambda: setattr(self.elements, "state", (12, "3"))
        wrong, _ = await self.live.act("click", {"target": "Calculator, 2 button"})
        self.assertNotIn("verified", wrong)
        self.driver.during_input = lambda: setattr(self.elements, "state", (12, "32"))
        result, _ = await self.live.act("click", {"target": "the button labeled 2"})
        self.assertTrue(result["verified"])
        self.assertIn("32", result["result"])
        duplicate, _ = await self.live.act("click", {"element": 1})
        self.assertTrue(duplicate["already_done"])
        self.assertEqual(len(self.clicks()), 2)

    async def test_an_unseen_number_that_is_also_a_label_needs_disambiguation(self) -> None:
        self.driver.front = "com.apple.calculator"
        self.text = "Click 2 once"
        self.elements.elements = [Element("AXButton", "2", 100, 100, 30, 30), Element("AXButton", "All Clear", 200, 100, 30, 30)]
        refusal, _ = await self.live.act("click", {"element": 2})
        self.assertFalse(refusal["ok"])
        self.assertFalse(self.clicks())
        self.assertIn("All Clear", refusal["elements"][1])
        self.assertTrue((await self.live.act("click", {"target": "2"}))[0]["ok"])
        self.assertAlmostEqual(self.clicks()[0][1], 115, delta=2)
        self.inputs += 1
        self.text = "Click All Clear"
        self.assertTrue((await self.live.act("click", {"element": 2}))[0]["ok"])
        self.assertAlmostEqual(self.clicks()[1][1], 215, delta=2)

    async def test_real_button_takes_precedence_over_toggle_and_other_app_qualifier_is_preserved(self) -> None:
        self.elements.elements.append(Element("AXButton", "bold", 300, 100, 20, 20))
        await self.live.act("click", {"target": "the bold button in TextEdit"})
        self.assertAlmostEqual(self.clicks()[0][1], 310, delta=2)
        await self.live.act("click", {"target": "the bold button in Pages"})
        self.assertEqual([t for q, t in self.decider.asked if q == "target"], ["the bold button in Pages"])


class ActionTest(LiveTestCase):
    async def test_a_click_on_an_element_lands_on_its_centre_and_the_result_lists_the_elements(self) -> None:
        result, _ = await self.live.act("click", {"element": 1})
        self.assertTrue(result["ok"], result)
        ((_, x, y, button, count, _),) = self.clicks()
        self.assertAlmostEqual(x, SEND.centre.x, delta=2)
        self.assertAlmostEqual(y, SEND.centre.y, delta=2)
        self.assertEqual((button, count), ("left", 1))
        self.assertEqual(result["elements"][0].split(" @")[0], '#1 button "Send"')
        self.assertEqual(self.shown, ["[screen while Jarvis acts] the screen now"])  # one frame: the screen did not change

    async def test_an_element_under_something_else_is_refused_and_nothing_is_clicked(self) -> None:
        await self.live.act("scroll", {"direction": "down"})
        self.elements.under = [("AXButton", "Delete")]
        result, _ = await self.live.act("click", {"element": 1})
        self.assertFalse(result["ok"])
        self.assertIn('covers button "Send"', result["result"])
        self.assertEqual(self.clicks(), [])

    async def test_an_element_that_moved_is_clicked_where_it_is_now(self) -> None:
        await self.live.act("scroll", {"direction": "down"})  # the voice has the list: #1 is Send
        await self.new_list([TO, Element("AXButton", "Send", 500.0, 400.0, 80.0, 30.0)])  # and not this one, where #1 is To
        result, _ = await self.live.act("click", {"element": 1})
        self.assertTrue(result["ok"], result)
        ((_, x, y, *_),) = self.clicks()
        self.assertEqual((round(x), round(y)), (540, 415))

    async def test_a_refusal_brings_the_newest_list(self) -> None:
        await self.live.act("scroll", {"direction": "down"})
        await self.new_list([TO])
        result, _ = await self.live.act("click", {"element": 1})
        self.assertFalse(result["ok"])
        self.assertEqual([line.split(" @")[0] for line in result["elements"]], ['#2 textfield "To"'])  # its number stays
        self.assertTrue((await self.live.act("click", {"element": 2}))[0]["ok"])

    async def test_a_click_right_after_the_app_changed_looks_again_and_lands(self) -> None:
        await self.live.act("scroll", {"direction": "down"})
        self.model._stream_s = 60.0  # no look in between: the list is old
        await asyncio.sleep(0.1)
        self.elements.elements = [TO, Element("AXButton", "Send", 500.0, 400.0, 80.0, 30.0)]
        result, _ = await self.live.act("click", {"element": 1})
        self.assertTrue(result["ok"], result)
        self.assertEqual([(round(x), round(y)) for _, x, y, *_ in self.clicks()], [(540, 415)])

    async def test_a_click_without_a_place_or_at_the_corner_clicks_nothing(self) -> None:
        for args in ({}, {"x": 0, "y": 0}):
            result, _ = await self.live.act("click", args)
            self.assertEqual((result["ok"], result["result"]), (False, NO_PLACE))
        self.assertEqual(self.clicks(), [])

    async def test_the_client_is_told_what_a_step_acts_on(self) -> None:
        await self.live.act("click", {"element": 1, "expect": "the message goes out"})
        await self.live.act("type_text", {"element": 2, "text": "secret"})
        begins = [message for message in self.sent if message["type"] == "cursor" and message["phase"] == "begin"]
        self.assertEqual([message["about"] for message in begins], [
            "“Send” (button); expected: the message goes out", "in “To” (textfield)", "in “To” (textfield)",
        ])

    async def test_with_jarviss_own_window_in_front_the_app_behind_it_is_used(self) -> None:
        own = [Element("AXButton", "Whole screen", 10.0, 700.0, 80.0, 30.0)]
        self.elements.elements, self.elements.behind = own, [SEND, TO]
        result, _ = await self.live.act("click", {"target": "the Send button"})
        self.assertTrue(result["ok"], result)
        self.elements.elements, self.elements.behind = own, [SEND, TO]
        result, _ = await self.live.act("click", {"element": 1})  # a number of Jarvis's own list
        self.assertEqual((result["ok"], result["result"]), (False, NOW_IN_FRONT))
        self.assertEqual(len(self.clicks()), 1)

    async def new_list(self, elements: list[Element]) -> None:
        before = self.live._table
        self.elements.elements = elements
        self.driver.shot = Screenshot(jpeg(1280, 831) + b"OTHER", ImageSize(1280, 831))
        await until(lambda: self.live._table is not before)

    async def test_an_unknown_element_number_is_refused(self) -> None:
        result, _ = await self.live.act("click", {"element": 9})
        self.assertIn("element #9 is not on the screen", result["result"])
        self.assertEqual(self.clicks(), [])

    async def test_a_description_is_matched_to_an_element_by_the_decider(self) -> None:
        self.decider.choice = '#2 textfield "To"'
        result, _ = await self.live.act("type_text", {"target": "the recipient field", "text": "ana@example.com"})
        self.assertTrue(result["ok"], result)
        ((_, x, y, *_),) = self.clicks()
        self.assertAlmostEqual(y, TO.centre.y, delta=2)
        self.assertIn(("type", "ana@example.com"), self.driver.posted)
        self.assertIn(("target", "the recipient field"), self.decider.asked)

    async def test_a_job_the_user_does_not_allow_does_nothing(self) -> None:
        self.allow = None
        result, _ = await self.live.act("press", {"keys": "cmd+s"})
        self.assertEqual(result["result"], NOT_STARTED)
        self.assertFalse(any(event[0] == "key" for event in self.driver.posted))

    async def test_nothing_is_seen_or_done_while_an_app_of_the_deny_list_is_in_front(self) -> None:
        self.driver.front = "com.apple.Terminal"
        result, _ = await self.live.act("press", {"keys": "return"})
        self.assertEqual(result["result"], DENIED_FRONT.format(app="Terminal"))
        self.assertEqual(self.shown, [])
        self.assertFalse(any(event[0] == "key" for event in self.driver.posted))

    async def test_the_expected_effect_is_checked_by_the_decider(self) -> None:
        result, _ = await self.live.act("click", {"element": 2, "expect": "the field gets the focus"})
        self.assertTrue(result["expected_effect_seen"])
        self.assertFalse(result["screen_changed_unexpectedly"])

    async def test_a_new_frame_reaches_the_voice_only_when_the_screen_changed(self) -> None:
        await self.live.act("click", {"element": 1})
        self.driver.shot = Screenshot(jpeg(1280, 831) + b"OTHER", ImageSize(1280, 831))
        await until(lambda: len(self.shown) == 2)
        await asyncio.sleep(0.2)  # more looks of the same screen
        self.assertEqual(len(self.shown), 2)

    async def test_an_idle_job_ends_quietly(self) -> None:
        self.model._idle_s = 0.1
        await self.live.act("scroll", {"direction": "down"})
        await until(lambda: not self.live.active)
        snapshot = self.jobs.snapshot()
        assert snapshot is not None
        self.assertEqual((snapshot.state, snapshot.summary), ("done", FINISHED.removeprefix("SUMMARY: ")))


class DeliveryTest(LiveTestCase):
    async def test_speech_only_refreshes_the_current_running_job(self) -> None:
        self.model._stream_s = 30
        self.live.speech_started()
        self.assertIsNone(self.live._preload)
        await self.live.act("scroll", {"direction": "down"})
        self.elements.elements = [TO]
        self.live.speech_started()
        first = self.live._preload
        self.assertIsNotNone(first)
        self.live.speech_started()
        self.assertIs(self.live._preload, first)
        await until(lambda: self.live._preload is None)
        self.assertEqual(len(self.live._table.items), 1)
        self.assertIsNone(self.live._table.get(1))
        self.assertEqual(self.live._table.get(2)[0], TO)
        self.assertFalse(self.clicks())

    async def test_reset_discards_inflight_speech_refresh(self) -> None:
        self.model._stream_s = 30
        await self.live.act("scroll", {"direction": "down"})
        old = self.live._table
        self.elements.elements = [TO]
        self.live.speech_started()
        self.live.reset_request()
        await asyncio.sleep(0)
        self.assertIsNone(self.live._preload)
        self.assertIs(self.live._table, old)

    async def test_initial_read_is_discarded_if_the_captured_process_differs(self) -> None:
        self.live._job_id = "test"
        self.live._target = ControlTarget("com.example.app", "Example", 13)
        self.elements.list = lambda pid: [TO] if pid == 42 else [SEND]
        self.live._start_view()
        self.assertIsNotNone(self.live._preload)
        shot = self.driver.shot
        await self.live._seen("test", shot, Frame(shot.size, self.driver.size), True, 42, None)
        self.assertEqual(self.live._table.get(1)[0], TO)
        self.assertIsNone(self.live._preload)

    async def test_a_slow_voice_cannot_block_actions_or_receive_intermediate_images(self) -> None:
        self.model._stream_s = 30
        images = []
        blocked = asyncio.Event()
        release = asyncio.Event()

        async def show(shot: Screenshot, label: str) -> bool:
            images.append(shot.data)
            blocked.set()
            await release.wait()
            return True

        self.live._show = show
        original = self.driver.shot

        def change() -> None:
            self.driver.shot = Screenshot(self.driver.shot.data + b"x", original.size)

        self.driver.during_input = change
        for n in (1, 2):
            result, _ = await asyncio.wait_for(self.live.act("click", {"element": n}), 1)
            self.assertTrue(result["ok"])
            self.assertFalse(result["image_current"])
        self.assertTrue(blocked.is_set())
        self.assertEqual(images, [original.data])
        self.assertFalse((await self.live.act("click", {"x": 23, "y": 42}))[0]["ok"])
        self.assertEqual(len(self.clicks()), 2)
        release.set()
        await until(lambda: images == [original.data, self.driver.shot.data])
        self.assertTrue((await self.live.act("click", {"x": 23, "y": 42}))[0]["ok"])

    async def test_gate_sends_only_latest_and_ax_refreshes_even_before_delivery(self) -> None:
        self.model._stream_s = 30
        self.live._frame_delay = lambda: 0.01
        images = []

        async def show(shot: Screenshot, label: str) -> bool:
            images.append(shot.data)
            return True

        self.live._show = show
        await self.live.act("click", {"element": 1})
        self.elements.elements = [TO]
        self.driver.shot = Screenshot(self.driver.shot.data + b"new", self.driver.shot.size)
        result, _ = await self.live.act("scroll", {"direction": "down"})
        self.assertEqual(len(result["elements"]), 1)
        self.assertIn('"To"', result["elements"][0])
        self.assertFalse(images)
        self.live._frame_delay = lambda: 0
        await until(lambda: bool(images))
        self.assertEqual(images, [self.driver.shot.data])

    async def test_queued_frame_is_discarded_on_denial_and_job_end(self) -> None:
        self.live._frame_delay = lambda: 60
        await self.live.act("click", {"element": 1})
        sender = self.live._sender
        self.driver.front = "com.apple.Terminal"
        await until(lambda: self.live._shot is None)
        await until(sender.done)  # cancel() takes effect on the sender's next event-loop turn
        self.assertTrue(sender.cancelled())
        self.driver.front = "com.google.Chrome"
        await until(lambda: self.live._sender is not None)
        sender = self.live._sender
        await self.jobs.stop(self.live._job_id)
        await until(sender.done)
        self.assertTrue(sender.cancelled())
        self.assertFalse(self.shown)

    async def test_a_late_pointer_answer_cannot_act_on_a_different_frame(self) -> None:
        self.decider.choice = "none of these"

        async def point(*_: Any) -> list[int]:
            self.driver.shot = Screenshot(self.driver.shot.data + b"changed", self.driver.shot.size)
            await self.model.request([self.model.use("screenshot", {})])
            return [130, 100]

        self.pointer.point = point
        result, _ = await self.live.act("click", {"target": "the red dot"})
        self.assertFalse(result["ok"])
        self.assertFalse(self.clicks())

    async def test_failed_delivery_does_not_enable_raw_pixels(self) -> None:
        async def reject(*_: Any) -> bool:
            return False

        self.live._show = reject
        self.assertTrue((await self.live.act("click", {"element": 1}))[0]["ok"])
        self.assertFalse((await self.live.act("click", {"x": 100, "y": 100}))[0]["ok"])
        self.assertEqual(len(self.clicks()), 1)


class FindTest(LiveTestCase):
    async def test_one_element_matching_by_its_words_needs_no_model(self) -> None:
        result, _ = await self.live.act("click", {"target": "the Send button"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.live.via, {"element": 1})
        self.assertNotIn("target", [name for name, _ in self.decider.asked])
        self.assertEqual(self.pointer.asked, [])

    async def test_several_matches_go_to_the_decider(self) -> None:
        self.elements.elements = [SEND, Element("AXButton", "Send later", 300.0, 100.0, 80.0, 30.0), TO]
        self.decider.choice = '#2 button "Send later"'
        await self.live.act("click", {"target": "send later"})  # "later" matches one element only: no question
        await self.live.act("click", {"target": "send"})
        self.assertEqual([300 < x < 380 for _, x, *_ in self.clicks()], [True, True])
        target = [text for name, text in self.decider.asked if name == "target"]
        self.assertEqual(target, ["send"])

    async def test_exact_label_and_role_beat_word_overlap(self) -> None:
        self.elements.elements = [
            Element("AXButton", "Send later", 300, 100, 80, 30),
            Element("AXLink", "Send", 500, 100, 80, 30), SEND,
        ]
        for description in ("the Send button", "the Send link"):
            self.assertTrue((await self.live.act("click", {"target": description}))[0]["ok"])
        for click, expected in zip(self.clicks(), [140, 540], strict=True):
            self.assertAlmostEqual(click[1], expected, delta=1)
        self.assertFalse(any(q == "target" for q, _ in self.decider.asked))

    async def test_duplicate_labels_use_only_clear_position_or_group(self) -> None:
        self.elements.elements = [
            Element("AXButton", "Edit", 100, 100, 80, 30, group="Sidebar"),
            Element("AXButton", "Edit", 900, 100, 80, 30, group="Header"),
            Element("AXButton", "Edit", 900, 700, 80, 30, group="Footer"),
        ]
        for desc in ("top-right Edit button", "Edit button in the sidebar", "Edit at the bottom right"):
            self.assertTrue((await self.live.act("click", {"target": desc}))[0]["ok"])
        self.assertFalse(any(q == "target" for q, _ in self.decider.asked))
        for click, (x, y) in zip(self.clicks(), [(940, 115), (140, 115), (940, 715)], strict=True):
            self.assertAlmostEqual(click[1], x, delta=1)
            self.assertAlmostEqual(click[2], y, delta=1)
        await self.live.act("click", {"target": "the rightmost Edit button"})
        self.assertIn(("target", "the rightmost Edit button"), self.decider.asked)

    async def test_voice_cannot_drop_the_requested_row(self) -> None:
        self.driver.front = "com.example.Browser"
        self.elements.elements = [
            Element("AXCheckBox", "Review", 100, 100, 80, 30),
            Element("AXCheckBox", "Review", 100, 300, 80, 30),
        ]
        for instruction, target, y in [
            ("In Browser, click the bottom Review button once.", "blue Review button", 315),
            ("Click Review at the top.", "Review", 115),
        ]:
            self.inputs += 1
            self.text = instruction
            result, _ = await self.live.act("click", {"target": target})
            self.assertTrue(result["ok"], result)
            self.assertAlmostEqual(self.clicks()[-1][2], y, delta=1)
        self.assertFalse(self.pointer.asked)
        self.assertNotIn("target", [q for q, _ in self.decider.asked])
        self.assertIn("risk", [q for q, _ in self.decider.asked])

    async def test_late_transcript_supplies_position_for_a_duplicate(self) -> None:
        self.text = ""
        self.elements.elements = [
            Element("AXButton", "Details", 100, 100, 80, 30),
            Element("AXButton", "Details", 300, 100, 80, 30),
        ]

        async def transcript() -> None:
            self.text = "Click the rightmost Details button."

        self.live._wait_for_transcript = transcript
        result, _ = await self.live.act("click", {"target": "Details"})
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(self.clicks()[0][1], 340, delta=1)

    async def test_spatial_ties_and_conflicting_numbers_do_not_click(self) -> None:
        self.elements.elements = [
            Element("AXButton", "Edit", 100, 100, 80, 30),
            Element("AXButton", "Edit", 100, 300, 80, 30),
        ]
        self.text = "Click the bottom Edit button."
        result, _ = await self.live.act("click", {"element": 1, "target": "Edit"})
        self.assertFalse(result["ok"])
        self.inputs += 1
        self.text = "Click the leftmost Edit button."
        result, _ = await self.live.act("click", {"target": "Edit"})
        self.assertFalse(result["ok"])
        self.assertFalse(self.clicks())
        self.assertFalse(self.pointer.asked)

    async def test_position_in_a_multi_step_request_does_not_override_next_target(self) -> None:
        self.elements.elements = [
            Element("AXButton", "Details", 100, 100, 80, 30),
            Element("AXButton", "Details", 100, 300, 80, 30),
        ]
        self.text = "Click the top Details button and then the bottom one."
        result, _ = await self.live.act("click", {"target": "bottom Details button"})
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(self.clicks()[0][2], 315, delta=1)

    async def test_a_weak_partial_match_cannot_click_without_resolution(self) -> None:
        self.decider.choice = "none of these"
        for desc in ("Send later", "Send link", "rightmost Send button"):
            result, _ = await self.live.act("click", {"target": desc})
            self.assertFalse(result["ok"])
            self.assertIn(("target", desc), self.decider.asked)
        self.assertFalse(self.clicks())

    async def test_what_the_elements_lack_the_pointer_finds_in_the_image(self) -> None:
        self.decider.choice = "none of these"
        self.pointer.at = [300, 200]
        result, _ = await self.live.act("click", {"target": "the red dot in the drawing"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.pointer.asked, ["the red dot in the drawing"])
        self.assertEqual(self.live.via, {"pointer": 1})

    async def test_raw_pixels_are_the_last_resort_and_logged(self) -> None:
        with self.assertLogs("jarvis.control.live", "WARNING") as logs:
            await self.live.act("click", {"x": 10, "y": 20})
        self.assertIn("raw pixels from the voice model at 10, 20", logs.output[0])
        self.assertEqual(self.live.via, {"pixels": 1})

    def test_the_pointer_answer_and_the_match_score(self) -> None:
        self.assertEqual(parse_point("412, 87", 1280, 831), [412, 87])
        self.assertIsNone(parse_point("none", 1280, 831))
        self.assertIsNone(parse_point("2000,10", 1280, 831))
        self.assertEqual(match_score("the To field", TO), 1.5)
        self.assertEqual(match_score("the To field", SEND), 0.0)


class CalendarTargetTest(LiveTestCase):
    LOOP_SCRIPT = [text_turn("SUMMARY: Done")]
    EVENT = "Planning. Starts on January 8, 2027 at 2:00\u202fPM and ends at 2:15\u202fPM."

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.driver.front = "com.apple.iCal"
        self.text = 'Delete the visible meeting "Planning" on January 8, 2027 from 2:00 PM to 2:15 PM in Calendar.'
        self.elements.elements = [Element("AXButton", self.EVENT, 100, 100, 80, 30), TO]
        self.decider.route = "task"

    def test_spoken_request_needs_a_complete_title_on_the_grid(self) -> None:
        meeting = Element("AXStaticText", self.EVENT.replace("Planning", "Planning meeting"), 100, 100, 80, 30, "Work")
        target = EventTarget.named_in_view("Can you delete the planning meeting?", [meeting])
        self.assertIsNotNone(target)
        self.assertIsNone(EventTarget.named_in_view("Delete the planning", [meeting]))
        self.assertIsNone(EventTarget.named_in_view("Do not delete the planning meeting", [meeting]))
        self.assertIsNone(EventTarget.named_in_view("Delete the planning meeting", []))

    def test_removal_needs_the_same_calendar_and_an_intact_view(self) -> None:
        target = EventTarget.from_request(self.text.replace("in Calendar", "on the Work calendar"))
        assert target is not None
        event = Element("AXStaticText", self.EVENT, 100, 100, 80, 30, "Work")
        other = Element("AXStaticText", "Holiday", 100, 180, 80, 30, "Holidays")
        duplicate = Element("AXStaticText", self.EVENT, 100, 210, 80, 30, "Home")
        self.assertIsNone(target.unique([duplicate]))
        self.assertIsNone(target.unique([event, duplicate]))
        for after in ([], [TO], [event, other], [other, duplicate]):
            self.assertFalse(target.removed([event, other], after))
        self.assertTrue(target.removed([event, other], [other]))

    async def test_only_the_exact_event_can_receive_one_delete(self) -> None:
        for original, wrong in (("Planning", "Planning group"), ("January 8", "January 9"), ("2:00", "3:00"), ("2:15", "2:45")):
            name = self.EVENT.replace(original, wrong)
            self.elements.focus = ("AXButton", None, None, name)
            result, _ = await self.live.act("press", {"keys": "backspace"})
            self.assertFalse(result["ok"])
        self.assertIsNotNone(await self.live.yield_to_task("delete meeting"))
        self.elements.focus = ("AXTextField", None, None, self.EVENT)
        for kind, args in [("type_text", {"text": "Planning"}), ("click", {"element": 2}), ("press", {"keys": "delete"})]:
            self.assertFalse((await self.live.act(kind, args))[0]["ok"])
        self.assertFalse(self.clicks())
        self.assertTrue((await self.live.act("click", {"element": 1}))[0]["ok"])
        event = ("AXButton", None, None, self.EVENT)
        self.elements.focus = ("AXList", None, None, None, "AXSelectedChildren", 2, event, event)
        self.assertFalse((await self.live.act("press", {"keys": "delete"}))[0]["ok"])
        self.elements.focus = event
        for args in ({"keys": "cmd+delete"}, {"keys": "delete", "repeat": 2}):
            self.assertFalse((await self.live.act("press", args))[0]["ok"])
        self.assertFalse(any(e[0] == "key" for e in self.driver.posted))
        self.assertTrue((await self.live.act("press", {"keys": "delete"}))[0]["needs_confirmation"])
        self.inputs, self.text = 2, "Yes."
        done, _ = await self.live.act("press", {"keys": "backspace"})
        self.assertTrue(done["ok"])
        self.assertFalse(done["verified"])
        self.assertFalse((await self.live.act("press", {"keys": "backspace"}))[0]["ok"])
        self.assertEqual(self.driver.posted.count(("key", "backspace")), 1)
        self.assertFalse(self.live.escalations)


class RiskGateTest(LiveTestCase):
    async def test_calendar_delete_never_counts_a_search_edit_as_removing_an_event(self) -> None:
        self.driver.front = "com.apple.iCal"
        self.text = "Delete the weekly meeting in Calendar."
        self.elements.focus = "AXTextField"
        wrong, _ = await self.live.act("press", {"keys": "delete"})
        self.assertFalse(wrong["ok"])
        self.assertIn("No event was deleted", wrong["result"])
        self.assertFalse(any(event[0] == "key" for event in self.driver.posted))
        self.elements.focus = "Weekly meeting"
        question, _ = await self.live.act("press", {"keys": "backspace"})
        self.assertTrue(question["needs_confirmation"])
        self.inputs, self.text = 2, "Yes."
        done, _ = await self.live.act("press", {"keys": "backspace"})
        self.assertTrue(done["ok"])
        self.assertFalse(done["verified"])
        self.assertEqual(self.driver.posted.count(("key", "backspace")), 1)

    async def test_premature_confirmed_still_arms_the_exact_step_for_one_yes(self) -> None:
        self.decider.risk = 4.0
        self.driver.front = "com.apple.iCal"
        self.text = "Can you delete the random meeting?"
        first, _ = await self.live.act("press", {"keys": "BackSpace", "confirmed": True})
        self.assertTrue(first["needs_confirmation"])
        self.assertNotIn(("key", "backspace"), self.driver.posted)
        self.inputs, self.text = 2, "Yes."
        done, _ = await self.live.act("press", {"keys": "backspace", "repeat": 1, "confirmed": True})
        self.assertTrue(done["ok"], done)
        repeated, _ = await self.live.act("press", {"keys": "backspace", "confirmed": True})
        self.assertFalse(repeated["ok"])
        self.assertEqual(self.driver.posted.count(("key", "backspace")), 1)

    async def test_an_addressed_no_or_unrelated_reply_cannot_confirm(self) -> None:
        self.decider.risk = 4.0
        for reply in ("No.", "Yes, but wait", "Why?", "Open my calendar", "", "Yes, don't delete it"):
            with self.subTest(reply=reply):
                await self.live.act("press", {"keys": "delete"})
                self.inputs += 1
                self.text = reply
                result, _ = await self.live.act("press", {"keys": "delete", "confirmed": True})
                self.assertFalse(result["ok"])
        self.assertNotIn(("key", "delete"), self.driver.posted)

    async def test_a_confirmed_press_cannot_add_repeats_or_switch_apps(self) -> None:
        self.decider.risk = 4.0
        await self.live.act("press", {"keys": "delete"})
        self.inputs, self.text = 2, "Yes."
        changed, _ = await self.live.act("press", {"keys": "delete", "repeat": 3, "confirmed": True})
        self.assertFalse(changed["ok"])
        await self.live.act("press", {"keys": "delete"})
        self.inputs += 1
        self.driver.front = "com.apple.Mail"
        changed, _ = await self.live.act("press", {"keys": "delete", "confirmed": True})
        self.assertFalse(changed["ok"])
        self.assertNotIn(("key", "delete"), self.driver.posted)

    async def test_exact_retry_uses_the_verified_answer_even_when_the_model_forgets_the_flag(self) -> None:
        self.driver.front = "com.apple.iCal"
        first, _ = await self.live.act("press", {"keys": "backspace"})
        self.assertTrue(first["needs_confirmation"])
        self.inputs, self.text = 2, "Yes."
        done, _ = await self.live.act("press", {"keys": "backspace"})
        self.assertTrue(done["ok"], done)
        self.assertEqual(self.driver.posted.count(("key", "backspace")), 1)

    async def test_switching_events_in_calendar_invalidates_a_spoken_yes(self) -> None:
        self.driver.front = "com.apple.iCal"
        self.elements.focus = "Random meeting"
        await self.live.act("press", {"keys": "backspace"})
        self.inputs, self.text = 2, "Yes."
        self.elements.focus = "Another meeting"
        result, _ = await self.live.act("press", {"keys": "backspace", "confirmed": True})
        self.assertFalse(result["ok"])
        self.assertIn("selection changed", result["result"])
        self.assertNotIn(("key", "backspace"), self.driver.posted)

    async def test_a_second_lower_risk_score_cannot_bypass_a_pending_question(self) -> None:
        self.decider.risk = 4.0
        await self.live.act("click", {"element": 1})
        self.decider.risk = 0.0
        result, _ = await self.live.act("click", {"element": 1, "confirmed": True})
        self.assertFalse(result["ok"])
        self.assertEqual(self.clicks(), [])

    async def test_a_risky_action_waits_for_the_users_own_yes(self) -> None:
        self.decider.risk = 4.0
        first, _ = await self.live.act("click", {"element": 1})
        self.assertTrue(first["needs_confirmation"])
        again, _ = await self.live.act("click", {"element": 1, "confirmed": True})
        self.assertIn("own yes", again["result"])  # the user has not spoken since
        self.assertEqual(self.clicks(), [])
        self.inputs, self.text = 2, "yes, send it"
        done, _ = await self.live.act("click", {"element": 1, "confirmed": True})
        self.assertTrue(done["ok"], done)
        self.assertEqual(len(self.clicks()), 1)

    async def test_talk_not_meant_for_jarvis_never_confirms(self) -> None:
        self.decider.risk, self.decider.addressed = 4.0, 0.1
        await self.live.act("click", {"element": 1})
        self.inputs, self.text = 2, "yes mom, I'll call you back"
        result, _ = await self.live.act("click", {"element": 1, "confirmed": True})
        self.assertFalse(result["ok"])
        self.assertEqual(self.clicks(), [])

    async def test_a_confirmation_covers_only_the_action_that_was_asked_about(self) -> None:
        self.decider.risk = 4.0
        await self.live.act("click", {"element": 1})
        self.inputs = 2
        result, _ = await self.live.act("click", {"element": 2, "confirmed": True})
        self.assertFalse(result["ok"])
        self.assertEqual(self.clicks(), [])

    async def test_an_unusable_risk_answer_asks_the_user(self) -> None:
        self.decider.malformed = True
        result, _ = await self.live.act("press", {"keys": "return"})
        self.assertTrue(result["needs_confirmation"])
        self.assertIn("could not be judged", result["result"])

    async def test_typed_text_and_the_element_reach_the_risk_question(self) -> None:
        await self.live.act("type_text", {"element": 2, "text": "hello"})
        risk = [text for name, text in self.decider.asked if name == "risk"]
        self.assertEqual(risk, ['App: com.google.Chrome. Action: type 5 characters. On the element: textfield "To". Text typed: hello'])


DONE = "SUMMARY: The whole request is done."


class RouteTest(LiveTestCase):
    LOOP_SCRIPT = [tool_turn(shot()), text_turn(DONE)]

    async def test_an_already_allowed_handoff_and_the_wait_are_silent(self) -> None:
        self.approvals.grant(control_scope("drive", None))
        self.decider.route = "task"
        assert self.loop_model is not None
        self.loop_model.script = [tool_turn(shot()), BLOCK]
        click = act_tools(self.live)[0]
        handed = await click.handler({"element": 1})
        self.assertTrue(handed.result["escalated"])
        self.assertEqual(handed.scheduling, "silent")
        self.assertEqual((await click.handler({"element": 1})).scheduling, "silent")

    async def test_an_allow_click_is_still_announced(self) -> None:
        self.decider.route = "task"
        outcome = await act_tools(self.live)[0].handler({"element": 1})
        self.assertIn("click Allow", outcome.result["result"])
        self.assertNotEqual(outcome.scheduling, "silent")

    async def test_calendar_deletion_stays_live_and_an_answer_never_becomes_the_job(self) -> None:
        self.driver.front = "com.apple.iCal"
        self.text = "Can you delete the random meeting?"
        self.elements.elements = [Element("AXRow", "Random meeting", 100, 100, 120, 30)]
        selected, _ = await self.live.act("click", {"target": "Random meeting"})
        self.assertTrue(selected["ok"])
        self.inputs, self.text = 2, "Yes."
        self.decider.choice = "none of these"
        missing, _ = await self.live.act("click", {"target": "Delete"})
        self.assertFalse(missing.get("escalated"))
        self.assertIn("backspace", missing["result"])
        self.decider.risk = 4.0
        pending, _ = await self.live.act("press", {"keys": "backspace"})
        self.assertTrue(pending["needs_confirmation"])
        self.inputs, self.text = 3, "Yes."
        self.decider.route = "task"
        refused = await self.run_task("Yes.")
        self.assertTrue(refused.result["refused"])
        done, _ = await self.live.act("press", {"keys": "BackSpace", "confirmed": True})
        self.assertTrue(done["ok"], done)
        self.assertEqual(self.driver.posted.count(("key", "backspace")), 1)
        self.assertEqual(self.live.escalations, {})


    async def handed(self, result: dict[str, Any]) -> str:
        self.assertTrue(result.get("escalated"), result)
        await until(lambda: (snap := self.jobs.snapshot()) is not None and snap.state == "done" and snap.job_id == result["job_id"])
        snapshot = self.jobs.snapshot()
        assert snapshot is not None
        return snapshot.goal

    async def test_a_long_request_goes_to_a_full_control_job(self) -> None:
        self.decider.route, self.text = "task", "reply to every email from Ana"
        result, _ = await self.live.act("click", {"element": 1})
        self.assertEqual(await self.handed(result), "reply to every email from Ana")
        self.assertEqual(self.clicks(), [])
        self.assertEqual((self.live.routes, self.live.escalations), ({"task": 1}, {"the decision model judged it a long task": 1}))
        self.assertFalse(self.live.owns(result["job_id"]))

    async def test_direct_click_skips_the_router_but_still_needs_risk_approval(self) -> None:
        self.text, self.decider.risk = "In TextEdit, click the Bold button once.", 4.0
        self.elements.elements = [Element("AXCheckBox", "Bold", 100, 100, 20, 20)]
        result, _ = await self.live.act("click", {"target": "Bold"})
        self.assertTrue(result["needs_confirmation"])
        self.assertFalse(self.clicks())
        self.assertEqual([q for q, _ in self.decider.asked], ["risk"])

    async def test_conditional_compound_and_risky_requests_still_route(self) -> None:
        for text in ("Click Bold and then click Italic", "Click Send", "Click Archive if it is empty",
                     "In Preview, click Zoom In twice", "Click every row", "Click the first link. Read it."):
            self.decider.asked.clear()
            await self.live._choose_route(text)
            self.assertEqual(self.decider.asked, [("route", text)])

    async def test_parallel_state_read_does_not_release_input_before_risk(self) -> None:
        self.text = "Click Bold"
        self.elements.elements = [Element("AXCheckBox", "Bold", 100, 100, 20, 20)]
        started, read, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        original = self.decider.decide

        async def risk(*args: Any, **kwargs: Any) -> Any:
            started.set()
            await release.wait()
            return await original(*args, **kwargs)

        async def state(element: Element) -> None:
            read.set()

        self.decider.decide, self.live._click_state = risk, state
        task = asyncio.create_task(self.live.act("click", {"target": "Bold"}))
        try:
            await asyncio.wait_for(asyncio.gather(started.wait(), read.wait()), 2)
            self.assertFalse(self.clicks())
        finally:
            release.set()
            await task
        self.assertEqual(len(self.clicks()), 1)

    async def test_an_unrelated_front_app_cannot_receive_retries_or_a_handoff(self) -> None:
        result, _ = await self.live.act("open_app", {"app": "Notes"})
        self.assertFalse(result["ok"])
        for _ in range(2):
            result, _ = await self.live.act("click", {"element": 1})
            self.assertFalse(result["ok"])
        self.assertIsNotNone(await self.live.yield_to_task("finish it"))
        self.assertFalse(self.clicks())
        self.assertFalse(self.live.escalations)

    async def test_a_quick_request_is_routed_once_and_the_voice_acts(self) -> None:
        await self.live.act("click", {"element": 1})
        await self.live.act("click", {"element": 2})
        self.assertEqual([name for name, _ in self.decider.asked].count("route"), 1)
        self.assertEqual(len(self.clicks()), 2)
        self.assertEqual(self.live.routes, {"quick": 1})

    async def test_the_users_words_override_the_decider(self) -> None:
        self.decider.route, self.text = "task", "just click send"
        result, _ = await self.live.act("click", {"element": 1})
        self.assertTrue(result["ok"])
        self.inputs, self.text = 2, "now do it step by step please"
        self.decider.route = "quick"
        result, _ = await self.live.act("click", {"element": 1})
        await self.handed(result)
        self.assertNotIn("route", [name for name, _ in self.decider.asked])

    async def test_the_same_step_failing_twice_hands_over_with_what_was_done(self) -> None:
        self.text = "rename the file"
        await self.live.act("click", {"element": 1})
        first, _ = await self.live.act("press", {"keys": "notakey"})
        self.assertFalse(first.get("escalated"))
        second, _ = await self.live.act("press", {"keys": "notakey"})
        goal = await self.handed(second)
        self.assertEqual(goal, "rename the file\n\nAlready done by Jarvis's voice, in order: click at 118, 97.")
        self.assertEqual(self.live.escalations, {"the same step failed twice": 1})

    async def test_an_unexpected_screen_hands_over(self) -> None:
        self.decider.replan = 0.9
        result, _ = await self.live.act("click", {"element": 1, "expect": "the message is sent"})
        await self.handed(result)
        self.assertEqual(len(self.clicks()), 1)  # the step was done, then the request was handed over

    async def test_a_target_found_nowhere_hands_over(self) -> None:
        self.decider.choice = "none of these"
        result, _ = await self.live.act("click", {"target": "the frobnicator"})
        await self.handed(result)
        self.assertEqual(self.pointer.asked, ["the frobnicator"])

    async def test_while_a_full_control_job_runs_the_voice_waits(self) -> None:
        assert self.loop_model is not None
        self.loop_model.script = [tool_turn(shot()), BLOCK]
        self.decider.route = "task"
        result, _ = await self.live.act("click", {"element": 1})
        self.assertTrue(result["escalated"])
        busy, _ = await self.live.act("click", {"element": 1})
        self.assertEqual(busy["result"], LOOP_BUSY)

    async def test_the_full_control_job_passes_the_risk_gate_too(self) -> None:
        assert self.loop_model is not None
        self.loop_model.script = [tool_turn(shot()), tool_turn(("left_click", {"coordinate": [118, 97]})), text_turn(DONE)]
        self.decider.route, self.decider.risk = "task", 4.0
        result, _ = await self.live.act("click", {"element": 1})
        await self.handed(result)
        self.assertEqual(self.clicks(), [])
        refused = self.loop_model.requests[2][1][-1]["content"][0]
        self.assertTrue(refused["is_error"])
        self.assertIn("Jarvis does not send, delete, pay or enter credentials in a control job", refused["content"])


    async def test_the_full_worker_checks_the_actual_button_and_rechecks_after_the_click(self) -> None:
        questions = []

        async def confirm(note: str, front: str | None) -> bool:
            questions.append(note)
            self.elements.under = [("AXButton", "Buy")]
            return True

        gate = loop_gate(decide.LocalDecider(), confirm=confirm, elements=self.elements)
        refusal = await gate("left_click", {}, "click at 118, 97", "com.apple.Mail", 42, SEND.centre)
        self.assertIn("Send", questions[0])
        self.assertIn("target changed", refusal or "")

    async def test_missing_transcript_never_hands_over_a_placeholder_goal(self) -> None:
        self.decider.route, self.text = "task", ""
        result, _ = await self.live.act("click", {"element": 1})
        self.assertFalse(result.get("escalated"))
        self.assertTrue(result["ok"])

    async def test_a_failed_risk_check_is_told_as_jarviss_own_fault(self) -> None:
        self.decider.malformed = True
        with self.assertLogs("jarvis.control.live", "WARNING"):
            refusal = await loop_gate(self.decider)("key", {"text": "cmd+space"}, "press cmd+space", "com.apple.finder")
        assert refusal is not None
        self.assertIn("Jarvis's own safety check failed (no usable answer to risk)", refusal)
        self.assertIn("not a permission", refusal)
        self.assertNotIn("irreversible", refusal)

    async def run_task(self, goal: str) -> Any:
        tools = task_tools(self.jobs, lambda: self.inputs, lambda: False, before_control=self.live.yield_to_task)
        return await tools[0].handler({"goal": goal, "access": "control"})

    async def test_run_task_leaves_a_quick_request_to_the_voice(self) -> None:
        self.text = "open my calendar"
        for _ in range(2):  # calling it again does not get around the route
            outcome = await self.run_task("Open Calendar and read tomorrow's meetings")
            self.assertEqual((outcome.phase, outcome.result["reason"]), ("denied", ACT_YOURSELF))
        self.assertIsNone(self.jobs.snapshot())
        self.assertEqual(self.decider.asked, [("route", "Open Calendar and read tomorrow's meetings")])
        await self.live.act("click", {"element": 1})
        outcome = await self.run_task("Finish it")  # the voice tried first: now the full job may run
        self.assertIn("job_id", outcome.result)

    async def test_run_task_starts_a_long_request(self) -> None:
        self.decider.route = "task"
        outcome = await self.run_task("Go through every email from Ana")
        self.assertIn("job_id", outcome.result)
        self.assertEqual(self.live.routes, {"task": 1})


class StepLimitTest(LiveTestCase):
    LOOP_SCRIPT = [tool_turn(shot()), text_turn(DONE)]
    OPTIONS = {"max_fast_steps": 2}

    async def test_a_request_past_its_quick_steps_hands_over(self) -> None:
        for _ in range(2):
            result, _ = await self.live.act("click", {"element": 1})
            self.assertTrue(result["ok"])
        result, _ = await self.live.act("click", {"element": 1})
        self.assertTrue(result["escalated"])
        self.assertEqual(self.live.escalations, {"the request needed more than 2 quick steps": 1})
        self.assertEqual(len(self.clicks()), 2)


class SettingRouteTest(LiveTestCase):
    LOOP_SCRIPT = [tool_turn(shot()), text_turn(DONE)]
    OPTIONS = {"route": "agent"}

    async def test_always_full_agent(self) -> None:
        result, _ = await self.live.act("click", {"element": 1})
        self.assertTrue(result["escalated"])
        self.assertNotIn("route", [name for name, _ in self.decider.asked])


class FastSettingTest(LiveTestCase):
    LOOP_SCRIPT = [tool_turn(shot()), text_turn(DONE)]
    OPTIONS = {"route": "fast"}

    async def test_always_fast(self) -> None:
        self.decider.route = "task"
        result, _ = await self.live.act("click", {"element": 1})
        self.assertTrue(result["ok"])


class OpenAppTest(LiveTestCase):
    async def test_an_app_is_opened_by_its_bundle_id_and_audited(self) -> None:
        self.driver.front = "com.apple.Notes"
        result, _ = await self.live.act("open_app", {"app": "Notes"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.ran, [["/usr/bin/open", "-b", "com.apple.Notes"]])

    async def test_an_app_of_the_deny_list_is_never_opened(self) -> None:
        result, _ = await self.live.act("open_app", {"app": "Terminal"})
        self.assertFalse(result["ok"])
        self.assertEqual(self.ran, [])

    async def test_only_web_addresses_open(self) -> None:
        result, _ = await self.live.act("open_app", {"url": "file:///etc/passwd"})
        self.assertFalse(result["ok"])
        await self.live.act("open_app", {"url": "https://example.com"})
        self.assertEqual(self.ran, [["/usr/bin/open", "https://example.com"]])


class VoiceToolTest(LiveTestCase):
    def view(self, age: float | None) -> SessionView:
        return SessionView(live=True, halted=False, screen_on=False, user_input_age_s=age)

    async def test_the_voice_has_the_action_tools_and_only_a_user_who_just_spoke_starts_acting(self) -> None:
        tools = {tool.name: tool for tool in act_tools(self.live)}
        self.assertEqual(list(tools), ["click", "type_text", "press", "scroll", "open_app"])
        click = tools["click"]
        assert click.precondition is not None
        self.assertEqual(click.precondition(self.view(None)), NO_USER_INPUT_REASON)
        self.assertEqual(click.precondition(self.view(120.0)), NO_USER_INPUT_REASON)
        self.assertIsNone(click.precondition(self.view(2.0)))
        outcome = await click.handler({"element": 1})
        self.assertEqual(outcome.phase, "ok")
        self.assertIsNone(click.precondition(self.view(120.0)))  # the live job runs: the voice goes on step by step
        refused = await tools["press"].handler({"keys": "cmd+q"})
        self.assertTrue(refused.result["ok"] or refused.phase == "denied")


class LatencyTest(LiveTestCase):
    async def test_the_first_action_lands_fast_with_fakes(self) -> None:
        """From the voice's tool call to the click posted (cf. Freefall's bench): a new job, then the next step."""
        started = time.perf_counter()
        await self.live.act("click", {"element": 1})
        first_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        await self.live.act("click", {"element": 2})
        next_ms = (time.perf_counter() - started) * 1000
        print(f"\nlive control with fakes: first action {first_ms:.1f} ms (job start, first look), next {next_ms:.1f} ms")
        self.assertLess(first_ms, 500)
        self.assertLess(next_ms, 250)


class ElementTableTest(unittest.TestCase):
    def test_elements_outside_the_frame_are_left_out_and_lines_are_numbered(self) -> None:
        frame = Frame(ImageSize(756, 491), ScreenSize(1512.0, 982.0))
        table = ElementTable([SEND, Element("AXButton", "Hidden", 2000.0, 10.0, 10.0, 10.0), TO], frame)
        self.assertEqual(table.lines(), ['#1 button "Send" @70,57', '#2 textfield "To" @125,107'])
        self.assertEqual(table.options(), ['#1 button "Send"', '#2 textfield "To"'])
        self.assertIsNone(to_pixel(Point(-1.0, 5.0), frame))


class DeciderTest(unittest.IsolatedAsyncioTestCase):
    async def test_local_unrelated_control_needs_an_independent_match(self) -> None:
        model = Mock()
        live = LiveControl(Mock(), LiveModel(), model, mode="background", denied=frozenset(),
                           elements=None, show=AsyncMock(), user_inputs=lambda: 1, last_user_text=lambda: "",
                           audit=Mock())
        table = ElementTable([Element("AXButton", "Inbox", 0, 0, 30, 25)],
                             Frame(ImageSize(100, 100), ScreenSize(100, 100)))
        live._table = table
        backend = "local:selfjev-4b-vision"
        picked = decide.Answer("target", "choice", choice=table.options()[0], backend=backend)
        for text, confidence, expected in [("Show incoming mail", .9, 1), ("Translate the email", .2, None)]:
            check = decide.Answer("matches_action", "predicate", probability=confidence, backend=backend)
            model.decide = AsyncMock(side_effect=[[picked], [check]])
            self.assertEqual(await live._choose(text, [1], allow_none=True), expected)
            self.assertEqual(model.decide.await_args.kwargs["state"], {"control": "Inbox"})
        model.decide = AsyncMock(return_value=[picked])
        self.assertEqual(await live._choose("Open Inbox", [1], allow_none=True), 1)
        model.decide.assert_awaited_once()

    async def test_abstention_instruction_only_when_offered(self) -> None:
        labels = ['#1 button "Save"', '#2 button "Save as"']
        self.assertNotIn("none of these", decide.target(labels).instructions)
        optional = decide.target([*labels, "none of these"])
        self.assertIn("none of these", decide._wire_question(optional)["instructions"])
        self.assertEqual(optional.options, (*labels, "none of these"))
        post = AsyncMock(return_value={"answers": [{"type": "choice", "name": "target", "choice": labels[0]}]})
        await decide.OpenAIDecider("sk-test", post=post).decide([optional], text="Save")
        content = post.await_args.args[1]["input"][0]["content"]
        self.assertIn(json.dumps(labels), content[0]["text"])
        self.assertIn('Spoken request: "Save"', content[0]["text"])

    async def test_the_offline_heuristic(self) -> None:
        local = decide.LocalDecider()
        (send,) = await local.decide([decide.risk()], text='Action: click. On the element: button "Ｓｅ\u200bnd".')
        (scroll,) = await local.decide([decide.risk()], text="Action: scroll down.")
        self.assertTrue(decide.risky_score(send))
        self.assertFalse(decide.risky_score(scroll))
        (chosen,) = await local.decide([decide.target(['#1 button "Send"', '#2 textfield "To"'])], text="the To field")
        self.assertEqual(chosen.choice, '#2 textfield "To"')
        (yes,) = await local.decide([decide.addressed_to_agent()], text="yes, go ahead")
        self.assertGreaterEqual(yes.probability or 0, 0.5)

    async def test_the_openai_decisions_request_and_its_answers(self) -> None:
        sent: list[tuple[str, dict[str, Any]]] = []

        async def post(url: str, body: dict[str, Any], headers: dict[str, str], timeout_s: float) -> dict[str, Any]:
            sent.append((url, body))
            return {"answers": [{"type": "score", "name": "risk", "score": 3.6}, {"type": "choice", "name": "target", "choice": "#2 b"}]}

        decider = decide.OpenAIDecider("sk-test", post=post)
        risk, target = await decider.decide([decide.risk(), decide.target(["#1 a", "#2 b"])], text="press Send", images=[b"JPEG"])
        self.assertEqual((risk.score, target.choice, risk.backend), (3.6, "#2 b", "openai:gpt-6-luna"))
        url, body = sent[0]
        self.assertEqual(url, "https://api.openai.com/v1/decisions")
        self.assertEqual(body["model"], "gpt-6-luna")
        self.assertEqual([q["type"] for q in body["questions"]], ["score", "choice"])
        self.assertEqual(len(body["questions"][0]["levels"]), 5)
        self.assertEqual(body["questions"][1]["choices"], [{"value": "#1 a"}, {"value": "#2 b"}])
        # The API takes messages only: bare content parts got HTTP 400, and every action was refused (2026-12-21).
        (message,) = body["input"]
        self.assertEqual((message["type"], message["role"]), ("message", "user"))
        self.assertEqual(message["content"][0], {"type": "input_text", "text": "press Send"})
        self.assertEqual(message["content"][1]["image_url"], "data:image/jpeg;base64,SlBFRw==")
        self.assertNotIn("sk-test", json.dumps(body))

    async def test_a_refusal_or_bad_value_is_malformed_and_a_dead_service_falls_back(self) -> None:
        start = time.perf_counter()
        for rows in ([{"type": "refusal", "name": "risk"}], [{"type": "score", "name": "risk", "score": 9}], []):
            with self.subTest(rows=rows), self.assertRaises(decide.MalformedDecision):
                decide.parse_answers([decide.risk()], rows, "x", start)

        async def down(*_: Any) -> dict[str, Any]:
            raise OSError("the decision service could not be reached")

        guarded = decide.Guarded(decide.OpenAIDecider("k", post=down))
        (answer,) = await guarded.decide([decide.risk()], text="delete the file")
        self.assertEqual((answer.backend, answer.score), ("heuristic", 4.0))

    def test_specs(self) -> None:
        with self.assertLogs("jarvis.decide", "WARNING") as logs:
            fallback = decide.make_decider("openai:gpt-6-luna", env={})
        self.assertEqual((fallback.name, fallback.fallback), ("heuristic", "no OPENAI_API_KEY"))  # type: ignore[attr-defined]
        self.assertIn("cannot run (no OPENAI_API_KEY): the offline heuristic answers instead", logs.output[0])
        self.assertEqual(decide.make_decider("openai:gpt-6-luna", env={"OPENAI_API_KEY": "k"}).name, "openai:gpt-6-luna")
        self.assertEqual(decide.make_decider("openrouter:typesafe/jev-1.14", env={"OPENROUTER_API_KEY": "k"}).name, "openrouter:typesafe/jev-1.14")
        with self.assertRaises(ValueError):
            decide.make_decider("openai:gpt-6.2-sol", env={"OPENAI_API_KEY": "k"})

    async def test_openrouter_and_google_take_questions_and_answer_by_name(self) -> None:
        sent: list[tuple[str, dict[str, Any], dict[str, str]]] = []

        async def post(url: str, body: dict[str, Any], headers: dict[str, str], timeout_s: float) -> dict[str, Any]:
            sent.append((url, body, headers))
            return {"answers": {
                "risk": {"type": "score", "score": 3.2, "confidence": 0.8},
                "target": {"type": "choice", "choice": "1", "confidence": 0.9},
                "addressed_to_agent": {"type": "noul", "noul": 0.97, "confidence": 0.97},
            }}

        questions = [decide.risk(), decide.target(["#1 a", "#2 b"]), decide.addressed_to_agent()]
        for decider in (decide.OpenRouterDecider("k", post=post), decide.GeminiDecider("k", post=post)):
            with self.subTest(decider.name):
                risk, target, addressed = await decider.decide(questions, text="press Send", images=[b"JPEG"])
                self.assertEqual((risk.score, target.choice, target.probability, addressed.probability), (3.2, "#2 b", 0.9, 0.97))
        (_, router, router_headers), (_, google, google_headers) = sent
        self.assertEqual(router["questions"], google["questions"])
        self.assertEqual(router["questions"]["target"]["criteria"], {"0": "#1 a", "1": "#2 b"})
        self.assertEqual(router["questions"]["risk"]["criteria"], list(decide.RISK_LEGEND))
        self.assertIn("screenshot_1", router["state"])  # OpenRouter refuses an asset the state does not name
        self.assertEqual(router["assets"]["screenshot_1"]["format"], "jpeg")
        self.assertEqual([block["type"] for block in google["input"]], ["text", "image"])
        self.assertEqual((router_headers, google_headers), ({"Authorization": "Bearer k"}, {"x-goog-api-key": "k"}))

    async def test_a_keyed_answer_that_does_not_fit_is_malformed(self) -> None:
        for answers in (None, [], {}, {"target": {"type": "refusal"}}, {"target": {"type": "choice", "choice": "7"}}):
            async def post(*_: Any, answers: Any = answers) -> dict[str, Any]:
                return {"answers": answers}

            with self.subTest(answers=answers), self.assertRaises(decide.MalformedDecision):
                await decide.OpenRouterDecider("k", post=post).decide([decide.target(["#1 a", "#2 b"])], text="x")


class SelfJevTest(unittest.IsolatedAsyncioTestCase):
    """The local decision model calls providers/selfjev_mlx.decide with its own types, and never falls back silently."""

    async def asyncSetUp(self) -> None:
        from jarvis.providers import selfjev_mlx

        self.sj = selfjev_mlx
        self.asked: list[tuple[Any, dict[str, Any]]] = []

    async def selfjev(self, state: Any, questions: dict[str, Any]) -> dict[str, Any]:
        self.asked.append((state, questions))
        sj = self.sj
        replies = {
            "risk": sj.ScoreAnswer(3.25, {str(i): 0.2 for i in range(5)}, {}, 0.4),
            "target": sj.ChoiceAnswer("#2 b", {"#1 a": 0.2, "#2 b": 0.8}, 0.6),
            "addressed_to_agent": sj.NoulAnswer(0.9),
        }
        return {name: replies[name] for name in questions}

    async def test_an_installed_selfjev_answers_and_the_heuristic_never_does(self) -> None:
        decider = decide.make_decider("local:selfjev-4b-vision", env={}, local_problem=lambda: None, local_run=self.selfjev)
        risk, target, addressed = await decider.decide(
            [decide.risk(), decide.target(["#1 a", "#2 b"]), decide.addressed_to_agent()], text="press Send", images=[b"JPEG"],
        )
        # Every answer is SelfJev's: a silent fall back to the heuristic fails here.
        self.assertEqual({a.backend for a in (risk, target, addressed)}, {"local:selfjev-4b-vision"})
        self.assertEqual((risk.score, target.choice, target.probability, addressed.probability), (3.25, "#2 b", 0.8, 0.9))
        self.assertIsNone(decider.fallback)  # type: ignore[attr-defined]
        state, questions = self.asked[0]
        self.assertEqual(state, ["press Send", b"JPEG"])
        self.assertIsInstance(questions["risk"], self.sj.Score)
        self.assertEqual(list(questions["risk"].criteria), list(decide.RISK_LEGEND))
        self.assertIsInstance(questions["target"], self.sj.Choice)
        self.assertEqual(dict(questions["target"].criteria), {"#1 a": None, "#2 b": None})
        self.assertIsInstance(questions["addressed_to_agent"], self.sj.Noul)

    async def test_selfjev_not_installed_is_a_loud_fallback(self) -> None:
        with self.assertLogs("jarvis.decide", "WARNING") as logs:
            decider = decide.make_decider("local:selfjev-4b-vision", env={}, local_problem=lambda: "the mlx-vlm package is not installed")
        self.assertEqual(decider.name, "heuristic")
        self.assertEqual(decider.fallback, "SelfJev not installed: the mlx-vlm package is not installed")  # type: ignore[attr-defined]
        self.assertIn("local:selfjev-4b-vision cannot run", logs.output[0])

    async def test_an_engine_that_fails_at_run_time_is_told_once(self) -> None:
        async def broken(state: Any, questions: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("the Qwen3.5-4B weights are not downloaded")

        decider = decide.make_decider("local:selfjev-4b-vision", env={}, local_problem=lambda: None, local_run=broken)
        with self.assertLogs("jarvis.decide", "WARNING") as logs:
            (first,) = await decider.decide([decide.risk()], text="delete the file")
            await decider.decide([decide.risk()], text="delete the file")
        self.assertEqual((first.backend, first.score), ("heuristic", 4.0))
        self.assertEqual(len(logs.output), 1)
        self.assertIn("the Qwen3.5-4B weights are not downloaded", decider.fallback)  # type: ignore[attr-defined]

    async def test_an_answer_of_the_wrong_type_is_malformed(self) -> None:
        async def wrong(state: Any, questions: dict[str, Any]) -> dict[str, Any]:
            return {"risk": self.sj.NoulAnswer(0.9)}

        decider = decide.make_decider("local:selfjev-4b-vision", env={}, local_problem=lambda: None, local_run=wrong)
        with self.assertRaises(decide.MalformedDecision):
            await decider.decide([decide.risk()], text="send")

    def test_the_status_line_says_when_the_heuristic_stands_in(self) -> None:
        from types import SimpleNamespace

        from jarvis.supervisor import decision_entry

        config: Any = SimpleNamespace(decision_provider="local", decision_model="selfjev-4b-vision")
        with self.assertLogs("jarvis.decide", "WARNING"):
            fallback = decide.make_decider("local:selfjev-4b-vision", env={}, local_problem=lambda: "no weights")
        self.assertEqual(decision_entry(config, fallback), {
            "role": "decision", "state": "unavailable", "provider": "local", "model": "selfjev-4b-vision",
            "reason": "heuristic fallback: SelfJev not installed: no weights",
        })
        ready = decide.make_decider("local:selfjev-4b-vision", env={}, local_problem=lambda: None, local_run=self.selfjev)
        self.assertEqual(decision_entry(config, ready)["state"], "ready")


class InstructionsTest(unittest.TestCase):
    def test_the_voice_says_plainly_that_it_acts_in_apps_itself(self) -> None:
        text = voice_instructions(look_closely=True, tasks=True, control=True, control_live=True, screenshot=True)
        for sentence in (
            "You act in the user's apps yourself, right away, with click, type_text, press, scroll and open_app.",
            "Ask for confirmation only when the tool requests it.",
            "A plain yes suffices.",
            "Never claim an action worked unless its result says ok.",
        ):
            self.assertIn(sentence, text)
        self.assertNotIn('access "control"', text)
        escalates = voice_instructions(look_closely=True, tasks=True, control=True, control_live=True, control_escalates=True)
        self.assertIn('wait silently for the "[task" result', escalates)
        for filler in ("One moment.", "On it", "full control job"):
            self.assertNotIn(filler, escalates)
        background = voice_instructions(look_closely=True, tasks=True, control=True, control_background=True, control_live=True)
        self.assertIn("choose it with open_app, by its name.", background)
        self.assertIn("requested control label in target", background)
        with self.assertRaises(ValueError):
            voice_instructions(look_closely=True, tasks=True, control=True, control_dry_run=True, control_live=True)


if __name__ == "__main__":
    unittest.main()


class SessionFlowTest(LiveCase):
    """The voice tool-call flow through the session: the voice calls click, the user allows the live job once,
    the step runs, the frame reaches the voice before the result, and the idle end is not announced."""

    async def test_auto_verifies_the_event_change_without_an_approval_or_second_delete(self) -> None:
        driver = PidDriver()
        driver.front = "com.apple.iCal"
        meeting = Element("AXStaticText", CalendarTargetTest.EVENT, 100, 100, 80, 30, "Work")
        holiday = Element("AXStaticText", "Holiday", 100, 200, 80, 30, "Holidays")
        reader = FakeElements([meeting, holiday])
        control = ControlWorker(LiveModel(), driver, AuditLog(temporary_folder(self)), limits=ControlLimits(min_action_interval_s=0.0))
        policy = ApprovalPolicy(control_mode="drive", automatic=("control",))
        self.make_session(script=[READY], worker=FakeWorker(), options={"control": control, "approvals": policy, "elements": reader})
        link = await self.attach()
        backend = await self.start_live(link)
        self.said()
        request = 'In Calendar, delete only the visible meeting "Planning" on January 8, 2027 from 2:00 PM to 2:15 PM on the Work calendar.'
        backend._emit(Transcript("user", request, True, recv_t_us=now_us()))
        await link.wait_for(lambda m: m.get("type") == "transcript" and m["text"] == request)
        driver.during_input = lambda: setattr(reader, "focus", ("AXStaticText", None, None, meeting.name))
        self.call("select", "click", {"element": 1})
        self.assertTrue((await self.result("select"))[2]["ok"])
        driver.during_input = lambda: reader.elements.remove(meeting)
        self.call("delete", "press", {"keys": "backspace"})
        result = (await self.result("delete"))[2]
        self.assertTrue(result["verified"], result)
        self.call("again", "press", {"keys": "backspace"})
        self.assertFalse((await self.result("again"))[2]["ok"])
        self.assertEqual(driver.posted.count(("key", "backspace")), 1)
        self.assertEqual(link.messages("confirm.request"), [])

    async def test_auto_runs_a_requested_delete_once_without_a_card_or_spoken_approval(self) -> None:
        driver = PidDriver()
        driver.front = "com.apple.iCal"
        control = ControlWorker(LiveModel(), driver, AuditLog(temporary_folder(self)), limits=ControlLimits(min_action_interval_s=0.0))
        policy = ApprovalPolicy(control_mode="drive", automatic=("control",))
        self.make_session(script=[READY], worker=FakeWorker(), options={"control": control, "approvals": policy})
        link = await self.attach()
        backend = await self.start_live(link)
        self.said()
        press = next(tool for tool in backend.config.tools if tool["name"] == "press")
        self.assertNotIn("confirmed", press["parameters"]["properties"])
        backend._emit(Transcript("user", "Delete the random meeting", True, recv_t_us=now_us()))
        self.call("delete", "press", {"keys": "backspace"})
        self.assertTrue((await self.result("delete"))[2]["ok"])
        self.assertEqual(link.messages("confirm.request"), [])
        self.assertEqual(driver.posted.count(("key", "backspace")), 1)
        await self.text(link, {"type": "approval.revoke", "access": "control"})
        await until(lambda: not self.session._jobs.control_running)
        self.said()
        self.call("again", "press", {"keys": "backspace"})
        request = await link.wait_for(is_type("confirm.request"))
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": False, "via": "click"})
        self.assertFalse((await self.result("again"))[2]["ok"])
        self.assertEqual(driver.posted.count(("key", "backspace")), 1)

    async def test_auto_cannot_post_to_a_denied_app(self) -> None:
        driver = PidDriver()
        driver.front = "com.apple.Terminal"
        control = ControlWorker(LiveModel(), driver, AuditLog(temporary_folder(self)))
        policy = ApprovalPolicy(control_mode="drive", automatic=("control",))
        self.make_session(script=[READY], worker=FakeWorker(), options={"control": control, "approvals": policy})
        link = await self.attach()
        await self.start_live(link)
        self.said()
        self.call("key", "press", {"keys": "return"})
        self.assertFalse((await self.result("key"))[2]["ok"])
        self.assertEqual(link.messages("confirm.request"), [])
        self.assertNotIn(("key", "return"), driver.posted)

    async def test_confirmation_waits_for_the_matching_final_even_if_the_tool_call_arrives_first(self) -> None:
        driver = PidDriver()
        driver.front = "com.apple.iCal"
        control = ControlWorker(LiveModel(), driver, AuditLog(temporary_folder(self)), limits=ControlLimits(min_action_interval_s=0.0))
        self.make_session(script=[READY], worker=FakeWorker(), options={"control": control, "decider": decide.LocalDecider()})
        link = await self.attach()
        backend = await self.start_live(link)
        backend._emit(SpeechStopped(item_id="request", recv_t_us=now_us()))
        backend._emit(Transcript("user", "Delete the random meeting", True, item_id="request", recv_t_us=now_us()))
        self.call("proposal", "press", {"keys": "backspace"})
        request = await link.wait_for(is_type("confirm.request"))
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": True, "via": "click"})
        self.assertTrue((await self.result("proposal"))[2]["needs_confirmation"])
        backend._emit(SpeechStopped(item_id="answer", recv_t_us=now_us()))
        self.call("repeat", "press", {"keys": "backspace", "confirmed": True})
        backend._emit(Transcript("user", "Yes.", True, item_id="old", recv_t_us=now_us()))
        await link.wait_for(lambda m: m.get("type") == "transcript" and m["text"] == "Yes.")
        self.assertFalse(any(r[0] == "repeat" for r in backend.tool_results))
        self.assertNotIn(("key", "backspace"), driver.posted)
        backend._emit(Transcript("user", "Yes.", True, item_id="answer", recv_t_us=now_us()))
        self.assertTrue((await self.result("repeat"))[2]["ok"])
        self.assertEqual(driver.posted.count(("key", "backspace")), 1)

    async def test_the_voice_clicks_itself_and_run_task_offers_no_control(self) -> None:
        driver = PidDriver()
        model = LiveModel(idle_s=0.3, stream_s=0.05)
        control = ControlWorker(model, driver, AuditLog(temporary_folder(self)), limits=ControlLimits(min_action_interval_s=0.0))
        self.make_session(script=[READY], worker=FakeWorker(), options={"control": control, "elements": FakeElements(), "decider": FakeDecider()})
        link = await self.attach()
        await self.start_live(link)
        assert self.backend.config is not None
        tools = {tool["name"]: tool for tool in self.backend.config.tools}
        self.assertTrue({"click", "type_text", "press", "scroll", "open_app"} <= set(tools))
        self.assertNotIn("access", tools["run_task"]["parameters"]["properties"])  # control is not a job any more
        self.said()
        self.call("call_click", "click", {"target": "the Send button"})
        request = await link.wait_for(is_type("confirm.request"))
        await self.text(link, {"type": "confirm.reply", "confirm_id": request["confirm_id"], "yes": True, "via": "click"})
        _, _, result, scheduling = await self.result("call_click")
        self.assertTrue(result["ok"], result)
        self.assertEqual(scheduling, "when_idle")
        self.assertEqual(len([e for e in driver.posted if e[0] == "click"]), 1)
        self.assertIn(("[screen while Jarvis acts] the screen now", "context"), self.backend.texts)
        self.assertEqual(self.backend.image_sizes[:1], [len(driver.shot.data)])
        done = await link.wait_for(lambda m: is_type("task")(m) and m["phase"] == "done")
        self.assertEqual(done["job_id"], "job-1")
        await asyncio.sleep(0.05)
        self.assertEqual(self.notices(), [])  # the idle end of a live job is not announced
