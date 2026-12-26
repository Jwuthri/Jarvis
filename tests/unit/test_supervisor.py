"""The supervisor: the settings message, the checks of an Apply, and the restart in the same process (the
next session, the parts kept for the process, failures, the deadline, a stop during a restart)."""

import asyncio
import contextlib
import copy
import dataclasses
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from jarvis import __main__ as cli
from jarvis import settings
from jarvis.claude_prices import Usage
from jarvis import supervisor as sup
from jarvis.control import macos_background
from jarvis.control.preflight import ControlStatus
from jarvis.control.target import ControlTarget
from jarvis.lifecycle.cost import LIVE_PRICES, CostMeter
from jarvis.settings import Resolved, StartOptions
from jarvis.supervisor import Supervisor
from jarvis.worker import approval
from jarvis.worker.approval import control_scope
from jarvis.worker.agent import WriteScope
from jarvis.worker.audit import AuditLog

from tests.unit.test_control_background_loop import FakeBackground
from tests.unit.test_session import HELLO, MemoryLink, until
from tests.unit.test_worker_jobs import FakeWorker

SENTINEL = "sentinel-credential-value-0001"

try:
    from websockets.asyncio.client import connect

    HAVE_WEBSOCKETS = True
except ImportError:
    HAVE_WEBSOCKETS = False


class FakeServer:
    """The server's side of a restart: hold, swap and the session it serves."""

    def __init__(self) -> None:
        self.session: Any = None
        self.held = False
        self.swaps: list[Any] = []

    def hold(self) -> None:
        self.held = True

    def swap_session(self, session: Any) -> None:
        self.session = session
        self.held = False
        self.swaps.append(session)


class SupervisorCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(os.path.realpath(tmp.name))
        self.home, self.docs, self.site, self.state = (self.top / name for name in ("home", "docs", "site", "state"))
        for folder in (self.home, self.docs, self.site):
            folder.mkdir()
        self.start = StartOptions(
            home=self.home, state_dir=self.state, audit_dir=self.state / "audit", web_root=self.top, port=0,
            client_grace_s=60.0, live_prices=LIVE_PRICES, fake=True, fake_script=None, tool_paths=(),
        )
        values = settings.default_values(self.home)
        values["access"]["read_roots"] = [str(self.docs)]
        self.values = settings.normalize(values)
        self.resolved = Resolved(values=self.values, file_values=None, revision=0, locks=(), missing=(), access_source=("defaults", "defaults"))
        self.audit = AuditLog(self.state / "audit")
        self.meter = CostMeter(self.state, "parrot", None, cap_hour_usd=3.0, cap_day_usd=10.0)
        self.clock = [100.0]
        self.links: list[MemoryLink] = []

    def supervisor(self, resolved: Resolved | None = None, file_sha: str | None = None) -> Supervisor:
        self.sup = Supervisor(
            start=self.start, resolved=resolved or self.resolved, file_sha=file_sha, audit=self.audit, meter=self.meter,
            clock=lambda: self.clock[0],
        )
        return self.sup

    async def serve(self, resolved: Resolved | None = None, file_sha: str | None = None) -> MemoryLink:
        """A supervisor, its first session on a fake server, and a client attached to it."""
        supervisor = self.supervisor(resolved, file_sha)
        with self.assertLogs("jarvis", "INFO"):
            session = await supervisor.build(supervisor._resolved)
        self.server = FakeServer()
        self.server.session = session
        supervisor.attach(self.server)  # type: ignore[arg-type]
        return await self.client()

    async def client(self) -> MemoryLink:
        link = MemoryLink()
        self.links.append(link)
        await self.server.session.attach(link, HELLO)
        return link

    async def asyncTearDown(self) -> None:
        if hasattr(self, "sup"):
            await self.sup.stop()
        if hasattr(self, "server") and self.server.session is not None:
            await self.server.session.close()
        for link in self.links:
            self.assertEqual(link.invalid, [], "every brain message must validate against the schema")

    async def apply(self, link: MemoryLink, values: dict[str, Any], *, base_revision: int = 0, confirm: bool = True) -> dict[str, Any]:
        """Send settings.apply as the page does (and its yes to a confirmation); the last answer."""
        await self.server.session.handle_text(link, json.dumps({"type": "settings.apply", "base_revision": base_revision, "confirmed": False, "values": values}))
        result = link.messages("settings.result")[-1]
        if result["status"] == "confirm" and confirm:
            await self.server.session.handle_text(link, json.dumps({
                "type": "settings.apply", "base_revision": base_revision, "confirmed": True, "confirm_id": result["confirm_id"], "values": values,
            }))
            result = link.messages("settings.result")[-1]
        return result

    async def restarted(self) -> None:
        await until(lambda: not self.sup.restarting, timeout=10.0)

    def changed(self, **language: str) -> dict[str, Any]:
        values = copy.deepcopy(self.values)
        values["language"] = language.get("language", "fr-FR")
        return values


class MessageTest(SupervisorCase):
    async def test_the_settings_message_validates_and_says_what_runs(self) -> None:
        link = await self.serve()
        message = link.messages("settings")[0]
        self.assertEqual(message["revision"], 0)
        self.assertEqual(message["values"], self.values)
        self.assertEqual((message["locked"], message["missing"]), ([], []))
        self.assertNotIn("last_apply", message)
        self.assertEqual(message["file"], settings.display_path(self.state / "settings.json"))
        running = {entry["role"]: entry for entry in message["running"]}
        self.assertEqual(running["voice"], {"role": "voice", "state": "ready", "provider": "fake", "model": "parrot"})
        self.assertEqual(running["control"], {"role": "control", "state": "off", "reason": "control jobs are not allowed"})
        for role in ("vision", "worker", "summary"):
            self.assertIn(running[role]["state"], ("ready", "unavailable"))

    async def test_a_missing_folder_is_listed_and_a_role_without_read_folders_is_unavailable(self) -> None:
        values = copy.deepcopy(self.values)
        values["access"]["read_roots"] = [str(self.top / "gone")]
        resolved = Resolved(values=values, file_values=values, revision=1, locks=(), missing=("access.read_roots[0]",), access_source=("settings.json", "settings.json"))
        with mock.patch.object(sup.registry, "worker_model", return_value=mock.Mock()):
            link = await self.serve(resolved)
        message = link.messages("settings")[0]
        self.assertEqual(message["missing"], ["access.read_roots[0]"])
        worker = next(entry for entry in message["running"] if entry["role"] == "worker")
        self.assertEqual((worker["state"], worker["reason"]), ("unavailable", f"none of the read folders exists: {self.top / 'gone'}"))


class BuildTest(SupervisorCase):
    async def test_the_meter_warns_once_about_unpriced_models_but_not_about_openrouter(self) -> None:
        values = copy.deepcopy(self.values)
        values["roles"]["vision"] = {"provider": "openrouter", "model": "someone/typed-model"}
        values["roles"]["summary"] = {"provider": "anthropic", "model": "claude-typed-1"}
        values["limits"]["cap_day_usd"] = 4.0
        resolved = Resolved(values=values, file_values=None, revision=0, locks=(), missing=(), access_source=("defaults", "defaults"))
        supervisor = self.supervisor(resolved)
        with mock.patch.object(sup.registry, "vision_client", return_value=mock.Mock()), \
                mock.patch.object(sup.registry, "summary_model", return_value=mock.Mock()), \
                self.assertLogs("jarvis", "INFO") as logs:
            session = await supervisor.build(resolved)
        self.addAsyncCleanup(session.close)
        (warning,) = [line for line in logs.output if "cost meter" in line]
        self.assertIn("live model parrot is unpriced", warning)
        self.assertIn("model(s) claude-typed-1 unpriced", warning)
        self.assertNotIn("someone/typed-model", warning)
        self.assertIsNone(self.meter.live_price)
        self.assertEqual(self.meter.reading().cap_day_usd, 4.0)

    async def test_look_closely_charges_the_session_it_serves(self) -> None:
        supervisor = self.supervisor()
        with mock.patch.object(sup.registry, "vision_client", return_value=mock.Mock()) as built, self.assertLogs("jarvis", "INFO"):
            session = await supervisor.build(self.resolved)
        self.addAsyncCleanup(session.close)
        self.assertEqual(built.call_args.args, ("anthropic", "claude-haiku-5-5"))
        built.call_args.kwargs["on_usage"]("claude-haiku-5-5", Usage(input_tokens=100_000))
        self.assertAlmostEqual(self.meter.reading().today.claude_usd, 0.01)

    async def test_the_echo_guard_flag_reaches_the_session(self) -> None:
        self.start = dataclasses.replace(self.start, echo_guard="half-duplex")
        with self.assertLogs("jarvis", "INFO"):
            session = await self.supervisor().build(self.resolved)
        self.addAsyncCleanup(session.close)
        self.assertEqual(session._echo_guard.mode, "half-duplex")

    def test_the_voice_names_the_settings_only_when_they_can_let_a_job_look_inside_apps(self) -> None:
        allowed, not_allowed = mock.Mock(allow_control=True), mock.Mock(allow_control=False)
        running = mock.Mock()
        locked = [{"field": "access.control", "flag": "--no-control"}]
        mode_locked = [{"field": "access.control_mode", "flag": "--allow-control"}]
        self.assertEqual(sup._control_choice(not_allowed, None, []), "settings")
        self.assertEqual(sup._control_choice(not_allowed, None, locked), "locked")
        self.assertEqual(sup._control_choice(allowed, None, []), "unavailable")  # no permission or no key here
        self.assertEqual(sup._control_choice(allowed, running, mode_locked), "locked")
        self.assertEqual(sup._control_choice(allowed, running, locked), "settings")


class CheckTest(SupervisorCase):
    def widened(self) -> dict[str, Any]:
        values = copy.deepcopy(self.values)
        values["access"]["write_roots"] = [str(self.site)]
        return values

    def test_answers_in_order(self) -> None:
        supervisor = self.supervisor()
        bad = copy.deepcopy(self.values)
        bad["language"] = "not a tag"
        check = supervisor.check(bad, 5, confirmed=False, confirm_id=None, extra_lines=())
        self.assertEqual(check.errors, (("language", "is not a BCP-47 language tag such as en-US"),))  # errors before stale
        self.assertEqual(supervisor.check(self.values, 5, confirmed=False, confirm_id=None, extra_lines=()).stale_reason, settings.STALE_REVISION)
        self.assertTrue(supervisor.check(self.values, 0, confirmed=False, confirm_id=None, extra_lines=()).unchanged)
        ready = supervisor.check(self.changed(), 0, confirmed=False, confirm_id=None, extra_lines=())
        self.assertIsNotNone(ready.pending)
        self.assertEqual((ready.errors, ready.confirm_lines, ready.unchanged), ((), (), False))

    def test_an_outside_edit_of_the_file_is_stale(self) -> None:
        sha = settings.save_file(self.state, self.values, 1)
        resolved = Resolved(values=self.values, file_values=self.values, revision=1, locks=(), missing=(), access_source=("settings.json", "settings.json"))
        supervisor = self.supervisor(resolved, sha)
        self.assertTrue(supervisor.check(self.values, 1, confirmed=False, confirm_id=None, extra_lines=()).unchanged)
        settings.save_file(self.state, self.changed(), 1)
        self.assertEqual(supervisor.check(self.values, 1, confirmed=False, confirm_id=None, extra_lines=()).stale_reason, settings.STALE_FILE)
        (self.state / "settings.json").unlink()
        self.assertEqual(supervisor.check(self.values, 1, confirmed=False, confirm_id=None, extra_lines=()).stale_reason, settings.STALE_FILE)

    def test_a_confirmation_is_single_use_bound_to_the_values_and_expires(self) -> None:
        self.start = dataclasses.replace(self.start, permission_mode="safe")
        supervisor = self.supervisor()
        lines = (f"Jarvis can change files and run commands in {self.site} after you click Allow.", "The current conversation ends. Click Start to talk again.")
        # A yes on the first message still gets the confirmation.
        first = supervisor.check(self.widened(), 0, confirmed=True, confirm_id="c-000000000000", extra_lines=lines[1:])
        self.assertEqual(first.confirm_lines, lines)
        self.assertRegex(first.confirm_id, r"^c-[0-9a-f]{12}$")
        other = self.widened()
        other["language"] = "fr-FR"
        self.assertTrue(supervisor.check(other, 0, confirmed=True, confirm_id=first.confirm_id, extra_lines=()).confirm_lines)
        self.assertIsNone(supervisor.check(self.widened(), 0, confirmed=False, confirm_id=first.confirm_id, extra_lines=()).pending)
        ready = supervisor.check(self.widened(), 0, confirmed=True, confirm_id=first.confirm_id, extra_lines=lines[1:])
        self.assertIsNotNone(ready.pending)
        again = supervisor.check(self.widened(), 0, confirmed=True, confirm_id=first.confirm_id, extra_lines=())
        self.assertTrue(again.confirm_lines)  # used up
        self.clock[0] += sup.CONFIRM_TTL_S
        self.assertTrue(supervisor.check(self.widened(), 0, confirmed=True, confirm_id=again.confirm_id, extra_lines=()).confirm_lines)
        for _ in range(sup.CONFIRMS_KEPT + 2):
            supervisor.check(self.widened(), 0, confirmed=False, confirm_id=None, extra_lines=())
        self.assertEqual(len(supervisor._confirms), sup.CONFIRMS_KEPT)

    def test_more_reach_for_control_jobs_needs_the_confirmation(self) -> None:
        modes = {}
        for mode in ("dry-run", "background", "drive"):
            values = copy.deepcopy(self.values)
            values["access"].update(control=True, control_mode=mode)
            modes[mode] = values
        for old, new in (("dry-run", "background"), ("background", "drive"), ("dry-run", "drive")):
            with self.subTest(old=old, new=new):
                resolved = Resolved(values=modes[old], file_values=None, revision=0, locks=(), missing=(), access_source=("defaults", "defaults"))
                supervisor = self.supervisor(resolved)
                wider = supervisor.check(modes[new], 0, confirmed=False, confirm_id=None, extra_lines=())
                self.assertEqual(wider.confirm_lines, (
                    settings._CONTROL_WIDER[(old, new)], "Auto mode skips approval for all enabled app actions.",
                ))
                self.assertIsNone(wider.pending)
                yes = supervisor.check(modes[new], 0, confirmed=True, confirm_id=wider.confirm_id, extra_lines=())
                self.assertIsNotNone(yes.pending)
        # Less reach starts without a confirmation.
        resolved = Resolved(values=modes["drive"], file_values=None, revision=0, locks=(), missing=(), access_source=("defaults", "defaults"))
        self.assertIsNotNone(self.supervisor(resolved).check(modes["background"], 0, confirmed=False, confirm_id=None, extra_lines=()).pending)

    def test_a_locked_field_must_keep_its_value_and_the_file_keeps_its_own(self) -> None:
        file_values = copy.deepcopy(self.values)
        file_values["language"] = "de-DE"
        locks = ({"field": "language", "flag": "--language", "saved": "de-DE"},)
        resolved = Resolved(values=self.values, file_values=file_values, revision=1, locks=locks, missing=(), access_source=("settings.json", "settings.json"))
        supervisor = self.supervisor(resolved, settings.save_file(self.state, file_values, 1))
        check = supervisor.check(self.changed(), 1, confirmed=False, confirm_id=None, extra_lines=())
        self.assertEqual(check.errors, (("language", "set at start by --language; restart Jarvis without it to change this here"),))
        values = copy.deepcopy(self.values)
        values["limits"]["memory"] = False
        ready = supervisor.check(values, 1, confirmed=False, confirm_id=None, extra_lines=())
        self.assertEqual(ready.pending.to_save["language"], "de-DE")
        self.assertFalse(ready.pending.to_save["limits"]["memory"])
        self.assertEqual(ready.pending.changed, ("limits.memory",))

    def test_an_apply_changes_the_folders_while_start_flags_fix_control_jobs(self) -> None:
        # Started with --allow-control --control-mode background: the folders still come from the file.
        sha = settings.save_file(self.state, self.values, 1)
        in_force = copy.deepcopy(self.values)
        in_force["access"].update(control=True, control_mode="background")
        flags = (("access.control", "--allow-control"), ("access.control_mode", "--control-mode"), ("access.control_allow_apps", "--allow-control"))
        resolved = Resolved(
            values=in_force, file_values=self.values, revision=1, locks=tuple(settings.with_saved(flags, self.values)), missing=(),
            access_source=("settings.json", "start flags --allow-control --control-mode"),
        )
        supervisor = self.supervisor(resolved, sha)
        folders = copy.deepcopy(in_force)
        folders["access"]["write_roots"] = [str(self.site)]
        asked = supervisor.check(folders, 1, confirmed=False, confirm_id=None, extra_lines=())
        self.assertEqual(asked.confirm_lines, (f"In Auto mode Jarvis can change files and run commands in {self.site} without asking.",))
        ready = supervisor.check(folders, 1, confirmed=True, confirm_id=asked.confirm_id, extra_lines=())
        # The file keeps its own control choice: control jobs stay off when Jarvis starts without the flags.
        self.assertEqual(ready.pending.to_save["access"], {**self.values["access"], "write_roots": [str(self.site)]})
        self.assertEqual(ready.pending.changed, ("access.write_roots",))
        drive = copy.deepcopy(in_force)
        drive["access"]["control_mode"] = "drive"
        self.assertEqual(supervisor.check(drive, 1, confirmed=False, confirm_id=None, extra_lines=()).errors, (
            ("access.control_mode", "set at start by --control-mode; restart Jarvis without it to change this here"),
        ))

    def test_an_apply_changes_control_jobs_while_start_flags_fix_the_folders(self) -> None:
        # Started with --read-root: control jobs still come from the file.
        sha = settings.save_file(self.state, self.values, 1)
        in_force = copy.deepcopy(self.values)
        in_force["access"]["read_roots"] = [str(self.home)]
        flags = (("access.read_roots", "--read-root"), ("access.write_roots", "--read-root"), ("access.worker_network", "--read-root"))
        resolved = Resolved(
            values=in_force, file_values=self.values, revision=1, locks=tuple(settings.with_saved(flags, self.values)), missing=(),
            access_source=("start flags --read-root", "settings.json"),
        )
        supervisor = self.supervisor(resolved, sha)
        control = copy.deepcopy(in_force)
        control["access"].update(control=True, control_mode="drive")
        asked = supervisor.check(control, 1, confirmed=False, confirm_id=None, extra_lines=())
        self.assertEqual(asked.confirm_lines, (
            settings._CONTROL_ON["drive"].format(company="Anthropic"), "Auto mode skips approval for all enabled app actions.",
        ))
        ready = supervisor.check(control, 1, confirmed=True, confirm_id=asked.confirm_id, extra_lines=())
        self.assertEqual(ready.pending.to_save["access"], {**self.values["access"], "control": True, "control_mode": "drive"})
        self.assertEqual(ready.pending.changed, ("access.control", "access.control_mode"))
        write = copy.deepcopy(in_force)
        write["access"]["write_roots"] = [str(self.site)]
        self.assertEqual(supervisor.check(write, 1, confirmed=False, confirm_id=None, extra_lines=()).errors, (
            ("access.write_roots", "set at start by --read-root; restart Jarvis without it to change this here"),
        ))

    def test_a_locked_model_refuses_a_provider_its_saved_model_does_not_belong_to(self) -> None:
        # Started with --look-model: the file keeps its own model, an Anthropic one, so a saved OpenAI
        # provider would stop the next start.
        sha = settings.save_file(self.state, self.values, 1)
        in_force = copy.deepcopy(self.values)
        in_force["roles"]["vision"]["model"] = "my-zoom-model"
        locks = ({"field": "roles.vision.model", "flag": "--look-model", "saved": "claude-haiku-5-5"},)
        resolved = Resolved(values=in_force, file_values=self.values, revision=1, locks=locks, missing=(), access_source=("settings.json", "settings.json"))
        supervisor = self.supervisor(resolved, sha)
        moved = copy.deepcopy(in_force)
        moved["roles"]["vision"]["provider"] = "openai"
        check = supervisor.check(moved, 1, confirmed=False, confirm_id=None, extra_lines=())
        self.assertEqual(check.errors, (("roles.vision.provider", "set at start by --look-model; restart Jarvis without it to change this here"),))
        # A saved model that fits the new provider is fine: the file then loads at the next start.
        typed = copy.deepcopy(self.values)
        typed["roles"]["vision"]["model"] = "typed-model"
        sha = settings.save_file(self.state, typed, 1)
        resolved = Resolved(values=in_force, file_values=typed, revision=1, locks=locks, missing=(), access_source=("settings.json", "settings.json"))
        ready = self.supervisor(resolved, sha).check(moved, 1, confirmed=True, confirm_id=None, extra_lines=())
        if ready.confirm_id is not None:
            ready = self.sup.check(moved, 1, confirmed=True, confirm_id=ready.confirm_id, extra_lines=())
        self.assertEqual(ready.pending.to_save["roles"]["vision"], {"provider": "openai", "model": "typed-model"})
        self.assertEqual(settings.validate(ready.pending.to_save, self.start, stored=True)[0], [])

    def test_a_locked_voice_name_refuses_a_voice_company_it_does_not_belong_to(self) -> None:
        sha = settings.save_file(self.state, self.values, 1)
        in_force = copy.deepcopy(self.values)
        in_force["roles"]["voice"]["voice"] = "my-voice"
        locks = ({"field": "roles.voice.voice", "flag": "--voice", "saved": "marin"},)
        resolved = Resolved(values=in_force, file_values=self.values, revision=1, locks=locks, missing=(), access_source=("settings.json", "settings.json"))
        moved = copy.deepcopy(in_force)
        moved["roles"]["voice"].update(provider="xai", model="grok-voice-3.0")
        check = self.supervisor(resolved, sha).check(moved, 1, confirmed=False, confirm_id=None, extra_lines=())
        self.assertEqual(check.errors, (("roles.voice.provider", "set at start by --voice; restart Jarvis without it to change this here"),))


class RestartTest(SupervisorCase):
    async def test_an_apply_restarts_with_the_new_settings_and_saves_them(self) -> None:
        link = await self.serve()
        old = self.server.session
        with self.assertLogs("jarvis", "INFO") as logs:
            result = await self.apply(link, self.changed())
            self.assertEqual(result, {"type": "settings.result", "status": "restarting", "revision": 1})
            self.assertTrue(self.server.held)
            await self.restarted()
        self.assertEqual(link.closed, (1012, "restarting with new settings"))
        self.assertIsNot(self.server.session, old)
        self.assertEqual(self.server.swaps, [self.server.session])
        self.assertIn("settings revision 1 applied: changed language", "\n".join(logs.output))
        values, revision, sha = settings.load_file(self.state)
        self.assertEqual((values["language"], revision), ("fr-FR", 1))
        self.assertEqual(sha, self.sup._file_sha)
        self.assertEqual(self.sup._resolved.access_source, ("settings.json", "settings.json"))  # the defaults are saved now
        again = await self.client()
        welcome, state, message = again.items[:3]
        self.assertFalse(welcome["resumed"])
        self.assertEqual(message["last_apply"], {"ok": True, "revision": 1, "message": "Applied. Jarvis restarted with the new settings."})
        self.assertEqual((message["revision"], message["values"]["language"]), (1, "fr-FR"))
        record = [json.loads(line) for path in (self.state / "audit").glob("*.jsonl") for line in path.read_text().splitlines()]
        self.assertEqual([(r["event"], r["revision"], r["changed"], r["widening"]) for r in record], [("settings_applied", 1, ["language"], [])])

    async def test_the_parts_of_the_process_are_kept_and_job_ids_go_on(self) -> None:
        worker = FakeWorker()
        with mock.patch.object(sup, "task_worker", return_value=(worker, sup._entry("worker", "ready", "anthropic", "m"))):
            link = await self.serve()
            old = self.server.session
            self.assertEqual(old._jobs.start("first job"), "job-1")
            await link.wait_for(lambda m: isinstance(m, dict) and m["type"] == "task" and m["phase"] == "done")
            with self.assertLogs("jarvis", "INFO"):
                await self.apply(link, self.changed())
                await self.restarted()
        new = self.server.session
        self.assertIs(new._meter, old._meter)
        self.assertIs(new._memory, old._memory)
        self.assertIs(new._jobs._job_numbers, old._jobs._job_numbers)
        self.assertEqual(new._jobs.start("second job"), "job-2")

    async def test_a_cap_reached_while_the_old_session_closes_is_carried_over(self) -> None:
        link = await self.serve()
        old = self.server.session
        real_close = old._close

        async def close_and_charge(code: int, reason: str) -> None:
            await real_close(code, reason)
            self.meter.add_claude_usd(20.0, role="summary")  # the run's summary passes today's cap

        old._close = close_and_charge
        with self.assertLogs("jarvis", "INFO"):
            await self.apply(link, self.changed())
            await self.restarted()
        self.assertTrue(self.server.session.capped)
        again = await self.client()
        self.assertEqual(again.messages("state")[0]["live"], "capped")
        await self.server.session.handle_text(again, json.dumps({"type": "live.start"}))
        self.assertEqual(again.errors(), ["capped"])

    async def test_an_old_session_slow_to_close_tells_the_page_at_once(self) -> None:
        link = await self.serve()
        old = self.server.session
        finish = asyncio.Event()

        async def slow_close() -> None:
            await finish.wait()

        old._tools.close = slow_close  # a step of close() that outlasts the deadline
        with mock.patch.object(sup, "CLOSE_DEADLINE_S", 0.2), self.assertLogs("jarvis", "INFO"):
            await self.apply(link, self.changed())
            await until(lambda: link.closed is not None, timeout=1.0)
            self.assertEqual(link.closed, (1012, "restarting with new settings"))  # before the close ends
            await self.restarted()
        self.assertIsNot(self.server.session, old)
        finish.set()
        await old.close()

    async def test_a_cap_reached_after_the_swap_by_the_old_session_still_holds(self) -> None:
        link = await self.serve()
        with self.assertLogs("jarvis", "INFO"):
            await self.apply(link, self.changed())
            await self.restarted()
        new = self.server.session
        self.assertFalse(new.capped)
        again = await self.client()
        with self.assertLogs("jarvis", "INFO"):
            self.meter.add_claude_usd(20.0, role="summary")  # a late charge of the old session, past today's cap
            await new.handle_text(again, json.dumps({"type": "live.start"}))
        self.assertEqual(again.errors(), ["capped"])
        self.assertTrue(new.capped)
        self.assertEqual(again.messages("state")[-1]["live"], "capped")  # so Resume can lift it

    async def test_new_settings_that_cannot_start_bring_the_previous_ones_back(self) -> None:
        link = await self.serve()
        real_build = self.sup.build
        calls: list[Resolved] = []

        async def failing_build(resolved: Resolved, **options: Any) -> Any:
            calls.append(resolved)
            if len(calls) == 1:
                raise RuntimeError(f"the provider said {SENTINEL}")
            return await real_build(resolved, **options)

        with mock.patch.object(self.sup, "build", side_effect=failing_build), self.assertLogs("jarvis", "INFO"):
            await self.apply(link, self.changed())
            await self.restarted()
        self.assertEqual([resolved.values["language"] for resolved in calls], ["fr-FR", "en-US"])
        self.assertFalse((self.state / "settings.json").exists())
        again = await self.client()
        message = again.messages("settings")[0]
        self.assertEqual((message["revision"], message["values"]["language"]), (0, "en-US"))
        self.assertEqual(message["last_apply"], {
            "ok": False, "revision": 0,
            "message": "The new settings could not start (an unexpected error (RuntimeError); see the terminal where Jarvis runs). "
                       "Jarvis is back on the previous settings; nothing was saved.",
        })
        self.assertNotIn(SENTINEL, json.dumps(message))
        self.assertFalse(self.sup.fatal.is_set())

    async def test_a_save_that_fails_names_only_the_error(self) -> None:
        link = await self.serve()
        error = OSError(28, "No space left on device", str(self.state / "settings.json"))
        with mock.patch.object(sup.settings, "save_file", side_effect=error), self.assertLogs("jarvis", "INFO"):
            await self.apply(link, self.changed())
            await self.restarted()
        message = (await self.client()).messages("settings")[0]
        self.assertEqual(message["last_apply"]["message"], "The new settings could not start (No space left on device). Jarvis is back on the previous settings; nothing was saved.")

    async def test_an_old_session_that_fails_to_close_does_not_stop_the_restart(self) -> None:
        link = await self.serve()
        old = self.server.session

        async def broken(code: int, reason: str) -> None:
            raise RuntimeError("close failed")

        old._close = broken
        with self.assertLogs("jarvis", "INFO") as logs:
            await self.apply(link, self.changed())
            await self.restarted()
        self.assertIsNot(self.server.session, old)
        self.assertIn("the old session did not close cleanly", "\n".join(logs.output))
        self.assertTrue((self.state / "settings.json").exists())

    async def test_a_restart_past_its_deadline_is_fatal(self) -> None:
        link = await self.serve()

        async def hangs(resolved: Resolved, **options: Any) -> Any:
            await asyncio.Event().wait()

        with mock.patch.object(sup, "RESTART_DEADLINE_S", 0.2), mock.patch.object(self.sup, "build", side_effect=hangs), \
                self.assertLogs("jarvis", "INFO") as logs:
            await self.apply(link, self.changed())
            await until(lambda: self.sup.fatal.is_set())
        self.assertEqual(self.sup.fatal_reason, "the restart took longer than 0.2 s")
        self.assertFalse(self.sup.restarting)
        self.assertIn("the brain could not restart", "\n".join(logs.output))
        self.server.session = None  # closed by the restart

    async def test_when_the_previous_settings_cannot_start_either_the_brain_stops(self) -> None:
        link = await self.serve()

        async def fails(resolved: Resolved, **options: Any) -> Any:
            raise RuntimeError("no")

        with mock.patch.object(self.sup, "build", side_effect=fails), self.assertLogs("jarvis", "INFO"):
            await self.apply(link, self.changed())
            await until(lambda: self.sup.fatal.is_set())
        self.assertEqual(self.sup.fatal_reason, "an unexpected error (RuntimeError); see the terminal where Jarvis runs")
        self.server.session = None

    async def test_a_stop_during_a_restart_closes_the_session_it_built(self) -> None:
        link = await self.serve()
        built: list[Any] = []
        real = self.sup._build_unswapped

        async def build_then_hang(resolved: Resolved, **options: Any) -> Any:
            built.append(await real(resolved, **options))
            await asyncio.Event().wait()

        with mock.patch.object(self.sup, "_build_unswapped", side_effect=build_then_hang), self.assertLogs("jarvis", "INFO"):
            await self.apply(link, self.changed())
            await until(lambda: built)
            await self.sup.stop()
        self.assertTrue(built[0]._close_task is not None and built[0]._close_task.done())
        self.assertEqual(self.server.swaps, [])
        self.assertFalse(self.sup.fatal.is_set())
        self.server.session = None

    async def test_answers_built_from_the_longest_path_validate(self) -> None:
        link = await self.serve()
        values = copy.deepcopy(self.values)
        values["access"]["write_roots"] = [str(self.top / ("x" * (4096 - len(str(self.top)) - 1)))]
        result = await self.apply(link, values, confirm=False)
        self.assertEqual(result["status"], "invalid")
        values["access"]["write_roots"] = [str(self.site)]
        values["access"]["read_roots"] = [str(self.docs), str(self.site)]
        result = await self.apply(link, values, confirm=False)
        self.assertEqual(result["status"], "confirm")
        self.assertEqual(link.invalid, [])


class ApprovalsTest(SupervisorCase):
    """The approval start flags with the settings: control jobs in background mode, a fresh policy at every build,
    and an Apply that does not fit a flag."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.start = dataclasses.replace(self.start, control_approval="session", permission_mode="safe")
        values = copy.deepcopy(self.values)
        values["access"].update(control=True, control_mode="background")
        self.values = values
        self.resolved = Resolved(values=values, file_values=None, revision=0, locks=(), missing=(), access_source=("defaults", "defaults"))
        # Stand-ins for the worker, the control model, the preflight and the real background driver: nothing here
        # loads a macOS framework or a provider package.
        parts = contextlib.ExitStack()
        self.addCleanup(parts.close)
        parts.enter_context(mock.patch.object(sup, "task_worker", return_value=(FakeWorker(), sup._entry("worker", "ready", "anthropic", "m"))))
        parts.enter_context(mock.patch.object(sup, "control_status", return_value=ControlStatus(True, "checked", "background")))
        parts.enter_context(mock.patch.object(sup.registry, "control_model", return_value=mock.Mock()))
        parts.enter_context(mock.patch.object(macos_background, "MacBackgroundDriver", FakeBackground))

    async def test_a_background_build_gets_its_driver_its_instructions_and_the_approval_flags(self) -> None:
        supervisor = self.supervisor()
        with self.assertLogs("jarvis", "INFO"):
            session = await supervisor.build(self.resolved)
        self.addAsyncCleanup(session.close)
        self.assertEqual(session._jobs.control_mode, "background")
        # Live control: the voice's own steps on one worker, full control jobs (with the risk gate) on the other.
        paths = session._jobs._control
        self.assertIsInstance(paths.live._driver, FakeBackground)
        self.assertIsInstance(paths.loop._driver, FakeBackground)
        self.assertIsNotNone(paths.loop._gate)
        self.assertIsNone(paths.live._gate)  # the live path gates in control/live.py, with the user's confirmation
        self.assertIn("with Jarvis's own cursor, while the user keeps their mouse and keyboard", session._instructions)
        self.assertIn('call run_task with access "control"', session._instructions)
        self.assertTrue(session._approvals.offers_session("control"))
        self.assertEqual(session._approvals.setting("write"), "each")
        control = next(entry for entry in supervisor._running if entry["role"] == "control")
        self.assertEqual(control["state"], "ready")

    async def test_auto_covers_both_control_paths_and_only_enabled_access(self) -> None:
        self.start = dataclasses.replace(self.start, permission_mode="auto")
        supervisor = self.supervisor()
        session = await supervisor.build(self.resolved)
        self.addAsyncCleanup(session.close)
        self.assertTrue(session._jobs.automatic_control)
        self.assertFalse(session._approvals.automatic("write"))
        self.assertIn("Auto mode is enabled for app actions", session._instructions)
        self.assertNotIn("confirmed true", session._instructions)
        self.assertEqual([a["access"] for a in session._approvals.active()], ["control"])
        gate = session._jobs._control.loop._gate
        self.assertIsNone(await gate("key", {"text": "backspace"}, "press backspace", "com.apple.iCal"))
        session._approvals.revoke("control")
        self.assertFalse(session._jobs.automatic_control)
        self.assertTrue(session._jobs.would_ask("control", ControlTarget("com.apple.Notes", "Notes", 501)))

    async def test_a_permission_for_this_session_ends_at_an_apply(self) -> None:
        link = await self.serve()
        old = self.server.session
        notes = control_scope("background", ControlTarget("com.apple.Notes", "Notes", 501))
        old._approvals.grant(notes)
        self.assertEqual(old._approvals.decide(notes), "session")
        with self.assertLogs("jarvis", "INFO"):
            await self.apply(link, self.changed())
            await self.restarted()
        new = self.server.session
        self.assertIsNot(new, old)
        self.assertIsNot(new._approvals, old._approvals)
        self.assertIsNone(new._approvals.decide(notes))  # asks again
        self.assertTrue(new._approvals.offers_session("control"))  # the start flag still holds

    async def test_a_permission_taken_back_stays_taken_back_after_an_apply(self) -> None:
        link = await self.serve()
        old = self.server.session
        notes = control_scope("background", ControlTarget("com.apple.Notes", "Notes", 501))
        old._approvals.grant(notes)
        await old.handle_text(link, json.dumps({"type": "approval.revoke", "access": "control"}))
        self.assertEqual(link.messages("approvals")[-1]["approvals"], [])
        with self.assertLogs("jarvis", "INFO"):
            await self.apply(link, self.changed())
            await self.restarted()
        new = self.server.session
        self.assertIsNot(new, old)
        self.assertFalse(new._approvals.offers_session("control"))  # asks for every job until the brain stops
        self.assertIsNone(new._approvals.decide(notes))
        self.assertEqual(new._approvals.active(), [])

    async def test_the_setting_never_taken_back_stays_off_after_an_apply(self) -> None:
        self.start = dataclasses.replace(self.start, write_approval="never")
        self.values["access"]["write_roots"] = [str(self.site)]
        resolved = Resolved(values=self.values, file_values=None, revision=0, locks=(), missing=(), access_source=("defaults", "defaults"))
        writer = FakeWorker(write_scope=WriteScope((str(self.site),), network=False))
        with mock.patch.object(sup, "task_worker", return_value=(writer, sup._entry("worker", "ready", "anthropic", "m"))):
            link = await self.serve(resolved)
            old = self.server.session
            self.assertEqual(old._approvals.setting("write"), "never")
            await old.handle_text(link, json.dumps({"type": "approval.revoke", "access": "write"}))
            with self.assertLogs("jarvis", "INFO"):
                await self.apply(link, self.changed())
                await self.restarted()
        new = self.server.session
        self.assertIsNot(new, old)
        self.assertEqual(new._approvals.setting("write"), "each")
        self.assertEqual(new._approvals.active(), [])

    async def test_the_confirmation_of_an_apply_follows_what_was_taken_back(self) -> None:
        dry = copy.deepcopy(self.values)
        dry["access"]["control_mode"] = "dry-run"
        resolved = Resolved(values=dry, file_values=None, revision=0, locks=(), missing=(), access_source=("defaults", "defaults"))
        supervisor = self.supervisor(resolved)
        with mock.patch.object(sup, "control_status", return_value=ControlStatus(True, "checked", "dry-run")), self.assertLogs("jarvis", "INFO"):
            session = await supervisor.build(resolved)
        self.addAsyncCleanup(session.close)
        wider = settings._CONTROL_WIDER[("dry-run", "background")]
        asked = supervisor.check(self.values, 0, confirmed=False, confirm_id=None, extra_lines=())
        self.assertEqual(asked.confirm_lines, (wider, settings._CONTROL_APPROVED[("session", "background")]))
        with self.assertLogs("jarvis", "INFO"):
            session._approvals.revoke("control")
        # Every control job asks from now on, so the text no longer says that later jobs start without asking.
        asked = supervisor.check(self.values, 0, confirmed=False, confirm_id=None, extra_lines=())
        self.assertEqual(asked.confirm_lines, (wider,))

    async def test_an_approval_flag_holds_only_while_its_jobs_can_run(self) -> None:
        self.start = dataclasses.replace(self.start, control_approval="never")
        self.values["access"]["control_mode"] = "dry-run"
        resolved = Resolved(values=self.values, file_values=None, revision=0, locks=(), missing=(), access_source=("defaults", "defaults"))
        supervisor = self.supervisor(resolved)
        unavailable = ControlStatus(False, "Screen Recording is not granted", "dry-run")
        with mock.patch.object(sup, "control_status", return_value=unavailable), self.assertLogs("jarvis", "INFO"):
            session = await supervisor.build(resolved)
        self.addAsyncCleanup(session.close)
        self.assertEqual(session._approvals.setting("control"), "each")
        self.assertEqual(session._approvals.active(), [])

    async def test_an_apply_that_does_not_fit_an_approval_flag_names_it_and_saves_nothing(self) -> None:
        link = await self.serve()
        old = self.server.session
        flag = "Jarvis was started with --control-approval session"
        off = copy.deepcopy(self.values)
        off["access"].update(control=False, control_mode="dry-run")
        result = await self.apply(link, off)
        self.assertEqual(result["errors"], [{"field": "access.control", "message": f"control jobs must be allowed: {flag}"}])
        self.assertFalse(self.server.held)
        self.assertIs(self.server.session, old)
        self.assertFalse((self.state / settings.SETTINGS_FILE).exists())
        self.assertEqual(self.sup._resolved.revision, 0)

    def test_a_write_approval_flag_needs_a_write_folder_in_the_settings(self) -> None:
        self.start = dataclasses.replace(self.start, write_approval="never")
        with_site = copy.deepcopy(self.values)
        with_site["access"]["write_roots"] = [str(self.site)]
        supervisor = self.supervisor(Resolved(values=with_site, file_values=None, revision=0, locks=(), missing=(), access_source=("defaults", "defaults")))
        check = supervisor.check(self.values, 0, confirmed=False, confirm_id=None, extra_lines=())
        self.assertEqual(check.errors, (
            ("access.write_roots", "needs a folder Jarvis may change: Jarvis was started with --write-approval never"),
        ))
        self.assertIsNone(check.pending)


class MainTest(unittest.TestCase):
    def test_a_fatal_restart_ends_the_brain_with_1(self) -> None:
        with tempfile.TemporaryDirectory() as state, mock.patch.object(cli.logging, "basicConfig"), \
                mock.patch.object(cli, "_serve", new=mock.AsyncMock(return_value="the restart took longer than 120 s")) as serve, \
                self.assertLogs("jarvis", "INFO") as logs:
            code = cli.main(["serve", "--backend", "fake", "--state-dir", state])
        serve.assert_called_once()
        self.assertEqual(code, 1)
        self.assertIn("the brain cannot start again: the restart took longer than 120 s", logs.output[-1])
        self.assertIn("access: folders from defaults: read", "\n".join(logs.output))
        self.assertIn(". Control jobs from defaults: off; apps none", "\n".join(logs.output))


@unittest.skipUnless(HAVE_WEBSOCKETS, "the websockets package is not installed")
class ServerHoldTest(SupervisorCase):
    """The real server: a hello during a restart waits for the next session; a stop releases held hellos."""

    async def test_a_hello_during_hold_attaches_to_the_next_session(self) -> None:
        from jarvis.server import BrainServer

        supervisor = self.supervisor()
        with self.assertLogs("jarvis", "INFO"):
            first = await supervisor.build(self.resolved)
        server = BrainServer(session=first, token="t", web_root=self.top, host="127.0.0.1", port=0)
        await server.start()
        self.addAsyncCleanup(server.stop)
        port = server.port
        origin = f"http://127.0.0.1:{port}"
        server.hold()
        async with connect(f"ws://127.0.0.1:{port}/v1/session", origin=origin, compression=None) as ws:
            await ws.send(json.dumps(HELLO))
            await asyncio.sleep(0.1)
            with self.assertLogs("jarvis", "INFO"):
                second = await supervisor.build(self.resolved)
            server.swap_session(second)
            welcome = json.loads(await asyncio.wait_for(ws.recv(), 5))
            self.assertEqual(welcome["type"], "welcome")
            self.assertIsNotNone(second.session_id)
            self.assertIsNone(first.session_id)
        self.assertEqual(server.port, port)
        await first.close()
        server.hold()
        async with connect(f"ws://127.0.0.1:{port}/v1/session", origin=origin, compression=None) as ws:
            await ws.send(json.dumps(HELLO))
            await asyncio.sleep(0.1)
            await server.stop()
            await asyncio.wait_for(ws.wait_closed(), 5)
            self.assertEqual(ws.close_code, 1001)


if __name__ == "__main__":
    unittest.main()


class DecisionLineTest(unittest.TestCase):
    def test_a_fallback_after_the_build_shows_in_the_next_settings_message(self) -> None:
        from types import SimpleNamespace

        ready = {"role": "decision", "state": "ready", "provider": "local", "model": "selfjev-4b-vision"}
        holder = SimpleNamespace(_running=[{"role": "talk", "state": "ready"}, ready], _decider=SimpleNamespace(fallback=None))
        self.assertEqual(sup.Supervisor._running_now(holder), holder._running)  # type: ignore[arg-type]
        holder._decider.fallback = "no answer within 8 s"
        running = sup.Supervisor._running_now(holder)  # type: ignore[arg-type]
        self.assertEqual(running[1], {**ready, "state": "unavailable", "reason": "heuristic fallback: no answer within 8 s"})
        self.assertEqual(holder._running[1]["state"], "ready")  # the kept list is not changed
