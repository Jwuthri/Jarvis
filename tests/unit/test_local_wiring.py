"""The supervisor with models and speech on this Mac: what runs, why a role cannot, the local server found
later, the warnings, the cost meter and the settings message. A fake model server on 127.0.0.1, the fake
speech helper and a fake say program stand in for the programs of this Mac."""

from __future__ import annotations

import copy
import dataclasses
import functools
import json
import os
import tempfile
from pathlib import Path
from typing import Any
from unittest import mock

from jarvis import net_guard, schema, settings
from jarvis import supervisor as sup
from jarvis.config import config_from
from jarvis.lifecycle.cost import LIVE_PRICES, CostMeter
from jarvis.live.local_voice import engines, tts_say
from jarvis.providers import catalog, local_server
from jarvis.settings import Resolved, StartOptions
from jarvis.supervisor import Supervisor
from jarvis.worker.audit import AuditLog
from jarvis.worker.policy import WritePolicy

from tests.unit.local_fakes import FakeLocalServer
from tests.unit.test_local_proc import install_fixture
from tests.unit.test_session import SessionTestCase, until

# The curated defaults of each role on this Mac, as the server must list them.
DEFAULTS = ("qwen3-vl:4b-instruct", "qwen3:8b", "qwen3-vl:8b", "qwen3:4b-instruct-2507")


def local_values(home: Path, docs: Path, server: str, helper: str, *, offline: bool = False) -> dict[str, Any]:
    """Every role on this Mac: the voice on Apple speech through ``helper``, the models on ``server``."""
    values = settings.default_values(home)
    for role in catalog.ROLES:
        values["roles"][role] = {"provider": "local", "model": catalog.default_model(role, "local")}
    values["roles"]["voice"] = {"provider": "local", "model": "apple-speech", "voice": "default"}
    values["access"]["read_roots"] = [str(docs)]
    values["limits"]["offline"] = offline
    values["local"].update(server_url=server, speech_helper=helper)
    return settings.normalize(values)


class LocalCase(SessionTestCase):
    """A supervisor whose settings put every role on this Mac. ``self.session`` is the session it built."""

    server_kind = "ollama"

    async def asyncSetUp(self) -> None:
        self.top = Path(os.path.realpath(self.enterContext(tempfile.TemporaryDirectory())))
        self.home, self.docs, self.state = (self.top / name for name in ("home", "docs", "state"))
        for folder in (self.home, self.docs):
            folder.mkdir()
        self.server = FakeLocalServer(kind=self.server_kind, models=DEFAULTS)  # type: ignore[arg-type]
        self.server.start()
        self.addCleanup(self.server.stop)
        self.helper = install_fixture(self, "fake_speech_helper.py")
        self.say = install_fixture(self, "fake_say.py")
        self.enterContext(mock.patch.object(tts_say, "SAY_PROGRAM", str(self.say)))
        local_server.forget_remote_checks()
        self.addCleanup(local_server.forget_remote_checks)
        self.addCleanup(net_guard.set_offline, False)
        self.addAsyncCleanup(engines.retain, None)
        self.start = StartOptions(
            home=self.home, state_dir=self.state, audit_dir=self.state / "audit", web_root=self.top, port=0,
            client_grace_s=60.0, live_prices=LIVE_PRICES, fake=False, fake_script=None, tool_paths=(),
        )
        self.values = local_values(self.home, self.docs, self.server.url, str(self.helper))
        self.links = []
        self.mic_seq = 0

    def resolved(self, values: dict[str, Any] | None = None) -> Resolved:
        return Resolved(
            values=values if values is not None else self.values, file_values=None, revision=0, locks=(), missing=(),
            access_source=("defaults", "defaults"),
        )

    async def build(self, values: dict[str, Any] | None = None, *, start: StartOptions | None = None) -> Supervisor:
        if start is not None:
            self.start = start
        meter = CostMeter(self.state, "whisper-server", None, cap_hour_usd=3.0, cap_day_usd=10.0)
        self.sup = Supervisor(start=self.start, resolved=self.resolved(values), file_sha=None, audit=AuditLog(self.state / "audit"), meter=meter)
        self.addAsyncCleanup(self.sup.stop)
        self.session = await self.sup.build(self.sup._resolved)
        return self.sup

    def running(self) -> dict[str, dict[str, Any]]:
        return {entry["role"]: entry for entry in self.sup.message()["running"]}

    def where(self) -> str:
        return self.server.url.removeprefix("http://").removesuffix("/v1")


class EveryRoleOnThisMacTest(LocalCase):
    async def test_every_role_runs_on_this_mac_and_the_settings_message_says_so(self) -> None:
        with self.assertLogs("jarvis", "INFO") as logs, mock.patch.object(engines, "retain", wraps=engines.retain) as retain:
            await self.build()
        lines = [record.getMessage() for record in logs.records]
        self.assertIn(f"local server at {self.server.url}: Ollama 0.13.5, 4 models", lines)
        self.assertIn(
            f"local voice: speech-to-text apple-speech ({self.helper}), talk local qwen3:4b-instruct-2507, voice say default at "
            "the system rate", lines,
        )
        self.assertFalse([line for line in lines if line.startswith("cost meter")])  # models on this Mac cost nothing
        retain.assert_called_once_with(sup.speech_setup(config_from(self.start, self.resolved())))
        self.assertEqual(self.sup.message()["running"], [
            {"role": "voice", "state": "ready", "provider": "local", "model": "apple-speech"},
            {"role": "vision", "state": "ready", "provider": "local", "model": "qwen3-vl:4b-instruct"},
            {"role": "worker", "state": "ready", "provider": "local", "model": "qwen3:8b"},
            {"role": "control", "state": "off", "reason": "control jobs are not allowed"},
            {"role": "summary", "state": "ready", "provider": "local", "model": "qwen3:4b-instruct-2507"},
            {"role": "talk", "state": "ready", "provider": "local", "model": "qwen3:4b-instruct-2507"},
        ])
        link = await self.attach(mic_rates=[16000])  # every brain message is checked against the schema
        message = link.messages("settings")[0]
        schema.validate("brain", message)
        self.assertEqual(message["catalog"]["local"]["server"], {
            "url": self.server.url, "reachable": True, "kind": "ollama", "version": "0.13.5",
            "models": sorted(DEFAULTS), "refused": [], "reason": None,
        })
        speech = {entry["engine"]: entry["ready"] for entry in message["catalog"]["local"]["speech"]}
        self.assertTrue(speech["apple-speech"] and speech["whisper-server"])
        self.assertEqual(
            [v["id"] for v in message["catalog"]["voices"] if v["provider"] == "local"],
            ["default", "qwen3-tts:Ryan", "kokoro:af_heart", "Albert", "Bad News", "Eddy (English (UK))"],
        )
        self.assertEqual(message["egress"], {"offline": False, "nothing_leaves": True, "lines": [
            f"Jarvis connects only to programs on this Mac: {self.where()} (Ollama); and it runs the speech helper {self.helper}.",
            "Jarvis cannot see whether those programs send anything on.",
            "Jarvis refuses the Ollama cloud models it can see, but does not check Ollama's own cloud setting: set OLLAMA_NO_CLOUD=1.",
        ]})
        welcome = link.messages("welcome")[0]
        self.assertEqual((welcome["provider"], welcome["model"], welcome["caps"]["video"]), ("local", "apple-speech", "none"))

    async def test_a_model_missing_or_run_elsewhere_makes_its_role_unavailable(self) -> None:
        self.server.set_models(("qwen3-vl:8b",), remote=("qwen3-vl:4b-instruct",))
        with self.assertLogs("jarvis", "INFO") as logs:
            await self.build()
        missing = "the model {0} is not on the local server at {1}: run ollama pull {0}, or load it in LM Studio"
        running = self.running()
        self.assertEqual(running["vision"]["reason"], "the model qwen3-vl:4b-instruct runs outside this Mac (an Ollama cloud model); choose a local one")
        self.assertEqual(running["worker"], {
            "role": "worker", "state": "unavailable", "provider": "local", "model": "qwen3:8b", "reason": missing.format("qwen3:8b", self.where()),
        })
        self.assertEqual((running["summary"]["state"], running["talk"]["state"]), ("unavailable", "unavailable"))
        self.assertEqual(running["voice"]["reason"], missing.format("qwen3:4b-instruct-2507", self.where()))
        self.assertIn(
            f"local server at {self.server.url}: refused 1 models that run outside this Mac: qwen3-vl:4b-instruct; set OLLAMA_NO_CLOUD=1 to hide them",
            [record.getMessage() for record in logs.records],
        )
        link = await self.attach(mic_rates=[16000])
        await self.text(link, {"type": "live.start"})
        self.assertEqual(link.errors(), ["voice_unavailable"])

    async def test_the_start_log_holds_no_line_break_from_the_server(self) -> None:
        # A program on loopback chooses the names it lists: only ids Jarvis can name reach the log.
        self.server.set_models(DEFAULTS, remote=("evil\nWARNING:jarvis:forged line", "kimi-k2:cloud"))
        self.server.version = "0.13.5\r\nWARNING:jarvis:forged"
        with self.assertLogs("jarvis", "INFO") as logs:
            await self.build()
        lines = [record.getMessage() for record in logs.records]
        self.assertFalse([line for line in lines if "\n" in line or "\r" in line])
        self.assertIn(
            f"local server at {self.server.url}: refused 1 models that run outside this Mac: kimi-k2:cloud; set OLLAMA_NO_CLOUD=1 to hide them",
            lines,
        )
        self.assertIn(f"local server at {self.server.url}: left out 1 model ids that Jarvis cannot use", lines)

    async def test_a_voice_without_its_helper_is_unavailable(self) -> None:
        values = copy.deepcopy(self.values)
        values["local"]["speech_helper"] = ""
        with self.assertLogs("jarvis", "INFO"):
            await self.build(values)
        self.assertEqual(self.running()["voice"], {
            "role": "voice", "state": "unavailable", "provider": "local", "model": "apple-speech",
            "reason": "no Apple speech helper is set: start Jarvis from the Mac app, or give --speech-helper PATH",
        })
        self.assertEqual(self.running()["talk"]["state"], "ready")

    async def test_a_talk_model_on_openai_needs_its_key_and_is_priced_by_the_meter(self) -> None:
        values = copy.deepcopy(self.values)
        values["roles"]["talk"] = {"provider": "openai", "model": "typed-model"}
        no_key = "the talk model has no OpenAI key: set OPENAI_API_KEY"
        with mock.patch.dict(os.environ), mock.patch.object(catalog.importlib.util, "find_spec", return_value=object()):
            os.environ.pop("OPENAI_API_KEY", None)
            with self.assertLogs("jarvis", "INFO") as logs:
                await self.build(values)
            self.assertEqual(self.running()["voice"]["reason"], no_key)
            self.assertEqual(self.running()["talk"], {"role": "talk", "state": "unavailable", "provider": "openai", "model": "typed-model", "reason": no_key})
            self.assertIn(
                "cost meter: the talk model typed-model has no price: its cost is not counted and the hour cap is off",
                [record.getMessage() for record in logs.records],
            )
            os.environ["OPENAI_API_KEY"] = "sentinel-credential-value-0001"
            await self.session.close()
            with self.assertLogs("jarvis", "INFO"):
                self.session = await self.sup.build(self.resolved(values))
            self.assertEqual(self.running()["talk"], {"role": "talk", "state": "ready", "provider": "openai", "model": "typed-model"})
            self.assertEqual(self.running()["voice"]["state"], "ready")
        self.assertNotIn("apple-speech", config_from(self.start, self.resolved(values)).live_prices)  # the hour cap is off

    async def test_the_approval_warning_and_the_protected_helper_folder(self) -> None:
        with self.assertLogs("jarvis", "INFO"):
            await self.build()
        config = config_from(self.start, self.resolved())
        with self.assertLogs("jarvis", "WARNING") as logs:
            sup._warn_approvals(dataclasses.replace(config, permission_mode="auto"))
        self.assertEqual([record.getMessage() for record in logs.records], [
            "Auto mode lets the local talk model act without asking, including on misheard requests",
        ])
        # A legacy approval flag selects Safe mode unless a mode was supplied explicitly.
        config = dataclasses.replace(config, permission_mode="safe")
        site = self.top / "site"
        site.mkdir()
        cases = (
            ("write", dataclasses.replace(config, write_roots=(site,), write_approval="session")),
            ("control", dataclasses.replace(config, allow_control=True, control_approval="never")),
        )
        for access, changed in cases:
            approval = changed.write_approval if access == "write" else changed.control_approval
            with self.subTest(access=access), self.assertLogs("jarvis", "WARNING") as logs:
                sup._warn_approvals(changed)
            self.assertEqual([record.getMessage() for record in logs.records], [
                f"the talk model runs on this Mac and {access} jobs start without your click (--{access}-approval {approval}): a small "
                "model can start jobs you did not ask for",
            ])
        with self.assertNoLogs("jarvis", "WARNING"):
            sup._warn_approvals(dataclasses.replace(cases[0][1], talk_provider="openai", talk_model="gpt-6-luna"))
        protected = sup.protected_folders(config)
        self.assertEqual(protected[-1], self.helper.parent)
        with self.assertRaises(ValueError):
            WritePolicy([self.helper.parent], self.home, protected=protected)


class ServerFoundLaterTest(LocalCase):
    async def test_a_server_that_answers_late_is_found_by_the_next_probe(self) -> None:
        self.server.delay(1.0, path="/v1/models")
        quick = functools.partial(local_server.probe, timeout_s=0.3)
        self.enterContext(mock.patch.object(local_server, "probe", quick))
        self.enterContext(mock.patch.object(sup, "REPROBE_INTERVAL_S", 0.05))
        with self.assertLogs("jarvis", "INFO") as logs:
            await self.build()
            running = self.running()
            self.assertEqual(running["vision"], {
                "role": "vision", "state": "ready", "provider": "local", "model": "qwen3-vl:4b-instruct",
                "reason": f"no local server answered at {self.where()} when Jarvis started; each call checks again",
            })
            self.assertEqual(running["talk"]["state"], "ready")
            await until(lambda: self.sup.message()["catalog"]["local"]["server"]["reachable"], timeout=5.0)
        lines = [record.getMessage() for record in logs.records]
        self.assertIn(f"no local server answers at {self.where()}: start Ollama or LM Studio if a role is On this Mac", lines)
        self.assertIn(f"local server at {self.where()} answers now: Ollama 0.13.5, 4 models", lines)
        task = self.sup._reprobe_task
        self.assertTrue(task is not None and task.done())  # it stopped once the server answered


class LMStudioTest(LocalCase):
    server_kind = "lmstudio"

    async def test_jarvis_says_it_cannot_tell_where_the_model_runs(self) -> None:
        with self.assertLogs("jarvis", "INFO"):
            await self.build()
        reason = f"Jarvis cannot tell whether the server at {self.where()} runs this model on this Mac"
        running = self.running()
        for role in ("vision", "worker", "summary", "talk"):
            with self.subTest(role=role):
                self.assertEqual((running[role]["state"], running[role]["reason"]), ("ready", reason))
        lines = self.sup.message()["egress"]["lines"]
        self.assertEqual(lines[0], f"Jarvis connects only to programs on this Mac: {self.where()} (LM Studio); and it runs the speech helper {self.helper}.")
        self.assertNotIn("OLLAMA_NO_CLOUD", json.dumps(lines))


class NotOnThisMacTest(LocalCase):
    async def test_without_a_role_on_this_mac_nothing_is_probed_or_listed(self) -> None:
        values = settings.normalize(settings.default_values(self.home))
        values["access"]["read_roots"] = [str(self.docs)]
        with self.assertLogs("jarvis", "INFO") as logs:
            await self.build(values, start=dataclasses.replace(self.start, fake=True))
        self.assertEqual(self.running()["talk"], {"role": "talk", "state": "off", "reason": "used only when the voice is On this Mac"})
        self.assertEqual(self.server.requests, [])
        self.assertFalse((self.say.parent / "fake_say.log").exists())  # say -v ? did not run
        self.assertFalse([record for record in logs.records if "local server" in record.getMessage()])
        server = self.sup.message()["catalog"]["local"]["server"]
        self.assertEqual((server["reachable"], server["reason"]), (False, sup.NOT_PROBED))
        self.assertFalse(self.sup.message()["egress"]["nothing_leaves"])
