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
from jarvis.live.local_voice import engines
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
        # A saved realtime profile, independent of the first-run hybrid defaults.
        values = settings.default_values(self.home)
        values["roles"]["voice"] = {"provider": "openai", "model": "gpt-realtime-2.1", "voice": "marin"}
        values["roles"]["talk"] = {"provider": "local", "model": "qwen3:4b-instruct-2507"}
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
                "voice": {"provider": "local", "model": "qwen3-asr-0.6b", "voice": "qwen3-tts:Ryan"},
                "vision": {"provider": "anthropic", "model": "claude-haiku-5-5"},
                "worker": {"provider": "anthropic", "model": "claude-sonnet-5-5"},
                "control": {"provider": "anthropic", "model": "claude-sonnet-5-5"},
                "summary": {"provider": "anthropic", "model": "claude-haiku-5-5"},
                "talk": {"provider": "openai", "model": "gpt-6-luna"},
                "decision": {"provider": "openai", "model": "gpt-6-luna"},
            },
            "language": "en-US",
            "access": {
                "read_roots": [str(self.home)], "write_roots": [], "worker_network": False, "control": False,
                "control_mode": "dry-run", "control_allow_apps": [],
            },
            "limits": {
                "cap_hour_usd": 3.0, "cap_day_usd": 10.0, "standby_after_s": 90.0, "wake_on_voice": True, "memory": True,
                "offline": False,
            },
            "local": {
                "server_url": "http://127.0.0.1:11434/v1", "stt_url": "http://127.0.0.1:8178/v1/audio/transcriptions",
                "stt_model": "", "speech_helper": "", "speech_rate": 0,
            },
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
        self.assertEqual(json.loads(self.path().read_text())["version"], 2)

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
            b'{"version": 3, "revision": 0, "values": {}}': "version: must be 1 or 2",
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
        self.assertEqual(self.error_of(values, "roles.voice.provider"), "must be one of openai, gemini, xai, local")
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
            ("session", "drive", None), ("never", "drive", approval.DRIVE_ALWAYS_ASKS),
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
            "What you say, and the window, screen or camera images the voice takes, now go to Google instead of OpenAI.",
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
            "What you say, and the window, screen or camera images the voice takes, now go to xAI instead of OpenAI.",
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

    def test_each_flag_of_this_mac_sets_and_locks_its_field(self) -> None:
        file = self.file()
        file["roles"]["talk"] = {"provider": "openai", "model": "gpt-6.1-terra"}
        helper = self.top / "helper" / "jarvis-speech"
        cases = [
            (("--talk-provider", "local"), "roles.talk.provider", "local", "openai"),
            (("--talk-model", "gpt-6-luna"), "roles.talk.model", "gpt-6-luna", "gpt-6.1-terra"),
            (("--local-url", "http://127.0.0.1:1234/v1"), "local.server_url", "http://127.0.0.1:1234/v1", SERVER),
            (("--stt-url", "http://[::1]:9000/inference"), "local.stt_url", "http://[::1]:9000/inference", "http://127.0.0.1:8178/v1/audio/transcriptions"),
            (("--stt-model", "mlx-community/whisper-turbo"), "local.stt_model", "mlx-community/whisper-turbo", ""),
            (("--speech-helper", str(helper)), "local.speech_helper", str(helper), ""),
            (("--speech-rate", "200"), "local.speech_rate", 200, 0),
        ]
        for flags, field, value, saved in cases:
            with self.subTest(flags=flags):
                resolved = self.resolve(*flags, file=file)
                self.assertEqual(settings.get_field(resolved.values, field), value)
                self.assertIn({"field": field, "flag": flags[0], "saved": saved}, resolved.locks)
        # A provider flag takes that provider's default talk model.
        self.assertEqual(self.resolve("--talk-provider", "local", file=file).values["roles"]["talk"], {"provider": "local", "model": "qwen3:4b-instruct-2507"})
        # The helper is stored absolute, whatever folder Jarvis is started in.
        with contextlib.chdir(self.top):
            relative = self.resolve("--speech-helper", "helper/jarvis-speech")
        self.assertEqual(relative.values["local"]["speech_helper"], str(helper))
        self.assertIn("--speech-rate: must be 0 (the system's rate) or 90 to 360", self.usage_error("--speech-rate", "20"))
        self.assertIn("--talk-provider: In this version the talk model runs on this Mac or on OpenAI only.", self.usage_error("--talk-provider", "xai"))

    def test_the_app_s_voice_flags_lock_nothing(self) -> None:
        flags = ("--backend", "local", "--model", "apple-speech", "--speech-helper", "/x/jarvis-speech", "--no-offline")
        resolved = self.resolve(*flags, "--voice-from-app", "--no-memory", file=self.file())
        self.assertEqual(resolved.values["roles"]["voice"]["provider"], "local")
        self.assertEqual(resolved.values["local"]["speech_helper"], "/x/jarvis-speech")
        self.assertFalse(resolved.values["limits"]["offline"])
        self.assertEqual([lock["field"] for lock in resolved.locks], ["limits.memory"])
        self.assertIn("roles.voice.provider", [lock["field"] for lock in self.resolve(*flags, file=self.file()).locks])

    def test_the_voice_on_this_mac_and_offline_mode_from_the_flags(self) -> None:
        resolved = self.resolve("--backend", "local")
        self.assertEqual(resolved.values["roles"]["voice"], {"provider": "local", "model": "qwen3-asr-0.6b", "voice": "qwen3-tts:Ryan"})
        config = config_from(self.start(), resolved)
        self.assertEqual((config.backend, config.model, config.voice, config.vad_silence_ms), ("local", "qwen3-asr-0.6b", "qwen3-tts:Ryan", None))
        local = ("--backend", "local", *(f for role in ("look", "worker", "control", "summary") for f in (f"--{role}-provider", "local")))
        offline = self.resolve(*local, "--offline", "--vad-silence-ms", "900")
        self.assertTrue(offline.values["limits"]["offline"])
        self.assertIn({"field": "limits.offline", "flag": "--offline"}, offline.locks)
        self.assertIn("offline mode allows only models on this Mac", self.usage_error("--offline"))
        self.assertIn("--vad-silence-ms must be from 200 to 3000", self.usage_error("--backend", "local", "--vad-silence-ms", "100"))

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
        error = self.usage_error("--read-root", str(self.docs), "--allow-control", "--control-mode", "drive", "--control-approval", "never")
        self.assertIn(f"error: --control-mode: {approval.DRIVE_ALWAYS_ASKS}; Jarvis was started with --control-approval never", error)
        # A field that no given flag sets is named after the first given flag of its group, as its lock is.
        error = self.usage_error("--read-root", str(self.docs), "--write-approval", "never")
        self.assertIn("error: --read-root: needs a folder Jarvis may change: Jarvis was started with --write-approval never", error)
        # A folder flag leaves control jobs to the defaults, or to the file, which must fit the start flags.
        error = self.usage_error("--read-root", str(self.docs), "--control-approval", "session")
        self.assertIn("error: access.control: control jobs must be allowed: Jarvis was started with --control-approval session", error)
        error = self.usage_error("--read-root", str(self.docs), "--control-approval", "never", file=self.file())
        self.assertIn("access.control_mode of", error)
        self.assertIn(f"does not fit the start flags: {approval.DRIVE_ALWAYS_ASKS}; Jarvis was started with --control-approval never", error)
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
        error = self.usage_error("--control-approval", "never", file=file)
        self.assertIn("access.control_mode of", error)
        self.assertIn(
            f"does not fit the start flags: {approval.DRIVE_ALWAYS_ASKS}; Jarvis was started with --control-approval never", error,
        )
        self.assertEqual(self.resolve("--control-approval", "session", file=file).values["access"]["control_mode"], "drive")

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



def all_local(values: dict[str, Any]) -> dict[str, Any]:
    """``values`` with every role on this Mac (the voice on whisper-server) and offline mode on."""
    for role in catalog.ROLES:
        values["roles"][role] = {"provider": "local", "model": catalog.default_model(role, "local")}
    values["roles"]["voice"]["voice"] = "default"
    values["limits"]["offline"] = True
    return values


SERVER = "http://127.0.0.1:11434/v1"


class LocalValidateTest(Folders):
    def test_a_version_1_file_gets_the_new_fields_and_keeps_its_revision_and_sha(self) -> None:
        values = self.values()
        old = copy.deepcopy(values)
        del old["roles"]["talk"], old["limits"]["offline"], old["local"]
        self.state.mkdir(mode=0o700)
        data = json.dumps({"version": 1, "revision": 4, "values": old}).encode()
        (self.state / settings.SETTINGS_FILE).write_bytes(data)
        os.chmod(self.state / settings.SETTINGS_FILE, 0o600)
        loaded, revision, sha = settings.load_file(self.state)
        self.assertEqual((loaded, revision, sha), (values, 4, settings.hashlib.sha256(data).hexdigest()))
        self.assertEqual(settings.validate(loaded, self.start()), ([], []))
        for malformed in ([], {"roles": [], "limits": {}}, {"roles": {}, "limits": None}):
            with self.subTest(malformed=malformed):
                self.assertEqual(settings.migrate_v1(malformed), malformed)

    def test_the_talk_role_runs_on_this_mac_or_openai(self) -> None:
        values = self.values()
        values["roles"]["talk"] = {"provider": "anthropic", "model": "claude-haiku-5-5"}
        self.assertEqual(self.error_of(values, "roles.talk.provider"), "In this version the talk model runs on this Mac or on OpenAI only.")
        values["roles"]["talk"] = {"provider": "openai", "model": "gpt-6-luna"}
        self.assertEqual(self.errors(values), [])
        values["roles"]["talk"] = {"provider": "openai", "model": "qwen3:4b-instruct-2507"}
        self.assertEqual(self.error_of(values, "roles.talk.model"), "qwen3:4b-instruct-2507 is a model for this Mac; choose an OpenAI model")
        values["roles"]["talk"] = {"provider": "local", "model": "gpt-6-luna"}
        self.assertEqual(self.error_of(values, "roles.talk.model"), "gpt-6-luna is an OpenAI model; choose a model on this Mac")
        values["roles"]["talk"] = {"provider": "local", "model": f"sk-{SENTINEL}"}
        self.assertNotIn(SENTINEL, self.error_of(values, "roles.talk.model"))

    def test_a_cloud_model_of_ollama_is_refused_for_every_role_on_this_mac(self) -> None:
        for role in catalog.TEXT_ROLES:
            values = self.values()
            values["roles"][role] = {"provider": "local", "model": "gpt-oss:120b-cloud"}
            with self.subTest(role=role):
                self.assertEqual(
                    self.error_of(values, f"roles.{role}.model"),
                    "gpt-oss:120b-cloud is an Ollama cloud model: its prompts go to ollama.com. Choose a model that runs on this Mac.",
                )
        values = self.values()
        values["roles"]["worker"] = {"provider": "local", "model": "my-model-Cloud"}
        self.assertIn("is an Ollama cloud model", self.error_of(values, "roles.worker.model"))
        values["roles"]["worker"] = {"provider": "local", "model": "my-own-model:latest"}
        self.assertEqual(self.errors(values), [])

    def test_the_voice_on_this_mac(self) -> None:
        values = self.values()
        values["roles"]["voice"] = {"provider": "local", "model": "whisper-server", "voice": "Samantha (Enhanced)"}
        self.assertEqual(self.errors(values), [])
        values["roles"]["voice"]["model"] = "whisper-large"
        self.assertEqual(self.error_of(values, "roles.voice.model"), f"must be one of {', '.join(engines.SPEECH_ENGINES)}")
        for voice in ("qwen3-tts:ryan", "kokoro:af_heart"):
            values["roles"]["voice"] = {"provider": "local", "model": "qwen3-asr-0.6b", "voice": voice}
            self.assertEqual(self.errors(values), [])
        values["roles"]["voice"] = {"provider": "local", "model": "apple-speech", "voice": "-x"}
        self.assertEqual(self.error_of(values, "roles.voice.voice"), (
            "is not a voice name of this Mac (it starts with a letter or digit; then letters, digits, spaces and . _ ( ) ' -, at most 64), "
            "or qwen3-tts:<speaker> or kokoro:<voice>"
        ))
        values["roles"]["voice"] = {"provider": "local", "model": "gpt-realtime-2.1", "voice": "default"}
        self.assertEqual(self.error_of(values, "roles.voice.model"), "gpt-realtime-2.1 is an OpenAI model; choose a model on this Mac")
        values["roles"]["voice"] = {"provider": "openai", "model": "whisper-server", "voice": "default"}
        self.assertEqual(self.error_of(values, "roles.voice.model"), "whisper-server is a model for this Mac; choose an OpenAI model")
        self.assertEqual(self.error_of(values, "roles.voice.voice"), "default is a voice of this Mac; choose an OpenAI voice")

    def test_offline_and_the_settings_of_this_mac(self) -> None:
        values = self.values()
        values["limits"]["offline"] = "yes"
        self.assertEqual(self.error_of(values, "limits.offline"), "must be true or false")
        cases = {
            "server_url": [
                ("https://127.0.0.1:11434/v1", "the local address must start with http://"),
                ("http://192.168.1.2:11434/v1", "the local address must be on this Mac (127.0.0.1, ::1 or localhost); 192.168.1.2 is not"),
                ("http://me:pw@127.0.0.1:1/v1", "the local address must not hold a user name, a query or a fragment"),
                ("http://127.0.0.1:1/" + "a" * 300, "must be an address of 1 to 300 characters"),
            ],
            "stt_model": [("not a model!", "must be a model id or an absolute folder path"), (KEY_LIKE, settings.key_message())],
            "speech_helper": [
                ("bin/jarvis-speech", "must be an absolute path of at most 4096 characters"),
                ("~/bin/jarvis-speech", "must be an absolute path of at most 4096 characters"), (3, "must be text"),
            ],
            "speech_rate": [(rate, "must be 0 (the system's rate) or 90 to 360 words per minute") for rate in (89, 361, True, 200.0)],
        }
        for key, rows in cases.items():
            for value, message in rows:
                values = self.values()
                values["local"][key] = value
                with self.subTest(key=key, value=value):
                    self.assertEqual(self.error_of(values, f"local.{key}"), message)
        values = self.values()
        values["local"].update(
            server_url="http://localhost:1234/v1", stt_url="http://[::1]:8178/inference", stt_model="~/models/whisper",
            speech_helper="/Applications/Jarvis.app/Contents/Helpers/jarvis-speech", speech_rate=90,
        )
        self.assertEqual(self.errors(values), [])
        values["local"]["stt_model"] = "mlx-community/whisper-turbo"
        self.assertEqual(self.errors(values), [])
        values["local"]["unknown"] = 1
        self.assertEqual(self.error_of(values, "local.unknown"), "unknown field")

    def test_offline_mode_needs_every_role_on_this_mac_and_no_network(self) -> None:
        values = self.values()
        values["limits"]["offline"] = True
        self.assertEqual([(e.field, e.message) for e in self.errors(values)], [
            ("roles.voice.provider", "offline mode allows only models on this Mac: choose On this Mac"),
        ])
        self.assertEqual([e.field for e in self.errors(values, fake=True)], ["roles.vision.provider"])
        values = all_local(self.values())
        self.assertEqual(self.errors(values), [])
        values["roles"]["talk"] = {"provider": "openai", "model": "gpt-6-luna"}
        self.assertEqual([e.field for e in self.errors(values)], ["roles.talk.provider"])
        values = all_local(self.values())
        values["access"].update(write_roots=[str(self.site)], worker_network=True)
        self.assertEqual(self.error_of(values, "access.worker_network"), "commands may not use the internet in offline mode")

    def test_the_speech_helper_may_not_lie_in_or_hold_a_write_folder(self) -> None:
        refused = "the speech helper may not lie in a folder Jarvis can write: a write job could replace it"
        (self.site / "bin").mkdir()
        values = self.values()
        values["access"]["write_roots"] = [str(self.site)]
        values["local"]["speech_helper"] = str(self.site / "bin" / "jarvis-speech")
        self.assertEqual(self.error_of(values, "local.speech_helper"), refused)
        values["access"]["write_roots"] = [str(self.site / "bin")]
        values["local"]["speech_helper"] = str(self.site / "jarvis-speech")  # its folder holds the write folder
        self.assertEqual(self.error_of(values, "local.speech_helper"), refused)
        values["local"]["speech_helper"] = str(self.docs / "jarvis-speech")
        self.assertEqual(self.errors(values), [])


class LocalWideningTest(Folders):
    def local_voice(self, talk: str = "local") -> dict[str, Any]:
        values = self.values()
        values["roles"]["voice"] = {"provider": "local", "model": "whisper-server", "voice": "default"}
        values["roles"]["talk"] = {"provider": talk, "model": catalog.default_model("talk", talk)}
        return values

    def test_a_move_to_this_mac_narrows(self) -> None:
        old = self.values()
        old["access"]["control"] = True
        new = copy.deepcopy(old)
        for role in catalog.CHAT_ROLES:
            new["roles"][role] = {"provider": "local", "model": catalog.default_model(role, "local")}
        new["roles"]["voice"] = {"provider": "local", "model": "whisper-server", "voice": "default"}
        self.assertEqual(settings.widening_lines(old, new), [])
        # The voice on this Mac with OpenAI's talk model: OpenAI still hears the user, as before.
        self.assertEqual(settings.widening_lines(self.values(), self.local_voice("openai")), [])

    def test_from_the_voice_on_this_mac_to_a_realtime_voice(self) -> None:
        line = "Your voice, and the window, screen or camera images the voice takes, now go to OpenAI."
        self.assertEqual(settings.widening_lines(self.local_voice("openai"), self.values()), [line])
        self.assertEqual(settings.widening_lines(self.local_voice("local"), self.values()), [line])

    def test_a_new_listener_of_the_voice_on_this_mac(self) -> None:
        old = self.values()
        old["roles"]["voice"] = {"provider": "gemini", "model": "gemini-live-1", "voice": "Zephyr"}
        self.assertEqual(settings.widening_lines(old, self.local_voice("openai")), [
            "What you say, what Jarvis remembers about you, and the answers of zoom and jobs now go to OpenAI as text instead of Google.",
        ])
        self.assertEqual(settings.widening_lines(self.local_voice("local"), self.local_voice("openai")), [
            "What you say, what Jarvis remembers about you, and the answers of zoom and jobs now go to OpenAI as text instead of this Mac.",
        ])
        unpriced = self.local_voice("openai")
        unpriced["roles"]["talk"]["model"] = "typed-model"
        # The hour cap counts a local voice by its talk model, so an unpriced one turns the cap off.
        self.assertEqual(settings.widening_lines(self.local_voice("openai"), unpriced), [
            "The hourly spending cap is off while the talk model typed-model has no price.",
            "Calls to typed-model (Talk (answers when the voice is on this Mac)) are not counted in the spending caps.",
        ])
        self.assertEqual(settings.widening_lines(self.local_voice("local"), unpriced)[-2:], [
            "The hourly spending cap is off while the talk model typed-model has no price.",
            "Calls to typed-model (Talk (answers when the voice is on this Mac)) are not counted in the spending caps.",
        ])

    def test_read_folders_and_control_with_models_on_this_mac(self) -> None:
        for talk, read, seen in (
            ("local", "What it reads stays on this Mac.", "Screenshots stay on this Mac."),
            ("openai", "What it reads goes to a model on this Mac; a short summary of each job's result goes to OpenAI.",
             "Screenshots go to a model on this Mac; a short summary of each job's result goes to OpenAI."),
        ):
            old = self.local_voice(talk)
            for role in ("worker", "control", "summary"):
                old["roles"][role] = {"provider": "local", "model": catalog.default_model(role, "local")}
            new = copy.deepcopy(old)
            new["access"].update(read_roots=[str(self.docs), str(self.home)], control=True)
            with self.subTest(talk=talk):
                self.assertEqual(settings.widening_lines(old, new), [
                    f"Jarvis can read files in {self.home}. {read}",
                    f"Jarvis can see your whole screen during a control job. {seen}",
                ])
        old = self.values()
        old["roles"]["worker"] = {"provider": "local", "model": "qwen3:8b"}
        old["limits"]["memory"] = False
        new = copy.deepcopy(old)
        new["access"]["read_roots"] = [str(self.docs), str(self.home)]
        self.assertEqual(settings.widening_lines(old, new), [
            f"Jarvis can read files in {self.home}. What it reads goes to a model on this Mac; a short summary of each job's result goes to OpenAI.",
        ])

    def test_a_cloud_summary_model_still_gets_what_models_on_this_mac_found(self) -> None:
        old = self.local_voice("local")
        for role in ("worker", "control"):
            old["roles"][role] = {"provider": "local", "model": catalog.default_model(role, "local")}
        old["limits"]["memory"] = True
        summary = catalog.PROVIDER_INFO[old["roles"]["summary"]["provider"]].company  # type: ignore[index]
        new = copy.deepcopy(old)
        new["access"].update(read_roots=[str(self.docs), str(self.home)], control=True)
        self.assertEqual(settings.widening_lines(old, new), [
            f"Jarvis can read files in {self.home}. What it reads goes to a model on this Mac; conversation summaries go to {summary}.",
            f"Jarvis can see your whole screen during a control job. Screenshots go to a model on this Mac; conversation summaries go to {summary}.",
        ])

    def test_the_speech_helper_and_offline_mode_going_off(self) -> None:
        old = self.local_voice()
        new = copy.deepcopy(old)
        new["roles"]["voice"]["model"] = "apple-speech"
        new["local"]["speech_helper"] = "/Applications/Jarvis.app/Contents/Helpers/jarvis-speech"
        line = "Jarvis will run /Applications/Jarvis.app/Contents/Helpers/jarvis-speech and give it what you say."
        self.assertEqual(settings.widening_lines(old, new), [line])
        self.assertEqual(settings.widening_lines(new, copy.deepcopy(new)), [])
        moved = copy.deepcopy(new)
        moved["local"]["speech_helper"] = "/Applications/Other.app/jarvis-speech"
        self.assertEqual(settings.widening_lines(new, moved), ["Jarvis will run /Applications/Other.app/jarvis-speech and give it what you say."])
        offline = all_local(self.values())
        online = copy.deepcopy(offline)
        online["limits"]["offline"] = False
        self.assertEqual(settings.widening_lines(offline, online), ["Offline mode goes off: Jarvis may connect to services outside this Mac again."])
        self.assertEqual(settings.widening_lines(online, offline), [])


def status(kind: str | None, url: str = SERVER) -> settings.ServerStatus:
    return settings.ServerStatus(url, kind is not None, kind, None, (), (), None, 1.0)


class EgressTest(Folders):
    def test_a_realtime_voice_and_cloud_roles(self) -> None:
        values = self.values()
        values["access"]["control"] = True
        values["roles"]["control"] = {"provider": "openai", "model": "gpt-6.1-terra"}
        self.assertEqual(settings.egress(values, fake=False, server=None), {"offline": False, "nothing_leaves": False, "lines": [
            "What you say, what Jarvis remembers about you, the answers of zoom and jobs, the window, screen or camera images you "
            "share, the last screenshot of each control job, and the screenshots you ask Jarvis to take go to OpenAI.",
            settings.SHARED_SCREEN_LEAVES_OUT,
            "Images you ask Jarvis to look at closely go to Anthropic, the last control job's screenshot among them.",
            "Files Jarvis reads in jobs go to Anthropic.",
            "Screenshots of control jobs go to OpenAI.",
            "Conversation summaries go to Anthropic.",
        ]})

    def test_background_mode_takes_no_screenshots_on_request(self) -> None:
        values = self.values()
        values["access"].update(control=True, control_mode="background")
        self.assertEqual(settings.egress(values, fake=False, server=None)["lines"][0], (
            "What you say, what Jarvis remembers about you, the answers of zoom and jobs, the window, screen or camera images you "
            "share, and the last screenshot of each control job go to OpenAI."
        ))

    def test_the_voice_on_this_mac_with_a_cloud_talk_model(self) -> None:
        values = all_local(self.values())
        values["limits"]["offline"] = False
        values["roles"]["talk"] = {"provider": "openai", "model": "gpt-6-luna"}
        values["access"].update(write_roots=[str(self.site)], worker_network=True)
        self.assertEqual(settings.egress(values, fake=False, server=status("ollama")), {"offline": False, "nothing_leaves": False, "lines": [
            "What you say, what Jarvis remembers about you, and the answers of zoom and jobs go to OpenAI as text; your voice stays on this Mac.",
            "Commands of write jobs can use the internet and the programs on this Mac's loopback address.",
        ]})

    def test_offline_with_ollama(self) -> None:
        values = all_local(self.values())
        values["roles"]["voice"]["model"] = "whisper-server"  # the engine that is a server
        self.assertEqual(settings.egress(values, fake=False, server=status("ollama")), {"offline": True, "nothing_leaves": True, "lines": [
            "Jarvis connects only to programs on this Mac: 127.0.0.1:11434 (Ollama), 127.0.0.1:8178 (speech to text).",
            "Jarvis cannot see whether those programs send anything on.",
            "Jarvis cannot tell whether the program at 127.0.0.1:8178 runs its model on this Mac.",
            "Jarvis refuses the Ollama cloud models it can see, but does not check Ollama's own cloud setting: set OLLAMA_NO_CLOUD=1.",
        ]})

    def test_offline_with_another_server_and_the_speech_server(self) -> None:
        values = all_local(self.values())
        values["roles"]["voice"]["model"] = "whisper-server"  # the engine that is a server
        values["local"]["server_url"] = "http://[::1]:8080/v1"
        for server in (status("other", "http://[::1]:8080/v1"), None):
            with self.subTest(server=server):
                self.assertEqual(settings.egress(values, fake=False, server=server)["lines"], [
                    "Jarvis connects only to programs on this Mac: [::1]:8080 (a model server), 127.0.0.1:8178 (speech to text).",
                    "Jarvis cannot see whether those programs send anything on.",
                    "Jarvis cannot tell whether the program at [::1]:8080 runs its model on this Mac.",
                    "Jarvis cannot tell whether the program at 127.0.0.1:8178 runs its model on this Mac.",
                ])
        values["local"]["server_url"] = "http://127.0.0.1:1234/v1"
        self.assertEqual(settings.egress(values, fake=False, server=status("lmstudio"))["lines"][0], (
            "Jarvis connects only to programs on this Mac: 127.0.0.1:1234 (LM Studio), 127.0.0.1:8178 (speech to text)."
        ))

    def test_control_jobs_that_use_other_apps(self) -> None:
        line = "Control jobs can use other apps on this Mac, and those apps can send what Jarvis types into them."
        values = all_local(self.values())
        values["access"]["control"] = True
        self.assertNotIn(line, settings.egress(values, fake=False, server=status("ollama"))["lines"])  # dry run
        for mode in ("background", "drive"):
            values["access"]["control_mode"] = mode
            with self.subTest(mode=mode):
                answer = settings.egress(values, fake=False, server=status("ollama"))
                self.assertTrue(answer["nothing_leaves"])
                self.assertEqual(answer["lines"][-1], line)
        cloud = self.values()
        cloud["access"].update(control=True, control_mode="drive")
        self.assertEqual(settings.egress(cloud, fake=False, server=None)["lines"][-1], line)

    def test_the_apple_speech_helper_and_the_fake_voice(self) -> None:
        values = all_local(self.values())
        values["roles"]["voice"]["model"] = "apple-speech"
        values["local"]["speech_helper"] = "/Applications/Jarvis.app/Contents/Helpers/jarvis-speech"
        self.assertEqual(settings.egress(values, fake=False, server=status("lmstudio"))["lines"], [
            "Jarvis connects only to programs on this Mac: 127.0.0.1:11434 (LM Studio); and it runs the speech helper "
            "/Applications/Jarvis.app/Contents/Helpers/jarvis-speech.",
            "Jarvis cannot see whether those programs send anything on.",
        ])
        values = all_local(self.values())
        values["roles"]["voice"] = {"provider": "openai", "model": "gpt-realtime-2.1", "voice": "marin"}
        self.assertEqual(settings.egress(values, fake=True, server=status("lmstudio"))["lines"], [
            "Jarvis connects only to programs on this Mac: 127.0.0.1:11434 (LM Studio).",
            "Jarvis cannot see whether those programs send anything on.",
        ])


if __name__ == "__main__":
    unittest.main()
