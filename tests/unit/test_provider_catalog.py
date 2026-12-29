"""The catalogue of the settings screen: roles, providers, curated models, voices, presets and readiness."""

import asyncio
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from jarvis import claude_prices, schema
from jarvis.control.guards import DENIED_APPS
from jarvis.control.loop import DEFAULT_CONTROL_MODEL
from jarvis.lifecycle.cost import LIVE_PRICES
from jarvis.live import gemini_codec
from jarvis.memory import DEFAULT_SUMMARY_MODEL
from jarvis.providers import catalog
from jarvis.providers.local_server import ServerStatus
from jarvis.tools.look import DEFAULT_LOOK_MODEL
from jarvis.worker.agent import DEFAULT_WORKER_MODEL

SENTINEL = "sentinel-credential-value-0001"
BRAIN = Path(__file__).resolve().parents[2] / "brain"


NO_SERVER = ServerStatus("http://127.0.0.1:11434/v1", False, None, None, (), (), "no local server answers at 127.0.0.1:11434: start Ollama or LM Studio", 1.0)
SPEECH = tuple((engine, None) for engine in catalog.SPEECH_ENGINES)
LOCAL = catalog.LocalCatalog(NO_SERVER, SPEECH, ())


def message(**options: object) -> dict:
    return catalog.catalog_message(voice_platform=None, xai_secret_source=None, **{"local": LOCAL, **options})  # type: ignore[arg-type]


class ModelsTest(unittest.TestCase):
    def test_exactly_one_default_per_role_and_provider_and_it_is_the_first(self) -> None:
        models = message()["models"]
        pairs = {(m["role"], m["provider"]) for m in models}
        for role, provider in pairs:
            with self.subTest(role=role, provider=provider):
                rows = [m for m in models if (m["role"], m["provider"]) == (role, provider)]
                self.assertEqual([m["default"] for m in rows], [True] + [False] * (len(rows) - 1))
                self.assertEqual(rows[0]["id"], catalog.default_model(role, provider))
        self.assertNotIn(("control", "xai"), pairs)
        with self.assertRaises(KeyError):
            catalog.default_model("control", "xai")

    def test_the_defaults_are_the_brain_defaults(self) -> None:
        self.assertEqual(catalog.default_model("vision", "anthropic"), DEFAULT_LOOK_MODEL)
        self.assertEqual(catalog.default_model("worker", "anthropic"), DEFAULT_WORKER_MODEL)
        self.assertEqual(catalog.default_model("control", "anthropic"), DEFAULT_CONTROL_MODEL)
        self.assertEqual(catalog.default_model("summary", "anthropic"), DEFAULT_SUMMARY_MODEL)
        self.assertEqual(catalog.default_model("voice", "openai"), "gpt-realtime-2.1")
        self.assertEqual([catalog.default_voice(p) for p in catalog.VOICE_PROVIDERS], ["marin", "Zephyr", "eve", "default"])

    def test_tested_exactly_where_measured(self) -> None:
        tested = {(m.role, m.provider, m.id, m.tested_note) for m in catalog.MODELS if m.tested}
        self.assertEqual(tested, {
            ("voice", "openai", "gpt-realtime-2.1", None),
            ("voice", "openai", "gpt-realtime-2.1-mini", "100 voice commands"),
            ("voice", "local", "qwen3-asr-0.6b", "with Qwen3-TTS Ryan"),
            ("talk", "openai", "gpt-6-luna", "hybrid voice"),
            ("talk", "local", "qwen3.5-4b-selfjev", "local voice"),
            ("vision", "anthropic", "claude-haiku-5-5", None),
            ("worker", "anthropic", "claude-sonnet-5-5", "read jobs only"),
        })

    def test_priced_is_the_price_tables_and_every_openrouter_model(self) -> None:
        for model in message()["models"]:
            with self.subTest(model=model["id"], role=model["role"]):
                self.assertEqual(model["priced"], catalog.is_priced(model["role"], model["provider"], model["id"]))
                if model["provider"] in ("openrouter", "local"):
                    self.assertTrue(model["priced"])
                elif model["role"] == "voice":
                    self.assertEqual(model["priced"], model["id"] in LIVE_PRICES)
                else:
                    self.assertEqual(model["priced"], model["id"] in claude_prices.PRICES)
        self.assertFalse(catalog.is_priced("voice", "gemini", "gemini-4-live"))  # no price: not counted
        self.assertTrue(catalog.is_priced("worker", "openrouter", "someone/typed-model"))
        self.assertFalse(catalog.is_priced("worker", "openai", "typed-model"))
        self.assertTrue(catalog.is_priced("voice", "openai", "my-voice", {"my-voice": LIVE_PRICES["grok-voice-3.0"]}))

    def test_labels_hints_and_owners(self) -> None:
        by_key = {(m.role, m.provider, m.id): m for m in catalog.MODELS}
        self.assertEqual(by_key[("worker", "anthropic", "claude-fable-5-2")].label, "Fable 5.2")
        self.assertEqual(by_key[("vision", "anthropic", "claude-haiku-5-5")].label, "Haiku 5.5")
        self.assertEqual(by_key[("worker", "openrouter", "anthropic/claude-sonnet-5.5")].label, "anthropic/claude-sonnet-5.5")
        self.assertEqual(by_key[("control", "openai", "gpt-6.1-terra")].hint, "visual reasoning, computer use")
        hints = {m.id: m.hint for m in catalog.MODELS if m.hint is not None and m.provider != "local"}
        self.assertEqual(hints, {
            "gpt-6.3-astra": "flagship", "gpt-6.2-sol": "agents at scale", "gpt-6.1-terra": "visual reasoning, computer use",
            "gpt-6-luna": "most efficient", "gemini-4-carbon": "strongest reasoning", "gemini-4-neon": "frontier, fast",
            "gemini-4-hydrogen": "everyday agentic work", "gemini-helium": "high volume",
        })
        self.assertEqual(catalog.owner_of_model("gpt-6.2-sol"), {"openai"})
        self.assertEqual(catalog.owner_of_model("openai/gpt-6.2-sol"), {"openrouter"})
        self.assertEqual(catalog.owner_of_model("my-own-model"), set())


class ChoicesTest(unittest.TestCase):
    def test_every_role_and_provider_pair(self) -> None:
        choices = {(c["role"], c["provider"]): c for c in message()["choices"]}
        self.assertEqual(len(choices), 4 + 5 * 6 + 4)  # the decision model: OpenAI, Google, OpenRouter or this Mac
        self.assertNotIn(("voice", "openrouter"), choices)
        self.assertNotIn(("voice", "anthropic"), choices)
        unavailable = {pair: c["reason"] for pair, c in choices.items() if not c["available"]}
        talk_refused = "In this version the talk model runs on this Mac or on OpenAI only."
        self.assertEqual(unavailable, {
            ("control", "xai"): (
                "xAI has no computer-use tool, and its documentation does not say a screenshot can be returned to a tool call, "
                "so control jobs cannot use xAI in this version."
            ),
            **{("talk", provider): talk_refused for provider in ("anthropic", "gemini", "xai", "openrouter")},
        })
        self.assertTrue(choices[("control", "openrouter")]["available"])
        self.assertEqual([pair for pair, c in choices.items() if not c["other_model"]], [("voice", "gemini"), ("voice", "local")])
        self.assertNotIn("package", choices[("voice", "xai")])
        self.assertEqual(choices[("voice", "openai")]["package"], "openai==3.42.1")
        self.assertEqual(choices[("vision", "gemini")]["package"], "google-genai==3.9.0")
        self.assertEqual(choices[("summary", "anthropic")]["package"], "anthropic==2.3.0")
        for provider in ("xai", "openrouter"):
            self.assertEqual(choices[("worker", provider)]["package"], "openai==3.42.1")

    def test_presets_in_order(self) -> None:
        presets = message()["presets"]
        self.assertEqual([p["id"] for p in presets], ["recommended", "cloud_voice", "local_voice", "claude_voice", "all_openai", "all_google", "all_xai", "openrouter", "on_this_mac"])
        curated = {(m.role, m.provider, m.id) for m in catalog.MODELS}
        for preset in presets:
            for role, fields in preset["roles"].items():
                with self.subTest(preset=preset["id"], role=role):
                    self.assertIn((role, fields["provider"], fields["model"]), curated)
                    if role == "voice":
                        self.assertIn(fields["voice"], catalog.VOICES[fields["provider"]])
        by_id = {p["id"]: p for p in presets}
        self.assertEqual(by_id["recommended"]["roles"], {
            "voice": {"provider": "local", "model": "qwen3-asr-0.6b", "voice": "qwen3-tts:Ryan"},
            "talk": {"provider": "openai", "model": "gpt-6-luna"},
        })
        self.assertEqual(by_id["cloud_voice"]["roles"]["voice"]["model"], "gpt-realtime-2.1-mini")
        self.assertEqual(by_id["local_voice"]["roles"]["voice"], by_id["recommended"]["roles"]["voice"])
        self.assertEqual(by_id["local_voice"]["roles"]["talk"]["model"], "qwen3.5-4b-selfjev")
        self.assertNotIn("control", by_id["all_xai"]["roles"])
        self.assertEqual(by_id["openrouter"]["roles"]["voice"], {"provider": "openai", "model": "gpt-realtime-2.1", "voice": "marin"})
        self.assertEqual({r["provider"] for k, r in by_id["openrouter"]["roles"].items() if k != "voice"}, {"openrouter"})
        self.assertEqual([p["limits"] for p in presets], [{"offline": False}] * 8 + [{"offline": True}])

    def test_the_on_this_mac_preset_puts_every_role_on_this_mac(self) -> None:
        preset = next(p for p in message()["presets"] if p["id"] == "on_this_mac")
        self.assertEqual(preset["label"], "All on this Mac")
        self.assertEqual(preset["limits"], {"offline": True})
        llm = {"provider": "local", "model": "qwen3.5-4b-selfjev"}
        self.assertEqual(preset["roles"], {
            # The proposed speech and voice models; say stays the brain's default voice (no download).
            "voice": {"provider": "local", "model": "qwen3-asr-0.6b", "voice": "qwen3-tts:Ryan"},
            "talk": llm, "vision": llm, "worker": llm, "summary": llm,
            # Control keeps its vision model of today.
            "control": {"provider": "local", "model": "qwen3-vl:4b-instruct"},
            "decision": {"provider": "local", "model": "selfjev-4b-vision"},
        })
        # Small local models start jobs you did not ask for: every job asks first. Only this preset says so.
        self.assertEqual(preset["approval"], "each")
        self.assertEqual([p["id"] for p in message()["presets"] if "approval" in p], ["on_this_mac"])
        self.assertLessEqual(len(preset["note"]), 300)

    def test_a_voice_on_vertex_lists_only_the_live_models_of_that_platform(self) -> None:
        vertex = catalog.catalog_message(voice_platform="vertex", xai_secret_source=None, local=LOCAL)
        gemini_voice = [(m["id"], m["default"]) for m in vertex["models"] if m["role"] == "voice" and m["provider"] == "gemini"]
        self.assertEqual(gemini_voice, [(gemini_codec.DEFAULT_VERTEX_MODEL, True)])
        all_google = next(p for p in vertex["presets"] if p["id"] == "all_google")
        self.assertEqual(all_google["roles"]["voice"]["model"], gemini_codec.DEFAULT_VERTEX_MODEL)
        # The other models and presets are as on the Developer API.
        developer = message()
        self.assertEqual(
            [m for m in vertex["models"] if not (m["role"] == "voice" and m["provider"] == "gemini")],
            [m for m in developer["models"] if not (m["role"] == "voice" and m["provider"] == "gemini")],
        )
        self.assertEqual(
            [(m["id"], m["default"]) for m in developer["models"] if m["role"] == "voice" and m["provider"] == "gemini"],
            [("gemini-live-1", True), ("gemini-4-live", False), ("gemini-3.8-live", False)],
        )

    def test_roles_providers_voices_apps_and_the_pass_on_sentence(self) -> None:
        catalog_message = message()
        self.assertEqual([r["short"] for r in catalog_message["roles"]], ["Voice", "Zoom", "Jobs", "Control", "Memory", "Talk", "Decisions"])
        self.assertEqual([p["id"] for p in catalog_message["providers"]], list(catalog.PROVIDERS))
        self.assertEqual(
            [p.company for p in catalog.PROVIDER_INFO.values()], ["Anthropic", "OpenAI", "Google", "xAI", "OpenRouter", "a model on this Mac"],
        )
        self.assertEqual([v["id"] for v in catalog_message["voices"] if v["default"]], ["marin", "Zephyr", "eve", "default"])
        self.assertEqual([a["id"] for a in catalog_message["control_apps"]], list(DENIED_APPS))
        self.assertEqual(catalog.OPENROUTER_PASS_ON, (
            "OpenRouter passes what it receives on to the company that runs the chosen model: its maker, or a cloud that "
            "hosts it, such as Amazon Bedrock, Microsoft Azure or Google."
        ))

    def test_the_catalog_validates_in_a_settings_message(self) -> None:
        settings_example = next(e for e in schema.examples("brain") if e["type"] == "settings")
        schema.validate("brain", {**settings_example, "catalog": message()})
        schema.validate("brain", {**settings_example, "catalog": catalog.catalog_message(voice_platform="vertex", xai_secret_source="m:f", local=LOCAL)})


class OnThisMacTest(unittest.TestCase):
    def test_the_lists_and_the_new_role(self) -> None:
        self.assertEqual(catalog.PROVIDERS, ("anthropic", "openai", "gemini", "xai", "openrouter", "local"))
        self.assertEqual(catalog.VOICE_PROVIDERS, ("openai", "gemini", "xai", "local"))
        self.assertEqual(catalog.ROLES, ("voice", "vision", "worker", "control", "summary", "talk", "decision"))
        self.assertEqual(catalog.providers_for("decision"), ("openai", "gemini", "openrouter", "local"))
        self.assertEqual(catalog.default_model("decision", "openai"), "gpt-6-luna")
        self.assertEqual(catalog.CHAT_ROLES, ("vision", "worker", "control", "summary"))
        self.assertEqual(catalog.providers_for("talk"), catalog.PROVIDERS)
        info = catalog.PROVIDER_INFO["local"]
        self.assertEqual(
            (info.label, info.short, info.company, info.package, info.module, info.credential_names, info.credential_hint),
            ("On this Mac (Ollama, LM Studio)", "This Mac", "a model on this Mac", None, None, (), "no key needed"),
        )
        self.assertEqual(catalog.ROLE_INFO["talk"].label, "Talk (answers when the voice is on this Mac)")

    def test_local_choices_need_no_key_and_carry_their_notes(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            choices = {(c["role"], c["provider"]): c for c in message()["choices"]}
            ready = catalog.readiness("worker", "local", voice_platform=None, xai_secret_source=None)
        self.assertEqual((ready.package, ready.package_installed, ready.credential_found, ready.credential_hint), (None, True, True, "no key needed"))
        for role in catalog.ROLES:
            with self.subTest(role=role):
                choice = choices[(role, "local")]
                self.assertTrue(choice["available"] and choice["credential_found"] and choice["package_installed"])
                self.assertEqual(choice["credential_hint"], "no key needed")
                self.assertNotIn("package", choice)
        notes = {pair: c["note"] for pair, c in choices.items() if "note" in c}
        self.assertEqual(notes, {
            ("control", "local"): (
                "Not tested. Small local models often miss clicks: start with Dry run, and use a vision model with tool "
                "calling, such as qwen3-vl:8b."
            ),
            ("talk", "local"): (
                "A small model mishears and starts jobs you did not ask for more often: keep job approval on "
                "Ask every time."
            ),
            ("worker", "local"): (
                "Not tested. Small models follow text inside files more easily; the sandbox, the folders and the Allow click "
                "still apply."
            ),
            ("decision", "local"): (
                "SelfJev (Qwen3.5-4B with the SelfJev adapter) on this Mac. Until it is installed, a simple offline check "
                "answers, which asks you before more actions."
            ),
            ("decision", "openrouter"): "Jev on OpenRouter's Decisions endpoint.",
            ("decision", "gemini"): "Google's Decisions API. Not tested yet.",
        })
        self.assertTrue(choices[("talk", "openai")]["available"])

    def test_the_curated_models_of_this_mac(self) -> None:
        def curated(role: str, provider: str) -> list[str]:
            return [m.id for m in catalog.MODELS if (m.role, m.provider) == (role, provider)]

        self.assertEqual(curated("talk", "local"), ["qwen3:4b-instruct-2507", "qwen3.5-4b-selfjev"])
        self.assertEqual(curated("talk", "openai"), ["gpt-6-luna", "gpt-6.1-terra"])
        self.assertEqual(curated("voice", "local"), list(catalog.SPEECH_ENGINES))  # the four models first, then the engines
        self.assertEqual(curated("vision", "local"), ["qwen3-vl:4b-instruct", "qwen3-vl:8b", "qwen3.5-4b-selfjev"])
        self.assertEqual(curated("worker", "local"), ["qwen3:8b", "qwen3:30b-a3b-instruct-2507", "qwen3:4b-instruct-2507", "qwen3.5-4b-selfjev"])
        self.assertEqual(curated("control", "local"), ["qwen3-vl:8b", "qwen3-vl:4b-instruct"])
        self.assertEqual(curated("summary", "local"), ["qwen3:4b-instruct-2507", "qwen3:8b", "qwen3.5-4b-selfjev"])
        self.assertEqual([catalog.default_model(role, "local") for role in catalog.TEXT_ROLES], [
            "qwen3-vl:4b-instruct", "qwen3:8b", "qwen3-vl:8b", "qwen3:4b-instruct-2507", "qwen3:4b-instruct-2507",
        ])
        local = [m for m in catalog.MODELS if m.provider == "local"]
        self.assertEqual({m.id for m in local if m.tested}, {"qwen3-asr-0.6b", "qwen3.5-4b-selfjev"})
        self.assertEqual({m.hint for m in local if m.role != "voice" and not m.tested}, {"suggested, not tested"})
        self.assertEqual({m.hint for m in local if m.role == "voice"}, {None})
        self.assertEqual(catalog.owner_of_model("qwen3:8b"), {"local"})
        self.assertTrue(catalog.is_priced("talk", "local", "anything"))
        self.assertTrue(catalog.is_priced("talk", "openai", "gpt-6-luna"))
        self.assertFalse(catalog.is_priced("talk", "openai", "typed-model"))

    def test_the_server_models_are_merged_and_the_ids_jarvis_cannot_use_left_out(self) -> None:
        long_id, cut_id = "m" * 140, "x" * 70
        status = ServerStatus(
            "http://127.0.0.1:11434/v1", True, "ollama", "0.13.5",
            ("qwen3:8b", "my-model", cut_id, long_id, "bad id"), ("gpt-oss:120b-cloud",), None, 42.0,
        )
        local = catalog.LocalCatalog(status, (("whisper-server", None), ("mlx-whisper", "not installed")), ("Samantha", "default"))
        with self.assertLogs("jarvis.providers.catalog", "INFO") as logs:
            whole = message(local=local)
            message(local=local)  # the same probe: logged once
        self.assertEqual(logs.output, ["INFO:jarvis.providers.catalog:local server at http://127.0.0.1:11434/v1: left out 2 model ids that Jarvis cannot use"])
        worker = [(m["id"], m["label"], m["default"], m.get("hint")) for m in whole["models"] if (m["role"], m["provider"]) == ("worker", "local")]
        self.assertEqual(worker, [
            ("qwen3:8b", "qwen3:8b", True, "on your server"),
            ("qwen3:30b-a3b-instruct-2507", "qwen3:30b-a3b-instruct-2507", False, "suggested, not tested"),
            ("qwen3:4b-instruct-2507", "qwen3:4b-instruct-2507", False, "suggested, not tested"),
            ("qwen3.5-4b-selfjev", "qwen3.5-4b-selfjev", False, "suggested, not tested"),
            ("my-model", "my-model", False, "on your server"),
            (cut_id, "x" * 63 + "…", False, "on your server"),
        ])
        talk = [m["id"] for m in whole["models"] if (m["role"], m["provider"]) == ("talk", "local")]
        self.assertEqual(talk, ["qwen3:4b-instruct-2507", "qwen3.5-4b-selfjev", "qwen3:8b", "my-model", cut_id])
        self.assertNotIn("gpt-oss:120b-cloud", [m["id"] for m in whole["models"]])
        self.assertEqual({k: v for k, v in whole["local"].items() if k not in ("models", "decision")}, {
            "server": {
                "url": "http://127.0.0.1:11434/v1", "reachable": True, "kind": "ollama", "version": "0.13.5",
                "models": ["qwen3:8b", "my-model", cut_id], "refused": ["gpt-oss:120b-cloud"], "reason": None,
            },
            "speech": [{"engine": "whisper-server", "ready": True}, {"engine": "mlx-whisper", "ready": False, "reason": "not installed"}],
        })
        voices = [(v["id"], v["default"]) for v in whole["voices"] if v["provider"] == "local"]
        self.assertEqual(voices, [("default", True), ("qwen3-tts:Ryan", False), ("kokoro:af_heart", False), ("Samantha", False)])
        settings_example = next(e for e in schema.examples("brain") if e["type"] == "settings")
        schema.validate("brain", {**settings_example, "catalog": whole})

    def test_the_apps_of_the_local_servers_are_denied(self) -> None:
        self.assertEqual(DENIED_APPS["com.electron.ollama"], "Ollama")
        self.assertEqual(DENIED_APPS["ai.elementlabs.lmstudio"], "LM Studio")


class ReadinessTest(unittest.TestCase):
    def test_credential_presence_from_the_environment_never_its_value(self) -> None:
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": SENTINEL}, clear=True):
            found = catalog.readiness("worker", "openrouter", voice_platform=None, xai_secret_source=None)
            missing = catalog.readiness("worker", "openai", voice_platform=None, xai_secret_source=None)
            whole = message()
        self.assertTrue(found.credential_found)
        self.assertEqual(found.credential_hint, "OPENROUTER_API_KEY")
        self.assertFalse(missing.credential_found)
        self.assertNotIn(SENTINEL, repr(found) + repr(whole))
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=True):
            self.assertFalse(catalog.readiness("voice", "openai", voice_platform=None, xai_secret_source=None).credential_found)
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": SENTINEL}, clear=True):
            ready = catalog.readiness("summary", "gemini", voice_platform=None, xai_secret_source=None)
        self.assertEqual((ready.credential_found, ready.credential_hint), (True, "GEMINI_API_KEY or GOOGLE_API_KEY"))

    def test_the_voice_choices(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            vertex = catalog.readiness("voice", "gemini", voice_platform="vertex", xai_secret_source=None)
            source = catalog.readiness("voice", "xai", voice_platform=None, xai_secret_source="mine:mint")
            plain = catalog.readiness("voice", "xai", voice_platform=None, xai_secret_source=None)
        self.assertEqual(vertex.credential_hint, "application default credentials and GOOGLE_CLOUD_PROJECT")
        self.assertEqual((source.credential_found, source.credential_hint, source.package), (True, "your --xai-secret-source function", None))
        self.assertEqual((plain.credential_found, plain.package, plain.package_installed), (False, None, True))

    def test_packages_are_found_without_importing_them(self) -> None:
        with mock.patch.object(catalog.importlib.util, "find_spec", return_value=None) as find:
            self.assertFalse(catalog.readiness("worker", "anthropic", voice_platform=None, xai_secret_source=None).package_installed)
        find.assert_called_once_with("anthropic")
        with mock.patch.object(catalog.importlib.util, "find_spec", side_effect=ModuleNotFoundError("No module named 'google'")):
            self.assertFalse(catalog.readiness("vision", "gemini", voice_platform=None, xai_secret_source=None).package_installed)
        self.assertEqual(catalog.pip_name("google-genai==3.9.0"), "google-genai")

    def test_the_catalogue_imports_no_registry_settings_or_session(self) -> None:
        code = (
            "import sys, jarvis.providers.catalog; "
            "print(sorted(m for m in ('jarvis.providers.registry', 'jarvis.settings', 'jarvis.session', 'jarvis.supervisor') if m in sys.modules))"
        )
        out = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(BRAIN)}, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()


class OfflineModelsTest(unittest.IsolatedAsyncioTestCase):
    """The models of this Mac that Settings lists for download, and the download itself (with a fake fetch)."""

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(__import__("tempfile").TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(self.tmp)}))

    def snapshot(self, repo: str, revision: str = "abc") -> None:
        folder = self.tmp / ("models--" + repo.replace("/", "--")) / "snapshots" / revision
        folder.mkdir(parents=True)
        (folder / "config.json").write_text("{}")

    def test_the_lists_their_defaults_and_states(self) -> None:
        rows = message()["local"]["models"]
        defaults = [r["id"] for r in rows if r["default"]]
        self.assertEqual(defaults, ["qwen3-asr-0.6b", "qwen3-tts:Ryan", "qwen3.5-4b-selfjev", "selfjev-4b-vision"])
        decision = next(r for r in rows if r["kind"] == "decision")
        self.assertEqual((decision["id"], decision["state"], decision["selectable"]), (catalog.LOCAL_DECISION, "missing", True))
        self.assertEqual(
            decision["command"],
            f"hf download {catalog.HF_QWEN35_4B} --revision {catalog.REVISIONS[catalog.HF_QWEN35_4B]}"
            f" && hf download {catalog.HF_SELFJEV} --revision {catalog.REVISIONS[catalog.HF_SELFJEV]}",
        )
        by_id = {r["id"]: r for r in rows}
        self.assertEqual(by_id["qwen3-asr-0.6b"]["state"], "missing")
        self.assertEqual(by_id["qwen3-asr-0.6b"]["command"], "hf download mlx-community/Qwen3-ASR-0.6B-8bit")
        self.assertEqual((by_id["apple-speech"]["state"], by_id["apple-speech"]["size_mb"]), ("builtin", 0))
        self.assertNotIn("command", by_id["apple-speech"])
        self.assertEqual(by_id["qwen3:8b"]["command"], "ollama pull qwen3:8b")
        self.assertTrue(by_id["qwen3.5-4b-selfjev"]["selectable"])
        self.assertEqual(by_id["apple-speech"]["selectable"], True)
        for row in rows:
            self.assertLessEqual(len(row["note"]), 200)
        # Installed: a snapshot in the cache (both repos for the LLM); an Ollama model on the server.
        self.snapshot("mlx-community/Qwen3-ASR-0.6B-8bit")
        self.snapshot(catalog.HF_QWEN35_4B)  # another revision than the engine's pinned one
        on_server = ServerStatus(NO_SERVER.url, True, "ollama", "0.13.5", ("qwen3:8b",), (), None, 2.0)
        by_id = {r["id"]: r for r in message(local=catalog.LocalCatalog(on_server, SPEECH, ()))["local"]["models"]}
        self.assertEqual(by_id["qwen3-asr-0.6b"]["state"], "installed")
        self.assertEqual(by_id["qwen3.5-4b-selfjev"]["state"], "missing")  # not the pinned revision, no adapter
        self.assertEqual(
            by_id["qwen3.5-4b-selfjev"]["command"],
            f"hf download {catalog.HF_QWEN35_4B} --revision {catalog.REVISIONS[catalog.HF_QWEN35_4B]}"
            f" && hf download {catalog.HF_SELFJEV} --revision {catalog.REVISIONS[catalog.HF_SELFJEV]}",
        )
        self.assertEqual(by_id["qwen3:8b"]["state"], "installed")
        self.assertEqual(by_id["qwen3:4b-instruct-2507"]["state"], "missing")

    async def test_a_download_reports_progress_and_ends_installed(self) -> None:
        sent: list[dict] = []
        fetched: list[str] = []

        async def send(m: dict) -> None:
            sent.append(m)

        async def fetch(repo: str) -> None:
            fetched.append(repo)
            self.snapshot(repo, catalog.REVISIONS.get(repo, "abc"))

        task = await catalog.start_download("qwen3.5-4b-selfjev", send, offline=False, fetch=fetch, every_s=0.01)
        self.assertIsNotNone(task)
        self.assertIsNone(await catalog.start_download("qwen3.5-4b-selfjev", send, offline=False, fetch=fetch))  # one at a time
        await task
        self.assertEqual(fetched, [catalog.HF_QWEN35_4B, catalog.HF_SELFJEV])
        self.assertEqual(sent[0]["state"], "downloading")
        self.assertEqual(sent[-1], {"type": "model.progress", "id": "qwen3.5-4b-selfjev", "state": "done",
                                    "bytes": 3_291_000_000, "total_bytes": 3_291_000_000})
        self.assertEqual(catalog.offline_state(catalog.OFFLINE_BY_ID["qwen3.5-4b-selfjev"], ()), "installed")
        for m in sent:
            schema.validate("brain", m)

    async def test_the_decision_model_fetches_only_the_adapter_when_the_base_is_here(self) -> None:
        sent: list[dict] = []
        fetched: list[str] = []

        async def send(m: dict) -> None:
            sent.append(m)

        async def fetch(repo: str) -> None:
            fetched.append(repo)
            self.snapshot(repo, catalog.REVISIONS[repo])

        self.snapshot(catalog.HF_QWEN35_4B, catalog.REVISIONS[catalog.HF_QWEN35_4B])
        await (await catalog.start_download(catalog.LOCAL_DECISION, send, offline=False, fetch=fetch, every_s=0.01))
        self.assertEqual(fetched, [catalog.HF_SELFJEV])
        self.assertEqual(sent[-1]["state"], "done")
        self.assertEqual(catalog.offline_state(catalog.OFFLINE_BY_ID[catalog.LOCAL_DECISION], ()), "installed")
        # Offline mode refuses with a sentence and fetches nothing.
        sent.clear()
        self.assertIsNone(await catalog.start_download(catalog.LOCAL_DECISION, send, offline=True, fetch=fetch))
        self.assertEqual(sent, [{"type": "model.progress", "id": catalog.LOCAL_DECISION, "state": "failed", "message": catalog.DOWNLOAD_OFFLINE}])
        self.assertEqual(fetched, [catalog.HF_SELFJEV])

    async def test_offline_unknown_and_builtin_are_refused_and_nothing_is_fetched(self) -> None:
        sent: list[dict] = []

        async def send(m: dict) -> None:
            sent.append(m)

        async def fetch(repo: str) -> None:
            raise AssertionError("nothing may be fetched")

        for model_id, offline in (("qwen3-asr-0.6b", True), ("nope", False), ("apple-speech", False)):
            self.assertIsNone(await catalog.start_download(model_id, send, offline=offline, fetch=fetch))
        self.assertEqual([m["state"] for m in sent], ["failed"] * 3)
        self.assertEqual(sent[0]["message"], catalog.DOWNLOAD_OFFLINE)

    async def test_a_failed_fetch_says_why(self) -> None:
        sent: list[dict] = []

        async def send(m: dict) -> None:
            sent.append(m)

        async def fetch(repo: str) -> None:
            raise RuntimeError("no network")

        task = await catalog.start_download("kokoro:af_heart", send, offline=False, fetch=fetch, every_s=0.01)
        await task
        self.assertEqual(sent[-1]["state"], "failed")
        self.assertEqual(sent[-1]["message"], "The download failed: no network")
        self.assertEqual(catalog.offline_state(catalog.OFFLINE_BY_ID["kokoro:af_heart"], ()), "missing")


    async def test_cancel_stops_the_download_and_says_so(self) -> None:
        sent: list[dict] = []
        stopped = asyncio.Event()

        async def send(m: dict) -> None:
            sent.append(m)

        async def fetch(repo: str) -> None:
            self.snapshot(repo, "abc")  # one file is here already
            try:
                await asyncio.sleep(60)
            finally:
                stopped.set()

        await catalog.start_download("kokoro:af_heart", send, offline=False, fetch=fetch, every_s=0.01)
        await asyncio.sleep(0.03)
        await catalog.cancel_download("kokoro:af_heart", send)
        self.assertTrue(stopped.is_set())
        self.assertEqual(sent[-1], {"type": "model.progress", "id": "kokoro:af_heart", "state": "cancelled"})
        self.assertEqual(catalog.offline_state(catalog.OFFLINE_BY_ID["kokoro:af_heart"], ()), "missing")
        for m in sent:
            schema.validate("brain", m)

    async def test_ollama_reports_its_bytes_and_a_cancel_closes_the_pull(self) -> None:
        sent: list[dict] = []
        closed = asyncio.Event()

        async def send(m: dict) -> None:
            sent.append(m)

        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            head = await reader.readuntil(b"\r\n\r\n")
            self.assertTrue(head.startswith(b"POST /api/pull HTTP/1.0"))
            writer.write(b"HTTP/1.0 200 OK\r\n\r\n")
            for layer in (b"a", b"b"):
                writer.write(b'{"status":"pulling","digest":"%s","total":900,"completed":700}\n' % layer)
            await writer.drain()
            await reader.read()  # until the brain hangs up (the request body comes first)
            closed.set()
            writer.close()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        address = server.sockets[0].getsockname()
        await catalog.start_download(
            "qwen3-vl:8b", send, offline=False, every_s=0.01,
            pull=lambda model, progress: catalog._ollama_pull(model, progress, address),
        )
        async with asyncio.timeout(5):
            while sent[-1:] == [] or sent[-1]["bytes"] != 1400:
                await asyncio.sleep(0.01)
            await catalog.cancel_download("qwen3-vl:8b", send)
            await closed.wait()
        self.assertEqual(sent[-1]["state"], "cancelled")


class DecisionStatusTest(unittest.TestCase):
    """The decision line of Settings is never silent: the engine's own reason, or that the adapter is missing."""

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(__import__("tempfile").TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(self.tmp)}))

    def test_the_engine_s_reason_and_the_adapter(self) -> None:
        engine = mock.Mock()
        engine.problem.return_value = "the mlx-vlm package is not installed: pip install 'jarvis[selfjev]'"
        with mock.patch.object(catalog.mlx_model, "engine", return_value=engine):
            local = message()["local"]["decision"]
            self.assertEqual(local, {"adapter": False, "problem": "the mlx-vlm package is not installed: pip install 'jarvis[selfjev]'"})
            engine.problem.return_value = None
            folder = self.tmp / ("models--" + catalog.HF_SELFJEV.replace("/", "--")) / "snapshots" / catalog.REVISIONS[catalog.HF_SELFJEV]
            folder.mkdir(parents=True)
            (folder / "adapter_config.json").write_text("{}")
            self.assertEqual(message()["local"]["decision"], {"adapter": True})
            engine.problem.side_effect = RuntimeError("boom")
            self.assertEqual(message()["local"]["decision"]["problem"], "its engine could not be checked (RuntimeError)")
        settings_example = next(e for e in schema.examples("brain") if e["type"] == "settings")
        schema.validate("brain", {**settings_example, "catalog": message()})
