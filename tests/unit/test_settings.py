"""settings.json and the settings of the screen: defaults, the file's checks, start flags over the file, the
checks of every field, and the lines a widening change must be confirmed with."""

import contextlib
import copy
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from jarvis import __main__ as cli
from jarvis import settings
from jarvis.config import config_from, parse_start, resolve_start
from jarvis.lifecycle.cost import LIVE_PRICES
from jarvis.providers import catalog
from jarvis.worker import approval
from jarvis.settings import FieldError, Resolved, SettingsFileError, StartOptions

SENTINEL = "sentinel-credential-value-0001"
KEY_LIKE = "A" * 40  # a run of 32 or more letters and digits looks like a key
# Text that starts like a provider key (built from the module's own list, so no key-shaped literal is here).
PREFIXED = [f"{prefix}{SENTINEL}" for prefix in settings._KEY_PREFIXES]


class Folders(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(os.path.realpath(tmp.name))
        self.home = self.top / "home"
        self.docs = self.top / "docs"
        self.site = self.top / "site"
        self.state = self.top / "state"
        for folder in (self.home, self.docs, self.site):
            folder.mkdir()

    def start(self, **options: Any) -> StartOptions:
        fields: dict[str, Any] = {
            "home": self.home, "state_dir": self.state, "audit_dir": self.state / "audit", "web_root": self.top, "port": 0,
            "client_grace_s": 60.0, "live_prices": LIVE_PRICES, "fake": False, "fake_script": None, "tool_paths": (),
        }
        return StartOptions(**{**fields, **options})

    def values(self) -> dict[str, Any]:
        values = settings.default_values(self.home)
        values["access"]["read_roots"] = [str(self.docs)]
        return values

    def errors(self, values: Any, **options: Any) -> list[FieldError]:
        return settings.validate(values, self.start(**options))[0]

    def error_of(self, values: Any, field: str) -> str:
        found = [error.message for error in self.errors(values) if error.field == field]
        self.assertEqual(len(found), 1, f"one error at {field}: {self.errors(values)}")
        return found[0]


class DefaultsTest(Folders):
    def test_defaults(self) -> None:
        values = settings.default_values(self.home)
        self.assertEqual(values, {
            "roles": {
                "voice": {"provider": "openai", "model": "gpt-realtime-2.1", "voice": "marin"},
                "vision": {"provider": "anthropic", "model": "claude-haiku-5-5"},
                "worker": {"provider": "anthropic", "model": "claude-sonnet-5-5"},
                "control": {"provider": "anthropic", "model": "claude-sonnet-5-5"},
                "summary": {"provider": "anthropic", "model": "claude-haiku-5-5"},
            },
            "language": "en-US",
            "access": {
                "read_roots": [str(self.home)], "write_roots": [], "worker_network": False, "control": False,
                "control_mode": "dry-run", "control_allow_apps": [],
            },
            "limits": {"cap_hour_usd": 3.0, "cap_day_usd": 10.0, "standby_after_s": 90.0, "wake_on_voice": True, "memory": True},
        })
        self.assertEqual(settings.validate(values, self.start()), ([], []))

    def test_short_and_display_paths(self) -> None:
        long = "/" + "a" * 4095
        self.assertEqual(len(settings.short_path(long)), 120)
        self.assertTrue(settings.short_path(long).startswith("…"))
        self.assertEqual(settings.short_path("/short"), "/short")
        self.assertEqual(settings.display_path(Path.home() / ".jarvis" / "settings.json"), "~/.jarvis/settings.json")

    def test_key_shaped_text(self) -> None:
        self.assertEqual(len(PREFIXED), 4)
        for text in (*PREFIXED, KEY_LIKE, f"model-{KEY_LIKE}"):
            with self.subTest(text=text):
                self.assertTrue(settings.looks_like_key(text))
        for text in ("gpt-6.2-sol", "anthropic/claude-sonnet-5.5", "en-US", "com.apple.Terminal", f"/Users/you/{KEY_LIKE}", f"~/{KEY_LIKE}", SENTINEL):
            with self.subTest(text=text):
                self.assertFalse(settings.looks_like_key(text))


class FileTest(Folders):
    def path(self) -> Path:
        return self.state / settings.SETTINGS_FILE

    def test_round_trip_with_private_modes(self) -> None:
        values = self.values()
        sha = settings.save_file(self.state, values, 3)
        self.assertEqual(stat.S_IMODE(os.stat(self.path()).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.state).st_mode), 0o700)
        self.assertEqual(os.listdir(self.state), [settings.SETTINGS_FILE])  # no temporary file left
        self.assertEqual(settings.load_file(self.state), (values, 3, sha))
        self.assertEqual(settings.file_sha(self.state), sha)
        self.assertEqual(json.loads(self.path().read_text())["version"], 1)

    def test_no_file(self) -> None:
        self.assertEqual(settings.load_file(self.state), (None, 0, None))
        self.assertIsNone(settings.file_sha(self.state))

    def refusal(self) -> str:
        with self.assertRaises(SettingsFileError) as raised:
            settings.load_file(self.state)
        return str(raised.exception)

    def test_each_refusal_names_the_reason(self) -> None:
        settings.save_file(self.state, self.values(), 1)
        os.chmod(self.path(), 0o622)
        self.assertIn("is invalid: it is writable by other users. Fix it, or delete the file", self.refusal())
        os.chmod(self.path(), 0o600)
        with mock.patch.object(settings.os, "getuid", return_value=os.getuid() + 1):
            self.assertIn("it belongs to another user", self.refusal())
        os.chmod(self.state, 0o777)
        self.assertIn(f"the folder {self.state} is writable by other users", self.refusal())
        os.chmod(self.state, 0o700)
        self.path().write_bytes(b" " * (settings.MAX_FILE_BYTES + 1))
        self.assertIn("it is larger than 64 KiB", self.refusal())
        self.path().unlink()
        self.path().mkdir()
        self.assertIn("it is not a regular file", self.refusal())

    def test_a_symbolic_link_is_refused(self) -> None:
        real = self.top / "elsewhere.json"
        real.write_text("{}")
        self.state.mkdir()
        self.path().symlink_to(real)
        self.assertIn("it is a symbolic link", self.refusal())

    def test_the_document_itself(self) -> None:
        self.state.mkdir(mode=0o700)
        cases = {
            b"{not json": "it is not valid JSON (line 1, column 2)",
            b"[]": "it must hold one JSON object",
            b'{"version": 2, "revision": 0, "values": {}}': "version: must be 1",
            b'{"version": 1, "revision": -1, "values": {}}': "revision: must be a whole number of at least 0",
            b'{"version": 1, "revision": 0}': "values: this field is missing",
            b'{"version": 1, "revision": 0, "values": {}, "extra": 1}': "extra: unknown field",
        }
        for data, reason in cases.items():
            with self.subTest(reason=reason):
                self.path().write_bytes(data)
                os.chmod(self.path(), 0o600)
                self.assertIn(f"is invalid: {reason}.", self.refusal())


class ValidateTest(Folders):
    def test_structure_errors_name_the_field(self) -> None:
        values = self.values()
        values["roles"]["vision"]["extra"] = 1
        del values["roles"]["summary"]["model"]
        values["access"]["read_roots"] = [str(self.docs)] * 33
        values["access"]["worker_network"] = "yes"
        values["limits"]["cap_hour_usd"] = "3"
        self.assertEqual({(e.field, e.message) for e in self.errors(values)}, {
            ("roles.vision.extra", "unknown field"),
            ("roles.summary.model", "this field is missing"),
            ("access.read_roots", "must have at most 32 entries"),
            ("access.worker_network", "must be true or false"),
            ("limits.cap_hour_usd", "must be a number from 0 to 1000"),
        })
        values = self.values()
        del values["limits"]["memory"]
        self.assertEqual([(e.field, e.message) for e in self.errors(values)], [("limits.memory", "this field is missing")])
        self.assertEqual([e.field for e in self.errors([])], [""])
        self.assertEqual([e.field for e in self.errors({**self.values(), KEY_LIKE: 1})], ["(unnamed)"])

    def test_text_shapes_and_key_shaped_text(self) -> None:
        for field, text in (
            ("roles.worker.model", "has space"), ("roles.voice.voice", "a/b"), ("language", "english"), ("language", "e"),
        ):
            with self.subTest(field=field, text=text):
                values = self.values()
                settings.set_field(values, field, text)
                self.assertIn("is not a", self.error_of(values, field))
        for field, env in (
            ("roles.worker.model", "ANTHROPIC_API_KEY"), ("roles.voice.model", "OPENAI_API_KEY"),
            ("roles.voice.voice", "OPENAI_API_KEY"), ("language", "the key's environment variable"),
        ):
            for text in (PREFIXED[0], KEY_LIKE):
                with self.subTest(field=field, text=text):
                    values = self.values()
                    settings.set_field(values, field, text)
                    message = self.error_of(values, field)
                    self.assertEqual(message, settings.KEY_MESSAGE.format(env=env))
                    self.assertNotIn(SENTINEL, message)
                    self.assertNotIn(KEY_LIKE, message)
        values = self.values()
        values["access"]["read_roots"] = [PREFIXED[2]]
        values["access"]["control"] = True
        values["access"]["control_allow_apps"] = [KEY_LIKE]
        for error in self.errors(values):
            self.assertNotIn(SENTINEL, error.message)
            self.assertNotIn(KEY_LIKE, error.message)
            self.assertEqual(error.message, settings.key_message())

    def test_models_and_voices_of_another_provider(self) -> None:
        cases = {
            ("worker", "openrouter", "gpt-6.2-sol"): "gpt-6.2-sol is an OpenAI model; choose an OpenRouter model",
            ("worker", "openai", "openai/gpt-6.2-sol"): "openai/gpt-6.2-sol is an OpenRouter model; choose an OpenAI model",
            ("vision", "gemini", "claude-haiku-5-5"): "claude-haiku-5-5 is an Anthropic model; choose a Google model",
            ("voice", "openai", "grok-voice-3.0"): "grok-voice-3.0 is an xAI model; choose an OpenAI model",
        }
        for (role, provider, model), message in cases.items():
            with self.subTest(role=role, model=model):
                values = self.values()
                values["roles"][role].update(provider=provider, model=model)
                if role == "voice":
                    values["roles"]["voice"]["voice"] = "marin"
                self.assertEqual(self.error_of(values, f"roles.{role}.model"), message)
        values = self.values()
        values["roles"]["voice"] = {"provider": "gemini", "model": "gemini-live-1", "voice": "marin"}
        self.assertEqual(self.error_of(values, "roles.voice.voice"), "marin is an OpenAI voice; choose a Google voice")
        values["roles"]["voice"]["voice"] = "my-own-voice"  # other free text passes
        values["roles"]["worker"] = {"provider": "openrouter", "model": "someone/typed-model:nitro"}
        self.assertEqual(self.errors(values), [])

    def test_the_gemini_voice_needs_a_known_model_on_its_platform(self) -> None:
        values = self.values()
        values["roles"]["voice"] = {"provider": "gemini", "model": "gemini-typed", "voice": "Zephyr"}
        self.assertIn("gemini-typed", self.error_of(values, "roles.voice.model"))
        values["roles"]["voice"]["model"] = "gemini-live-1"
        self.assertEqual(self.errors(values), [])
        self.assertEqual([e.field for e in self.errors(values, gemini_platform="vertex")], ["roles.voice.model"])

    def test_providers_per_role(self) -> None:
        values = self.values()
        values["roles"]["voice"]["provider"] = "openrouter"
        self.assertEqual(self.error_of(values, "roles.voice.provider"), "must be one of openai, gemini, xai")
        for role in catalog.CHAT_ROLES:
            if role == "control":
                continue
            values = self.values()
            values["roles"][role] = {"provider": "openrouter", "model": catalog.default_model(role, "openrouter")}
            with self.subTest(role=role):
                self.assertEqual(self.errors(values), [])
        values = self.values()
        values["roles"]["control"] = {"provider": "xai", "model": "grok-4.7"}
        self.assertEqual(self.error_of(values, "roles.control.provider"), catalog.UNAVAILABLE[("control", "xai")])

    def test_access_rules(self) -> None:
        values = self.values()
        values["access"]["write_roots"] = [str(self.state / "inside")]
        (self.state / "inside").mkdir(parents=True)
        self.assertIn("which holds Jarvis's own code or state", self.error_of(values, "access.write_roots[0]"))
        values = self.values()
        values["access"]["read_roots"] = [str(self.docs), str(self.top / "gone")]
        self.assertEqual(self.error_of(values, "access.read_roots[1]"), f"{self.top / 'gone'} does not exist")
        self.assertEqual(settings.validate(values, self.start(), kept_missing=frozenset({str(self.top / "gone")})), ([], ["access.read_roots[1]"]))
        values = self.values()
        values["access"]["control_mode"] = "drive"
        self.assertEqual(self.error_of(values, "access.control_mode"), "drive needs control jobs to be allowed")
        values = self.values()
        values["access"]["worker_network"] = True
        self.assertIn("only with a folder Jarvis may change", self.error_of(values, "access.worker_network"))
        values = self.values()
        self.assertIn("--tool-path", [e.message for e in self.errors(values, tool_paths=(self.top,)) if e.field == "access.write_roots"][0])
        values["access"]["control"] = True
        values["access"]["control_allow_apps"] = ["com.example.app", "com.apple.Terminal", "com.apple.Terminal"]
        self.assertEqual(self.error_of(values, "access.control_allow_apps[0]"), "com.example.app is not on the control deny list")
        self.assertEqual(self.error_of(values, "access.control_allow_apps[2]"), "com.apple.Terminal is listed twice")
        values = self.values()
        values["access"]["write_roots"] = [str(self.site), str(self.site / "sub")]
        (self.site / "sub").mkdir()
        self.assertIn("must not overlap the write root", self.error_of(values, "access.write_roots[1]"))
        values["access"]["read_roots"] = ["relative/path"]
        self.assertEqual(self.error_of(values, "access.read_roots[0]"), "relative/path is not an absolute path")

    def test_background_is_a_control_mode_of_the_settings(self) -> None:
        values = self.values()
        values["access"].update(control=True, control_mode="background")
        self.assertEqual(self.errors(values), [])
        self.assertIn(". Control jobs from settings.json: background; ", settings.access_line(("settings.json", "settings.json"), values["access"]))
        values["access"]["control"] = False
        self.assertEqual(self.error_of(values, "access.control_mode"), "background needs control jobs to be allowed")
        values["access"]["control_mode"] = "wet-run"
        self.assertEqual(self.error_of(values, "access.control_mode"), "must be one of dry-run, background, drive")

    def test_the_approval_start_flags_need_the_access_they_belong_to(self) -> None:
        values = self.values()
        self.assertEqual(
            [(e.field, e.message) for e in self.errors(values, write_approval="session", control_approval="never")],
            [
                ("access.write_roots", "needs a folder Jarvis may change: Jarvis was started with --write-approval session"),
                ("access.control", "control jobs must be allowed: Jarvis was started with --control-approval never"),
            ],
        )
        values["access"].update(write_roots=[str(self.site)], control=True)
        self.assertEqual(self.errors(values, write_approval="session", control_approval="never"), [])
        # Two flags that need a write folder: one message names both.
        self.assertEqual(
            [(e.field, e.message) for e in self.errors(self.values(), tool_paths=(self.top,), write_approval="never")],
            [("access.write_roots", "needs a folder Jarvis may change: Jarvis was started with --tool-path and --write-approval never")],
        )
        # settings.json is checked apart from this start: the flags apply to the values in force only.
        self.assertEqual(settings.validate(self.values(), self.start(write_approval="never"), stored=True), ([], []))

    def test_the_control_approval_start_flag_refuses_the_modes_it_does_not_fit(self) -> None:
        cases = [
            ("session", "dry-run", None), ("session", "background", None), ("never", "dry-run", None),
            ("session", "drive", approval.DRIVE_ALWAYS_ASKS), ("never", "drive", approval.DRIVE_ALWAYS_ASKS),
            ("never", "background", approval.NEVER_ONLY_DRY_RUN),
        ]
        for setting, mode, refusal in cases:
            with self.subTest(setting=setting, mode=mode):
                values = self.values()
                values["access"].update(control=True, control_mode=mode)
                errors = [(e.field, e.message) for e in self.errors(values, control_approval=setting)]
                expected = [] if refusal is None else [
                    ("access.control_mode", f"{refusal}; Jarvis was started with --control-approval {setting}"),
                ]
                self.assertEqual(errors, expected)

    def test_caps_out_of_range(self) -> None:
        for key, bad in (("cap_hour_usd", 1000.5), ("cap_day_usd", -1), ("standby_after_s", float("inf")), ("cap_hour_usd", True)):
            with self.subTest(key=key, bad=bad):
                values = self.values()
                values["limits"][key] = bad
                self.assertIn("must be a number from 0 to", self.error_of(values, f"limits.{key}"))

    def test_messages_of_the_longest_path_stay_within_300_characters(self) -> None:
        longest = str(self.top / ("x" * (4096 - len(str(self.top)) - 1)))
        self.assertEqual(len(longest), 4096)
        for field in ("read_roots", "write_roots"):
            for path in (longest, longest[1:]):  # missing, and not absolute
                with self.subTest(field=field, path=path[:2]):
                    values = self.values()
                    values["access"][field] = [path]
                    errors = self.errors(values)
                    self.assertTrue(errors)
                    for error in errors:
                        self.assertLessEqual(len(error.message), 300)
        widened = self.values()
        widened["access"]["write_roots"] = [longest]
        for line in settings.widening_lines(self.values(), widened):
            self.assertLessEqual(len(line), 300)
        self.assertEqual(settings.cap_message("x" * 400)[-1], "…")
        self.assertEqual(len(settings.cap_message("x" * 400)), 300)


class WideningTest(Folders):
    def test_nothing_to_confirm_for_narrowing(self) -> None:
        wide = self.values()
        wide["access"].update(write_roots=[str(self.site)], worker_network=True, control=True, control_mode="drive")
        narrow = self.values()
        narrow["limits"]["cap_hour_usd"] = 1.0
        self.assertEqual(settings.widening_lines(wide, narrow), [])

    def test_each_widening(self) -> None:
        old = self.values()
        new = copy.deepcopy(old)
        new["access"].update(
            write_roots=[str(self.site)], read_roots=[str(self.docs), str(self.home)], worker_network=True, control=True,
            control_mode="drive", control_allow_apps=["com.apple.Terminal"],
        )
        new["roles"]["worker"] = {"provider": "openai", "model": "gpt-6.2-sol"}
        new["roles"]["vision"] = {"provider": "gemini", "model": "gemini-4-hydrogen"}
        new["roles"]["summary"] = {"provider": "xai", "model": "grok-4.7"}
        new["limits"].update(cap_hour_usd=0.0, cap_day_usd=20.0)
        self.assertEqual(settings.widening_lines(old, new), [
            f"Jarvis can change files and run commands in {self.site} after you click Allow.",
            f"Jarvis can read files in {self.home}. What it reads goes to OpenAI.",
            "Files Jarvis reads in jobs now go to OpenAI instead of Anthropic.",
            "Images of a shared window that you ask about now go to Google instead of Anthropic.",
            "Conversation summaries now go to xAI instead of Anthropic.",
            "Commands that Jarvis runs can use the internet.",
            "Jarvis can see your whole screen and use the mouse and keyboard of this Mac during a control job. Screenshots go to Anthropic.",
            "Control jobs can use Terminal (com.apple.Terminal).",
            "The spending cap per hour goes from $3.00 to no limit.",
            "The spending cap per day goes from $10.00 to $20.00.",
        ])

    def test_control_lines(self) -> None:
        old = self.values()
        dry = copy.deepcopy(old)
        dry["access"]["control"] = True
        self.assertEqual(settings.widening_lines(old, dry), ["Jarvis can see your whole screen during a control job. Screenshots go to Anthropic."])
        drive = copy.deepcopy(dry)
        drive["access"]["control_mode"] = "drive"
        drive["roles"]["control"] = {"provider": "gemini", "model": "gemini-4-hydrogen"}
        self.assertEqual(settings.widening_lines(dry, drive), [
            "Control jobs will really click and type, not only show what they would do.",
            "Screenshots of control jobs now go to Google instead of Anthropic.",
        ])
        memory_off = copy.deepcopy(old)
        memory_off["limits"]["memory"] = False
        moved = copy.deepcopy(memory_off)
        moved["roles"]["summary"] = {"provider": "openai", "model": "my-model"}
        self.assertEqual(settings.widening_lines(memory_off, moved), [])  # summaries are off

    def test_background_lines_and_the_order_of_reach(self) -> None:
        old = self.values()
        background = copy.deepcopy(old)
        background["access"].update(control=True, control_mode="background")
        self.assertEqual(settings.widening_lines(old, background), [
            (
                "Jarvis can see the window of one app and click and type in that app with its own cursor during a "
                "control job. Screenshots go to Anthropic."
            ),
        ])
        dry = copy.deepcopy(background)
        dry["access"]["control_mode"] = "dry-run"
        drive = copy.deepcopy(background)
        drive["access"]["control_mode"] = "drive"
        self.assertEqual(settings.widening_lines(dry, background), [
            "Control jobs will really click and type in one app with Jarvis's own cursor, not only show what they would do.",
        ])
        self.assertEqual(settings.widening_lines(background, drive), [
            "Control jobs will use the mouse and keyboard of this Mac in any app, not only one app with Jarvis's own cursor.",
        ])
        # Less reach is a narrowing.
        self.assertEqual(settings.widening_lines(drive, background), [])
        self.assertEqual(settings.widening_lines(background, dry), [])

    def test_a_new_write_folder_says_how_its_jobs_are_approved(self) -> None:
        old = self.values()
        new = copy.deepcopy(old)
        new["access"]["write_roots"] = [str(self.site)]
        self.assertEqual(settings.widening_lines(old, new, write_approval="session"), [
            f"Jarvis can change files and run commands in {self.site} after you click Allow, once for this session if you choose.",
        ])
        self.assertEqual(settings.widening_lines(old, new, write_approval="never"), [
            f"Jarvis can change files and run commands in {self.site} without asking you (it was started with --write-approval never).",
        ])

    def test_control_lines_say_how_control_jobs_are_approved(self) -> None:
        old = self.values()
        dry = copy.deepcopy(old)
        dry["access"]["control"] = True
        background = copy.deepcopy(dry)
        background["access"]["control_mode"] = "background"
        screen = "Jarvis can see your whole screen during a control job. Screenshots go to Anthropic."
        self.assertEqual(settings.widening_lines(old, dry, control_approval="never"), [
            screen, "Dry-run control jobs start without asking you (it was started with --control-approval never).",
        ])
        self.assertEqual(settings.widening_lines(old, dry, control_approval="session"), [
            screen,
            "After you click Allow for this session once, later dry-run control jobs start without asking you "
            "(it was started with --control-approval session).",
        ])
        self.assertEqual(settings.widening_lines(dry, background, control_approval="session"), [
            "Control jobs will really click and type in one app with Jarvis's own cursor, not only show what they would do.",
            "After you click Allow for this session in an app, later control jobs in that app start without asking you "
            "(it was started with --control-approval session).",
        ])
        self.assertEqual(settings.widening_lines(old, dry, control_approval="each"), [screen])
        # Control already on in the same mode: nothing widens, so nothing is said about approvals.
        self.assertEqual(settings.widening_lines(background, background, control_approval="session"), [])
        self.assertEqual(settings.widening_lines(background, dry, control_approval="session"), [])

    def test_models_that_leave_the_caps(self) -> None:
        old = self.values()
        new = copy.deepcopy(old)
        new["roles"]["voice"] = {"provider": "gemini", "model": "gemini-4-live", "voice": "Zephyr"}
        new["roles"]["worker"] = {"provider": "anthropic", "model": "claude-typed-1"}
        new["roles"]["control"] = {"provider": "anthropic", "model": "claude-typed-1"}  # control is off: no line
        self.assertEqual(settings.widening_lines(old, new), [
            "What you say, and the window or camera images the voice takes, now go to Google instead of OpenAI.",
            "The hourly spending cap is off while the voice model gemini-4-live has no price.",
            "Calls to claude-typed-1 (Jobs (read and write files)) are not counted in the spending caps.",
        ])
        no_cap = copy.deepcopy(new)
        no_cap["limits"]["cap_hour_usd"] = 0.0
        self.assertNotIn("The hourly spending cap is off while the voice model gemini-4-live has no price.", settings.widening_lines(old, no_cap))

    def test_a_new_voice_company_and_memory_turned_on(self) -> None:
        old = self.values()
        new = copy.deepcopy(old)
        new["roles"]["voice"] = {"provider": "xai", "model": "grok-voice-3.0", "voice": "eve"}
        self.assertEqual(settings.widening_lines(old, new), [
            "What you say, and the window or camera images the voice takes, now go to xAI instead of OpenAI.",
        ])
        same_company = copy.deepcopy(old)
        same_company["roles"]["voice"] = {"provider": "openai", "model": "gpt-realtime-2.1-mini", "voice": "cedar"}
        self.assertEqual(settings.widening_lines(old, same_company), [])
        memory_off = copy.deepcopy(old)
        memory_off["limits"]["memory"] = False
        self.assertEqual(settings.widening_lines(old, memory_off), [])
        memory_on = copy.deepcopy(old)
        self.assertEqual(settings.widening_lines(memory_off, memory_on), ["Conversation summaries go to Anthropic."])
        # Turned on with a new summary company: one line naming where the summaries go.
        memory_on["roles"]["summary"] = {"provider": "openrouter", "model": "anthropic/claude-haiku-5.5"}
        self.assertEqual(settings.widening_lines(memory_off, memory_on), [
            "Conversation summaries go to OpenRouter.", catalog.OPENROUTER_PASS_ON,
        ])

    def test_openrouter_is_explained_once_when_data_newly_goes_there(self) -> None:
        old = self.values()
        new = copy.deepcopy(old)
        new["roles"]["worker"] = {"provider": "openrouter", "model": "someone/typed-model"}
        new["roles"]["vision"] = {"provider": "openrouter", "model": "anthropic/claude-haiku-5.5"}
        lines = settings.widening_lines(old, new)
        self.assertEqual(lines, [
            "Files Jarvis reads in jobs now go to OpenRouter instead of Anthropic.",
            "Images of a shared window that you ask about now go to OpenRouter instead of Anthropic.",
            catalog.OPENROUTER_PASS_ON,
        ])  # no "not counted" line: OpenRouter reports the cost of each call
        later = copy.deepcopy(new)
        later["limits"]["cap_day_usd"] = 20.0
        self.assertNotIn(catalog.OPENROUTER_PASS_ON, settings.widening_lines(new, later))


class StartTest(Folders):
    """The flags over settings.json at start."""

    def resolve(self, *flags: str, file: dict[str, Any] | None = None) -> Resolved:
        """The settings in force for these flags, with ``file`` as settings.json (None: no file)."""
        if file is not None:
            settings.save_file(self.state, file, 2)
        else:
            (self.state / settings.SETTINGS_FILE).unlink(missing_ok=True)
        parser, args, start = parse_start(["serve", "--state-dir", str(self.state), *flags])
        values, revision, _ = settings.load_file(start.state_dir)
        return resolve_start(parser, args, start, values, revision)

    def usage_error(self, *flags: str, file: dict[str, Any] | None = None) -> str:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
            self.resolve(*flags, file=file)
        self.assertEqual(caught.exception.code, 2)
        return stderr.getvalue()

    def file(self) -> dict[str, Any]:
        values = settings.default_values(Path.home())
        values["roles"]["voice"] = {"provider": "gemini", "model": "gemini-4-live", "voice": "Kore"}
        values["roles"]["worker"] = {"provider": "openai", "model": "gpt-6.3-astra"}
        values["language"] = "de-DE"
        values["access"].update(
            read_roots=[str(self.docs)], write_roots=[str(self.site)], worker_network=True, control=True, control_mode="drive",
            control_allow_apps=["com.apple.Terminal"],
        )
        values["limits"].update(cap_hour_usd=5.0, memory=False)
        return values

    def test_defaults_without_a_file(self) -> None:
        resolved = self.resolve()
        self.assertEqual(resolved.values, settings.default_values(Path.home()))
        self.assertEqual((resolved.revision, resolved.locks, resolved.missing, resolved.access_source), (0, (), (), ("defaults", "defaults")))

    def test_the_file_over_the_defaults(self) -> None:
        resolved = self.resolve(file=self.file())
        self.assertEqual(resolved.values, self.file())
        self.assertEqual((resolved.revision, resolved.locks, resolved.access_source), (2, (), ("settings.json", "settings.json")))

    def test_each_flag_over_the_file_locks_its_field_with_the_saved_value(self) -> None:
        file = self.file()
        cases = [
            (("--model", "gemini-live-1"), "roles.voice.model", "gemini-live-1", "gemini-4-live"),
            (("--voice", "Zephyr"), "roles.voice.voice", "Zephyr", "Kore"),
            (("--look-provider", "openai"), "roles.vision.provider", "openai", "anthropic"),
            (("--look-model", "claude-opus-5-5"), "roles.vision.model", "claude-opus-5-5", "claude-haiku-5-5"),
            (("--worker-provider", "anthropic"), "roles.worker.provider", "anthropic", "openai"),
            (("--worker-model", "gpt-6.2-sol"), "roles.worker.model", "gpt-6.2-sol", "gpt-6.3-astra"),
            (("--control-provider", "gemini"), "roles.control.provider", "gemini", "anthropic"),
            (("--control-model", "claude-opus-5-5"), "roles.control.model", "claude-opus-5-5", "claude-sonnet-5-5"),
            (("--summary-provider", "openrouter"), "roles.summary.provider", "openrouter", "anthropic"),
            (("--summary-model", "claude-sonnet-5-5"), "roles.summary.model", "claude-sonnet-5-5", "claude-haiku-5-5"),
            (("--language", "fr-FR"), "language", "fr-FR", "de-DE"),
            (("--cap-hour-usd", "7"), "limits.cap_hour_usd", 7.0, 5.0),
            (("--cap-day-usd", "0"), "limits.cap_day_usd", 0.0, 10.0),
            (("--standby-after-s", "0"), "limits.standby_after_s", 0.0, 90.0),
            (("--no-wake-on-voice",), "limits.wake_on_voice", False, True),
            (("--no-memory",), "limits.memory", False, False),
        ]
        for flags, field, value, saved in cases:
            with self.subTest(flags=flags):
                resolved = self.resolve(*flags, file=file)
                self.assertEqual(settings.get_field(resolved.values, field), value)
                self.assertIn({"field": field, "flag": flags[0], "saved": saved}, resolved.locks)
        # A provider flag that changes the provider also takes that provider's default model.
        resolved = self.resolve("--look-provider", "openai", "--worker-provider", "anthropic", file=file)
        self.assertEqual(resolved.values["roles"]["vision"], {"provider": "openai", "model": "gpt-6.1-terra"})
        self.assertEqual(resolved.values["roles"]["worker"], {"provider": "anthropic", "model": "claude-sonnet-5-5"})
        backend = self.resolve("--backend", "openai", file=file)
        self.assertEqual(backend.values["roles"]["voice"], {"provider": "openai", "model": "gpt-realtime-2.1", "voice": "marin"})
        self.assertEqual(backend.locks, ({"field": "roles.voice.provider", "flag": "--backend", "saved": "gemini"},))
        without_file = self.resolve("--look-model", "claude-opus-5-5")
        self.assertEqual(without_file.locks, ({"field": "roles.vision.model", "flag": "--look-model"},))

    def test_openrouter_is_accepted_by_each_chat_flag_and_refused_for_the_voice(self) -> None:
        for flag, role in (("--look-provider", "vision"), ("--worker-provider", "worker"), ("--control-provider", "control"), ("--summary-provider", "summary")):
            with self.subTest(flag=flag):
                resolved = self.resolve(flag, "openrouter")
                self.assertEqual(resolved.values["roles"][role], {"provider": "openrouter", "model": catalog.default_model(role, "openrouter")})
        self.assertIn("invalid choice: 'openrouter'", self.usage_error("--backend", "openrouter"))
        self.assertIn("--control-provider: xAI has no computer-use tool", self.usage_error("--control-provider", "xai"))

    @staticmethod
    def access_locks(resolved: Resolved) -> dict[str, str]:
        return {lock["field"]: lock["flag"] for lock in resolved.locks if lock["field"].startswith("access.")}

    def test_a_control_flag_takes_the_control_group_from_the_flags_and_keeps_the_file_s_folders(self) -> None:
        resolved = self.resolve("--allow-control", file=self.file())
        self.assertEqual(resolved.values["access"], {
            "read_roots": [str(self.docs)], "write_roots": [str(self.site)], "worker_network": True, "control": True,
            "control_mode": "dry-run", "control_allow_apps": [],
        })
        self.assertEqual(resolved.access_source, ("settings.json", "start flags --allow-control"))
        access_locks = [lock for lock in resolved.locks if lock["field"].startswith("access.")]
        self.assertEqual(access_locks, [
            {"field": "access.control", "flag": "--allow-control", "saved": True},
            {"field": "access.control_mode", "flag": "--allow-control", "saved": "drive"},
            {"field": "access.control_allow_apps", "flag": "--allow-control", "saved": ["com.apple.Terminal"]},
        ])
        # The three control choices of a desktop app keep the folders saved in the settings.
        for flags, control, mode, locks in (
            (("--no-control",), False, "dry-run", ("--no-control",) * 3),
            (("--allow-control", "--control-mode", "background"), True, "background", ("--allow-control", "--control-mode", "--allow-control")),
            (("--allow-control", "--control-mode", "drive"), True, "drive", ("--allow-control", "--control-mode", "--allow-control")),
        ):
            with self.subTest(flags=flags):
                chosen = self.resolve(*flags, file=self.file())
                self.assertEqual(chosen.values["access"], {
                    "read_roots": [str(self.docs)], "write_roots": [str(self.site)], "worker_network": True, "control": control,
                    "control_mode": mode, "control_allow_apps": [],
                })
                self.assertEqual(self.access_locks(chosen), {f"access.{key}": flag for key, flag in zip(settings.CONTROL_KEYS, locks)})
        self.assertEqual(
            settings.access_line(resolved.access_source, resolved.values["access"]),
            f"access: folders from settings.json: read {self.docs}; write {self.site}; network on. "
            "Control jobs from start flags --allow-control: dry run; apps none",
        )
        file_access = self.resolve(file=self.file())
        self.assertEqual(
            settings.access_line(file_access.access_source, file_access.values["access"]),
            f"access: folders from settings.json: read {self.docs}; write {self.site}; network on. "
            "Control jobs from settings.json: drive; apps com.apple.Terminal",
        )
        # A folder of the file that no longer exists is still kept as missing.
        self.site.rmdir()
        self.assertEqual(self.resolve("--no-control", file=self.file()).missing, ("access.write_roots[0]",))

    def test_a_folder_flag_takes_the_folder_group_from_the_flags_and_keeps_the_file_s_control_jobs(self) -> None:
        resolved = self.resolve("--read-root", str(self.docs), file=self.file())  # the file allows control jobs in drive mode
        self.assertEqual(resolved.values["access"], {
            "read_roots": [str(self.docs)], "write_roots": [], "worker_network": False, "control": True,
            "control_mode": "drive", "control_allow_apps": ["com.apple.Terminal"],
        })
        access_locks = [lock for lock in resolved.locks if lock["field"].startswith("access.")]
        self.assertEqual(access_locks, [
            {"field": "access.read_roots", "flag": "--read-root", "saved": [str(self.docs)]},
            {"field": "access.write_roots", "flag": "--read-root", "saved": [str(self.site)]},
            {"field": "access.worker_network", "flag": "--read-root", "saved": True},
        ])
        # The start-up line shows that control jobs stay on, from the file.
        self.assertEqual(
            settings.access_line(resolved.access_source, resolved.values["access"]),
            f"access: folders from start flags --read-root: read {self.docs}; write none; network off. "
            "Control jobs from settings.json: drive; apps com.apple.Terminal",
        )
        # Each lock names the flag that sets its field, or the first given flag of its group.
        several = self.resolve("--write-root", str(self.site), "--read-root", str(self.docs), "--no-control", file=self.file())
        self.assertEqual(self.access_locks(several), {
            "access.read_roots": "--read-root", "access.write_roots": "--write-root", "access.worker_network": "--read-root",
            "access.control": "--no-control", "access.control_mode": "--no-control", "access.control_allow_apps": "--no-control",
        })
        self.assertEqual(several.access_source, ("start flags --read-root --write-root", "start flags --no-control"))
        # Without a file the other group comes from the defaults, and from settings.json once Apply wrote it.
        alone = self.resolve("--read-root", str(self.docs))
        self.assertEqual((alone.values["access"]["control"], alone.access_source), (False, ("start flags --read-root", "defaults")))
        self.assertEqual(settings.saved_access_source(alone.access_source), ("start flags --read-root", "settings.json"))
        self.assertEqual(settings.saved_access_source(("defaults", "defaults")), ("settings.json", "settings.json"))

    def test_no_control_turns_control_off_with_a_file_that_allows_it(self) -> None:
        resolved = self.resolve("--no-control", file=self.file())  # the file allows control jobs in drive mode
        self.assertEqual(resolved.values["access"]["control"], False)
        self.assertEqual(resolved.access_source, ("settings.json", "start flags --no-control"))
        self.assertIn({"field": "access.control", "flag": "--no-control", "saved": True}, resolved.locks)
        self.assertIn({"field": "access.control_mode", "flag": "--no-control", "saved": "drive"}, resolved.locks)
        self.assertIn("--no-control and --allow-control cannot be used together", self.usage_error("--no-control", "--allow-control"))

    def test_an_access_error_names_the_flag_that_set_the_field(self) -> None:
        error = self.usage_error("--read-root", str(self.docs), "--allow-control", "--control-mode", "drive", "--control-approval", "session")
        self.assertIn(f"error: --control-mode: {approval.DRIVE_ALWAYS_ASKS}; Jarvis was started with --control-approval session", error)
        # A field that no given flag sets is named after the first given flag of its group, as its lock is.
        error = self.usage_error("--read-root", str(self.docs), "--write-approval", "never")
        self.assertIn("error: --read-root: needs a folder Jarvis may change: Jarvis was started with --write-approval never", error)
        # A folder flag leaves control jobs to the defaults, or to the file, which must fit the start flags.
        error = self.usage_error("--read-root", str(self.docs), "--control-approval", "session")
        self.assertIn("error: access.control: control jobs must be allowed: Jarvis was started with --control-approval session", error)
        error = self.usage_error("--read-root", str(self.docs), "--control-approval", "session", file=self.file())
        self.assertIn("access.control_mode of", error)
        self.assertIn(f"does not fit the start flags: {approval.DRIVE_ALWAYS_ASKS}; Jarvis was started with --control-approval session", error)
        # And a control flag leaves the folders to the file.
        no_write = settings.default_values(Path.home())
        error = self.usage_error("--allow-control", "--write-approval", "never", file=no_write)
        self.assertIn("access.write_roots of", error)
        self.assertIn("does not fit the start flags: needs a folder Jarvis may change: Jarvis was started with --write-approval never", error)
        tools = self.top / "tools"
        tools.mkdir()
        flags = ("--allow-control", "--tool-path", str(tools), "--write-approval", "never")
        with_tools = self.resolve(*flags, file=self.file())
        config = config_from(parse_start(["serve", "--state-dir", str(self.state), *flags])[2], with_tools)
        self.assertEqual((config.write_roots, config.write_approval, config.tool_paths), ((self.site,), "never", (tools,)))

    def test_voice_tuning_flags_lock_the_voice_provider(self) -> None:
        resolved = self.resolve("--gemini-platform", "developer", file=self.file())
        self.assertIn({"field": "roles.voice.provider", "flag": "--gemini-platform", "saved": "gemini"}, resolved.locks)
        self.assertIn("--turn-detection applies only to --backend openai", self.usage_error("--turn-detection", "semantic_vad", file=self.file()))
        self.assertIn("--gemini-platform applies only to --backend gemini", self.usage_error("--gemini-platform", "vertex"))

    def test_a_saved_file_never_conflicts_with_tool_paths_given_with_a_write_root(self) -> None:
        tools = self.top / "tools"
        tools.mkdir()
        flags = ("--write-root", str(self.site), "--tool-path", str(tools))
        # The defaults as Apply saves them under the access lock: no write folder.
        resolved = self.resolve(*flags, file=settings.default_values(Path.home()))
        self.assertEqual(resolved.values["access"]["write_roots"], [str(self.site)])
        # Without an access flag the file's access is in force, and it has no folder for the tools.
        self.assertIn("--tool-path applies only with --write-root", self.usage_error("--tool-path", str(tools), file=settings.default_values(Path.home())))

    def test_a_saved_gemini_voice_of_the_developer_api_and_a_start_on_vertex(self) -> None:
        file = settings.default_values(Path.home())
        file["roles"]["voice"] = {"provider": "gemini", "model": "gemini-live-1", "voice": "Zephyr"}
        resolved = self.resolve("--gemini-platform", "vertex", "--model", "gemini-3.8-live", file=file)
        self.assertEqual(resolved.values["roles"]["voice"]["model"], "gemini-3.8-live")
        error = self.usage_error("--gemini-platform", "vertex", file=file)
        self.assertIn("roles.voice.model of", error)
        self.assertIn("does not fit the start flags: gemini-live-1 is not documented on the vertex platform", error)
        # The file alone is valid: it still starts without the flag.
        self.assertEqual(self.resolve(file=file).values["roles"]["voice"]["model"], "gemini-live-1")

    def test_a_saved_file_that_does_not_fit_an_approval_flag_stops_the_start(self) -> None:
        file = settings.default_values(Path.home())
        file["access"].update(control=True, control_mode="drive")
        error = self.usage_error("--control-approval", "session", file=file)
        self.assertIn("access.control_mode of", error)
        self.assertIn(
            f"does not fit the start flags: {approval.DRIVE_ALWAYS_ASKS}; Jarvis was started with --control-approval session", error,
        )
        file["access"]["control_mode"] = "background"
        self.assertEqual(self.resolve("--control-approval", "session", file=file).values["access"]["control_mode"], "background")

    def test_the_fake_backend_locks_every_voice_field_and_shows_the_saved_voice(self) -> None:
        resolved = self.resolve("--backend", "fake", file=self.file())
        self.assertEqual(resolved.values["roles"]["voice"], self.file()["roles"]["voice"])
        self.assertEqual([lock["field"] for lock in resolved.locks], ["roles.voice.provider", "roles.voice.model", "roles.voice.voice"])
        parser, args, start = parse_start(["serve", "--backend", "fake", "--state-dir", str(self.state)])
        config = config_from(start, resolved)
        self.assertEqual((config.backend, config.model, config.voice), ("fake", "parrot", "none"))

    def test_a_flag_hidden_file_value_is_still_checked(self) -> None:
        file = self.file()
        file["roles"]["vision"]["model"] = "gpt-6.1-terra"  # an OpenAI model under anthropic, hidden by --look-model
        with self.assertRaises(SettingsFileError) as raised:
            self.resolve("--look-model", "claude-opus-5-5", file=file)
        self.assertIn('values.roles.vision.model ("gpt-6.1-terra"): gpt-6.1-terra is an OpenAI model', str(raised.exception))

    def test_a_locked_field_that_fails_is_a_usage_error_naming_its_flag(self) -> None:
        self.assertIn("--look-model: gpt-6.1-terra is an OpenAI model; choose an Anthropic model", self.usage_error("--look-model", "gpt-6.1-terra"))
        self.assertIn("--worker-model: is not a model id", self.usage_error("--worker-model", KEY_LIKE[:10] + " x"))
        self.assertIn("--read-root:", self.usage_error("--read-root", str(self.top / "gone")))

    def test_a_folder_of_the_file_that_no_longer_exists(self) -> None:
        file = self.file()
        gone = self.top / "gone"
        gone.mkdir()
        file["access"]["write_roots"] = [str(self.site), str(gone)]
        settings.save_file(self.state, file, 2)
        gone.rmdir()
        parser, args, start = parse_start(["serve", "--state-dir", str(self.state)])
        values, revision, _ = settings.load_file(self.state)
        resolved = resolve_start(parser, args, start, values, revision)
        self.assertEqual(resolved.missing, ("access.write_roots[1]",))
        self.assertEqual(resolved.values["access"]["write_roots"], [str(self.site), str(gone)])  # kept in the file
        config = config_from(start, resolved)
        self.assertEqual(config.write_roots, (self.site,))  # its access is off
        self.docs.rmdir()  # the only read root
        resolved = resolve_start(parser, args, start, values, revision)
        self.assertEqual(resolved.missing, ("access.read_roots[0]", "access.write_roots[1]"))
        self.assertEqual(config_from(start, resolved).read_roots, ())


class MainTest(Folders):
    def main(self) -> tuple[int, list[str]]:
        with mock.patch.object(cli.logging, "basicConfig"), self.assertLogs("jarvis", "ERROR") as logs:
            code = cli.main(["serve", "--backend", "fake", "--state-dir", str(self.state)])
        return code, logs.output

    def test_an_invalid_file_stops_the_brain_with_one_line_naming_the_entry(self) -> None:
        values = settings.default_values(Path.home())
        values["access"]["write_roots"] = [str(self.site), str(Path.home())]
        settings.save_file(self.state, values, 4)
        code, output = self.main()
        self.assertEqual(code, 1)
        (line,) = output
        self.assertIn(
            f"the brain cannot start: the settings file {settings.display_path(self.state / 'settings.json')} is invalid: "
            f'values.access.write_roots[1] ("{Path.home()}"): the write root {Path.home()} must not be the home folder',
            line,
        )
        self.assertTrue(line.endswith("Fix or remove that entry, or delete the file (Jarvis then starts with the defaults)."))
        self.assertNotIn("Traceback", line)

    def test_a_key_in_the_file_is_never_repeated(self) -> None:
        values = settings.default_values(Path.home())
        values["roles"]["worker"]["model"] = PREFIXED[1]
        settings.save_file(self.state, values, 1)
        code, output = self.main()
        self.assertEqual(code, 1)
        self.assertIn("values.roles.worker.model: This looks like an API key.", output[0])
        self.assertNotIn(SENTINEL, "".join(output))

    def test_a_file_writable_by_others_stops_the_brain(self) -> None:
        settings.save_file(self.state, settings.default_values(Path.home()), 1)
        os.chmod(self.state / "settings.json", 0o666)
        code, output = self.main()
        self.assertEqual(code, 1)
        self.assertIn("it is writable by other users", output[0])


class ValuesForFileTest(Folders):
    def test_a_locked_field_keeps_its_file_value_and_a_role_on_a_locked_provider_is_kept_whole(self) -> None:
        base = self.values()
        new = copy.deepcopy(base)
        new["roles"]["vision"] = {"provider": "openai", "model": "gpt-6-luna"}
        new["roles"]["worker"]["model"] = "claude-opus-5-5"
        new["language"] = "fr-FR"
        locks = [
            {"field": "roles.vision.provider", "flag": "--look-provider", "saved": "anthropic"},
            {"field": "language", "flag": "--language", "saved": "en-US"},
        ]
        saved = settings.values_for_file(new, base, locks)
        self.assertEqual(saved["roles"]["vision"], base["roles"]["vision"])
        self.assertEqual(saved["roles"]["worker"]["model"], "claude-opus-5-5")
        self.assertEqual(saved["language"], "en-US")
        self.assertEqual(settings.validate(saved, self.start()), ([], []))
        self.assertEqual(settings.changed_fields(base, new), ["roles.vision.provider", "roles.vision.model", "roles.worker.model", "language"])


if __name__ == "__main__":
    unittest.main()
