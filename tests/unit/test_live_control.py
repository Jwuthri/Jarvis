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

from jarvis import decide
from jarvis.config import voice_instructions
from jarvis.control.driver import Screenshot
from jarvis.control.elements import Element, ElementTable, to_pixel
from jarvis.control.geometry import Frame, ImageSize, Point, ScreenSize
from jarvis.control.guards import ControlLimits, deny_list
from jarvis.control.live import DENIED_FRONT, FINISHED, NOT_STARTED, LiveControl, LiveModel
from jarvis.control.loop import ControlWorker
from jarvis.control.target import ControlTarget
from jarvis.tools.act import act_tools
from jarvis.tools.registry import SessionView
from jarvis.tools.tasks import NO_USER_INPUT_REASON
from jarvis.worker.audit import AuditLog
from jarvis.worker.jobs import JobManager

from tests.unit.test_control_geometry import jpeg
from tests.unit.test_control_loop import FakeDriver
from tests.unit.test_session import is_type
from tests.unit.test_session_integration import READY, LiveCase, temporary_folder
from tests.unit.test_tools import until
from tests.unit.test_worker_jobs import FakeWorker

SEND = Element("AXButton", "Send", 100.0, 100.0, 80.0, 30.0)
TO = Element("AXTextField", "To", 100.0, 200.0, 300.0, 30.0)


class PidDriver(FakeDriver):
    front_pid = 42


class FakeElements:
    def __init__(self, elements: Sequence[Element] = (SEND, TO)) -> None:
        self.elements = list(elements)
        self.under: list[tuple[str, str]] | None = None  # what the re-check finds; None: the listed elements

    def list(self, pid: int) -> list[Element]:
        return list(self.elements)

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
            elif q.kind == "choice":
                answer.choice = self.choice or q.options[0]
            else:
                answer.probability = self.addressed if q.name == "addressed_to_agent" else 0.9 if q.name == "step_done" else 0.1
            out.append(answer)
        return out


class LiveTestCase(unittest.IsolatedAsyncioTestCase):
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
        self.ran: list[list[str]] = []
        self.model = LiveModel(idle_s=30.0, stream_s=0.05)
        self.worker = ControlWorker(self.model, self.driver, AuditLog(Path(self.tmp.name)), limits=ControlLimits(min_action_interval_s=0.0))
        self.jobs = JobManager(FakeWorker(), on_task=self.ignore, on_finished=self.finished, consent=self.consent, control=self.worker)
        self.live = LiveControl(
            self.jobs, self.model, self.decider, mode="drive", denied=deny_list(), elements=self.elements, show=self.show,
            user_inputs=lambda: self.inputs, last_user_text=lambda: self.text, audit=self.worker.audit_action,
            run=self.run_command, installed=self.installed, allow_wait_s=2.0,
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

    def clicks(self) -> list[tuple[Any, ...]]:
        return [event for event in self.driver.posted if event[0] == "click"]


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

    async def test_an_element_that_changed_since_the_look_is_refused_and_nothing_is_clicked(self) -> None:
        await self.live.act("scroll", {"direction": "down"})
        self.elements.under = [("AXButton", "Delete")]
        result, _ = await self.live.act("click", {"element": 1})
        self.assertFalse(result["ok"])
        self.assertIn('no longer button "Send"', result["result"])
        self.assertEqual(self.clicks(), [])

    async def test_an_unknown_element_number_is_refused(self) -> None:
        result, _ = await self.live.act("click", {"element": 9})
        self.assertIn("no element #9", result["result"])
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
        self.assertEqual(result["result"], DENIED_FRONT)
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


class RiskGateTest(LiveTestCase):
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


class OpenAppTest(LiveTestCase):
    async def test_an_app_is_opened_by_its_bundle_id_and_audited(self) -> None:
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
        self.assertEqual(body["input"][1]["image_url"], "data:image/jpeg;base64,SlBFRw==")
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
        self.assertIsInstance(decide.make_decider("openai:gpt-6-luna", env={}), decide.LocalDecider)
        self.assertEqual(decide.make_decider("openai:gpt-6-luna", env={"OPENAI_API_KEY": "k"}).name, "openai:gpt-6-luna")
        self.assertEqual(decide.make_decider("openrouter:typesafe/jev-1.14", env={"OPENROUTER_API_KEY": "k"}).name, "openrouter:typesafe/jev-1.14")
        with self.assertRaises(ValueError):
            decide.make_decider("openai:gpt-6.2-sol", env={"OPENAI_API_KEY": "k"})

    async def test_selfjev_answers_through_its_decide_and_falls_back_when_it_cannot_run(self) -> None:
        from jarvis.providers import selfjev_mlx

        asked: list[tuple[Any, dict[str, Any]]] = []

        async def run(state: Any, questions: dict[str, Any]) -> dict[str, Any]:
            asked.append((state, questions))
            return {"risk": selfjev_mlx.NoulAnswer(0.75), "target": selfjev_mlx.ChoiceAnswer("#2 b", {"#1 a": 0.2, "#2 b": 0.8}, 0.6)}

        local = decide.SelfJevDecider(load=lambda model: run)
        risk, target = await local.decide([decide.risk(), decide.target(["#1 a", "#2 b"])], text="press Send", images=[b"JPEG"])
        self.assertEqual((risk.score, target.choice), (3.0, "#2 b"))
        state, questions = asked[0]
        self.assertEqual(state, ["press Send", b"JPEG"])
        self.assertIsInstance(questions["risk"], selfjev_mlx.Noul)
        self.assertEqual(dict(questions["target"].criteria), {"#1 a": None, "#2 b": None})

        def missing(model: str) -> Any:
            raise RuntimeError("decisions run only on this Mac with selfjev-4b-vision")

        guarded = decide.Guarded(decide.SelfJevDecider(load=missing))
        (answer,) = await guarded.decide([decide.risk()], text="scroll down")
        self.assertEqual((answer.backend, answer.score), ("heuristic", 0.0))
        self.assertEqual(decide.make_decider("local:selfjev-4b-vision", env={}).name, "local:selfjev-4b-vision")


class InstructionsTest(unittest.TestCase):
    def test_the_voice_says_plainly_that_it_acts_in_apps_itself(self) -> None:
        text = voice_instructions(look_closely=True, tasks=True, control=True, control_live=True, screenshot=True)
        for sentence in (
            "You act in the user's apps yourself, right away, with click, type_text, press, scroll and open_app: never start a job for that.",
            "Before an action that sends, deletes, pays or enters a password, Jarvis stops it and you must ask the user;",
            "Never claim an action worked unless its result says ok.",
        ):
            self.assertIn(sentence, text)
        self.assertNotIn('access "control"', text)
        background = voice_instructions(look_closely=True, tasks=True, control=True, control_background=True, control_live=True)
        self.assertIn("choose it with open_app, by its name.", background)
        with self.assertRaises(ValueError):
            voice_instructions(look_closely=True, tasks=True, control=True, control_dry_run=True, control_live=True)


if __name__ == "__main__":
    unittest.main()


class SessionFlowTest(LiveCase):
    """The voice tool-call flow through the session: the voice calls click, the user allows the live job once,
    the step runs, the frame reaches the voice before the result, and the idle end is not announced."""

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
