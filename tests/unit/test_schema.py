import copy
import json
import tempfile
import unittest
from pathlib import Path

from jarvis import schema
from jarvis.control.dry_run import CONTROL_MODES
from jarvis.lifecycle.cost import UNKNOWN_ROLE
from jarvis.providers import catalog
from jarvis.schema import Schema, SchemaDefinitionError, SchemaError

CLIENT_TYPES = {
    "history.request",
    "hello", "live.start", "live.stop", "text", "media.state", "playback", "confirm.reply", "question.reply",
    "task.steer", "task.stop", "task.undo", "approval.revoke", "memory.list", "memory.delete", "interrupt", "halt", "resume", "wake", "ping",
    "client.result", "snapshot.failed", "settings.apply", "model.download", "model.cancel",
}
BRAIN_TYPES = {
    "history.result",
    "welcome", "state", "transcript", "audio.begin", "audio.flush", "audio.end", "capture.pace", "snapshot.request",
    "snapshot.cancel", "tool", "task", "confirm.request", "confirm.closed", "approvals", "cursor", "job.frame", "question", "question.closed",
    "memory.added", "memory.items", "usage", "error", "pong", "client.call", "settings", "settings.result", "model.progress",
}

HELLO = {"type": "hello", "v": 1, "token": "t", "client": {"kind": "web", "version": "0.1.0", "tools": []}, "mic_rates": [24000]}
SYNC = {"confirms": [], "questions": [], "jobs": [], "halted": False, "pace": {"screen_fps": 1, "camera_fps": 0, "heartbeat_s": 30}}
WELCOME = {
    "type": "welcome", "v": 1, "session_id": "s", "resumed": False, "provider": "fake", "model": "parrot", "voice": "none",
    "audio": {"in_rate": 24000, "out_rate": 24000}, "caps": {"video": "none", "max_fps": 0}, "sync": SYNC,
}


def minimal_document(**extra: object) -> dict:
    """A tiny valid protocol document with one message per direction."""
    document = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": {
            "clientMessage": {"oneOf": [{"$ref": "#/$defs/ping"}]},
            "brainMessage": {"oneOf": [{"$ref": "#/$defs/pong"}]},
            "ping": {"type": "object", "properties": {"type": {"const": "ping"}}, "required": ["type"]},
            "pong": {"type": "object", "properties": {"type": {"const": "pong"}}, "required": ["type"]},
        },
    }
    document.update(extra)
    return document


class DocumentTest(unittest.TestCase):
    def test_every_protocol_message_is_defined(self) -> None:
        self.assertEqual({e["type"] for e in schema.examples("client")}, CLIENT_TYPES)
        self.assertEqual({e["type"] for e in schema.examples("brain")}, BRAIN_TYPES)

    def test_message_definitions_are_named_by_type(self) -> None:
        names = set(schema.default_schema().def_names())
        self.assertTrue(CLIENT_TYPES | BRAIN_TYPES | {"welcome.sync", "clientMessage", "brainMessage"} <= names)

    def test_every_definition_has_examples(self) -> None:
        document = json.loads(schema.SCHEMA_PATH.read_text())
        for name, definition in document["$defs"].items():
            with self.subTest(name):
                self.assertGreaterEqual(len(definition.get("examples", [])), 1)

    def test_every_example_validates(self) -> None:
        for direction in ("client", "brain"):
            for example in schema.examples(direction):
                with self.subTest(direction=direction, type=example["type"]):
                    schema.validate(direction, example)

    def test_every_definition_example_validates_against_its_definition(self) -> None:
        loaded = schema.default_schema()
        document = json.loads(schema.SCHEMA_PATH.read_text())
        for name, definition in document["$defs"].items():
            for example in definition["examples"]:
                with self.subTest(name):
                    loaded.validate_def(name, example)

    def test_every_list_of_control_modes_is_the_brain_s_in_order_of_reach(self) -> None:
        defs = json.loads(schema.SCHEMA_PATH.read_text())["$defs"]
        self.assertEqual(defs["settingsValues"]["properties"]["access"]["properties"]["control_mode"]["enum"], list(CONTROL_MODES))
        self.assertEqual(defs["cursor"]["properties"]["mode"]["enum"], list(CONTROL_MODES))

    def test_examples_are_copies(self) -> None:
        schema.examples("client")[0]["type"] = "changed"
        self.assertNotEqual(schema.examples("client")[0]["type"], "changed")

    def test_directions_are_not_mixed(self) -> None:
        with self.assertRaises(SchemaError) as ctx:
            schema.validate("client", {"type": "pong", "t_us": 1})
        self.assertEqual(ctx.exception.path, "$.type")
        with self.assertRaises(ValueError):
            schema.validate("server", {"type": "ping", "t_us": 1})  # type: ignore[arg-type]


class BrokenMessageTest(unittest.TestCase):
    def assert_invalid(self, direction: str, message: object, path: str) -> SchemaError:
        with self.assertRaises(SchemaError) as ctx:
            schema.validate(direction, message)  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.path, path, ctx.exception.reason)
        return ctx.exception

    def test_client_messages(self) -> None:
        cases = [
            ("not an object", ["ping"], "$"),
            ("missing type", {"t_us": 1}, "$.type"),
            ("type not a string", {"type": 4}, "$.type"),
            ("unknown type", {"type": "dance"}, "$.type"),
            ("missing field", {"type": "ping"}, "$.t_us"),
            ("float where integer", {"type": "ping", "t_us": 1.5}, "$.t_us"),
            ("integral float is not an integer", {"type": "ping", "t_us": 1.0}, "$.t_us"),
            ("bool where integer", {"type": "ping", "t_us": True}, "$.t_us"),
            ("below minimum", {"type": "ping", "t_us": -1}, "$.t_us"),
            ("above maximum", {"type": "ping", "t_us": 2**53}, "$.t_us"),
            ("enum", {"type": "playback", "response": 1, "played_ms": 0, "state": "paused", "underruns": 0}, "$.state"),
            ("response above u16", {"type": "playback", "response": 65536, "played_ms": 0, "state": "done", "underruns": 0}, "$.response"),
            ("empty string", {"type": "text", "text": ""}, "$.text"),
            ("too long", {"type": "text", "text": "x" * 4001}, "$.text"),
            ("nested enum", {**HELLO, "client": {"kind": "ios", "version": "1", "tools": []}}, "$.client.kind"),
            ("nested required", {**HELLO, "client": {"kind": "web", "version": "1"}}, "$.client.tools"),
            ("array item", {**HELLO, "mic_rates": [24000, 96000]}, "$.mic_rates[1]"),
            ("array type", {**HELLO, "mic_rates": 24000}, "$.mic_rates"),
            ("const", {"type": "question.reply", "question_id": "q", "text": "a", "via": "spoken"}, "$.via"),
            ("ref to id", {"type": "task.stop", "job_id": ""}, "$.job_id"),
            ("null where object", {**HELLO, "client": None}, "$.client"),
            ("snapshot.failed without reason", {"type": "snapshot.failed", "id": 9}, "$.reason"),
            ("snapshot.failed empty reason", {"type": "snapshot.failed", "id": 9, "reason": ""}, "$.reason"),
            # Only the codes: the brain maps each to the sentence the voice model says.
            ("snapshot.failed reason is a code", {"type": "snapshot.failed", "id": 9, "reason": "the user stopped sharing the window"}, "$.reason"),
            ("snapshot.failed id above u16", {"type": "snapshot.failed", "id": 65536, "reason": "not_sharing"}, "$.id"),
        ]
        for name, message, path in cases:
            with self.subTest(name):
                self.assert_invalid("client", message, path)

    def test_brain_messages(self) -> None:
        sync_with_bad_job = copy.deepcopy(SYNC)
        sync_with_bad_job["jobs"] = [{"job_id": "job-1", "state": "paused", "elapsed_s": 1}]
        sync_with_long_note = copy.deepcopy(SYNC)
        sync_with_long_note["jobs"] = [{"job_id": "job-1", "state": "running", "elapsed_s": 1, "notes": ["ok", "n" * 121]}]
        sync_with_long_summary = copy.deepcopy(SYNC)
        sync_with_long_summary["jobs"] = [{"job_id": "job-1", "state": "done", "elapsed_s": 1, "summary": "s" * 601}]
        cases = [
            ("welcome v is const 1", {**WELCOME, "v": 2}, "$.v"),
            ("welcome sync nested array", {**WELCOME, "sync": sync_with_bad_job}, "$.sync.jobs[0].state"),
            ("welcome sync job note too long", {**WELCOME, "sync": sync_with_long_note}, "$.sync.jobs[0].notes[1]"),
            ("welcome sync job summary too long", {**WELCOME, "sync": sync_with_long_summary}, "$.sync.jobs[0].summary"),
            ("welcome sync missing", {k: v for k, v in WELCOME.items() if k != "sync"}, "$.sync"),
            ("welcome audio rate", {**WELCOME, "audio": {"in_rate": 24000, "out_rate": 4000}}, "$.audio.out_rate"),
            ("state live", {"type": "state", "live": "sleeping", "worker": "idle", "halted": False}, "$.live"),
            ("audio.end missing total_samples", {"type": "audio.end", "response": 1}, "$.total_samples"),
            ("number is not a string", {"type": "error", "code": 400, "message": "m", "fatal": False}, "$.code"),
            ("non-finite number", {"type": "task", "job_id": "j", "phase": "note", "text": "t", "cost_usd": float("nan")}, "$.cost_usd"),
            ("infinite number", {"type": "client.call", "call_id": "c", "name": "n", "args": {}, "deadline_s": float("inf")}, "$.deadline_s"),
            ("transcript cut is a boolean", {"type": "transcript", "role": "model", "text": "", "final": True, "turn": 1, "cut": 1}, "$.cut"),
            ("tool phase", {"type": "tool", "call_id": "c", "name": "look_closely", "phase": "running", "text": "t"}, "$.phase"),
            ("snapshot.request source", {"type": "snapshot.request", "id": 1, "source": "window"}, "$.source"),
            ("snapshot.cancel id above u16", {"type": "snapshot.cancel", "id": 65536}, "$.id"),
        ]
        for name, message, path in cases:
            with self.subTest(name):
                self.assert_invalid("brain", message, path)

    def test_sync_carries_a_finished_last_job_for_the_job_panel(self) -> None:
        # After a reconnect the client redraws the panel of the running or last job from sync.jobs.
        for state, extra in (("done", {"summary": "Found it."}), ("failed", {"reason": "the worker model could not be reached"}), ("stopped", {})):
            with self.subTest(state):
                sync = {**SYNC, "jobs": [{"job_id": "job-2", "state": state, "elapsed_s": 4.2, "goal": "g", "notes": ["read a.py lines 1-400"], "cost_usd": 0.01, **extra}]}
                schema.validate("brain", {**WELCOME, "sync": sync})

    def test_task_stop_and_every_task_phase(self) -> None:
        schema.validate("client", {"type": "task.stop", "job_id": "job-1"})
        for phase in ("started", "note", "done", "failed", "stopped"):
            with self.subTest(phase):
                schema.validate("brain", {"type": "task", "job_id": "job-1", "phase": phase, "text": "t", "cost_usd": 0})
        with self.assertRaises(SchemaError):
            schema.validate("client", {"type": "task.stop"})

    def test_a_dry_run_is_a_boolean_on_the_task_and_the_job_summary(self) -> None:
        started = {"type": "task", "job_id": "job-8", "phase": "started", "text": "g", "cost_usd": 0, "access": "control", "dry_run": True}
        schema.validate("brain", started)
        job = {"job_id": "job-8", "state": "running", "access": "control", "dry_run": True, "elapsed_s": 1.0}
        schema.validate("brain", {**WELCOME, "sync": {**SYNC, "jobs": [job]}})
        self.assert_invalid("brain", {**started, "dry_run": "yes"}, "$.dry_run")
        self.assert_invalid("brain", {**WELCOME, "sync": {**SYNC, "jobs": [{**job, "dry_run": 1}]}}, "$.sync.jobs[0].dry_run")

    def test_usage_splits_today_by_the_roles_of_the_settings(self) -> None:
        definition = json.loads(schema.SCHEMA_PATH.read_text())["$defs"]["usage"]["properties"]["usd_today_by_role"]
        self.assertEqual(set(definition["properties"]), {*catalog.ROLES, UNKNOWN_ROLE})
        usage = {"type": "usage", "usd_session": 0.5, "usd_hour": 0.4, "usd_today": 0.5, "cap_hour_usd": 3, "cap_day_usd": 10, "estimated": True}
        schema.validate("brain", usage)  # a brain without the split
        schema.validate("brain", {**usage, "usd_today_by_role": {"talk": 0.4, "summary": 0.1}})
        schema.validate("brain", {**usage, "usd_today_by_role": {}})
        self.assert_invalid("brain", {**usage, "usd_today_by_role": {"worker": -0.1}}, "$.usd_today_by_role.worker")
        self.assert_invalid("brain", {**usage, "usd_today_by_role": [0.5]}, "$.usd_today_by_role")

    def test_unknown_fields_are_allowed(self) -> None:
        schema.validate("client", {"type": "ping", "t_us": 1, "future_field": {"x": 1}})
        schema.validate("brain", {**WELCOME, "audio": {"in_rate": 24000, "out_rate": 24000, "codec": "pcm16"}})

    def test_hello_accepts_any_positive_version(self) -> None:
        schema.validate("client", {**HELLO, "v": 2})

    def test_client_result_output_is_any_json(self) -> None:
        for output in (None, 1, "x", [1], {"a": 1}, True):
            with self.subTest(output=output):
                schema.validate("client", {"type": "client.result", "call_id": "c", "ok": True, "output": output})

    def test_error_message_names_the_path(self) -> None:
        error = self.assert_invalid("client", {"type": "ping", "t_us": "1"}, "$.t_us")
        self.assertEqual(str(error), "$.t_us: expected integer, got string")


class LoadTest(unittest.TestCase):
    def test_minimal_document_loads(self) -> None:
        loaded = Schema(minimal_document())
        loaded.validate("client", {"type": "ping"})
        loaded.validate("brain", {"type": "pong"})

    def test_unsupported_keyword_is_rejected_at_load(self) -> None:
        for keyword, value in (("pattern", "^a$"), ("additionalProperties", False), ("format", "date-time"), ("allOf", [])):
            with self.subTest(keyword):
                document = minimal_document()
                document["$defs"]["ping"]["properties"]["type"][keyword] = value
                with self.assertRaises(SchemaDefinitionError) as ctx:
                    Schema(document)
                self.assertIn(repr(keyword), str(ctx.exception))

    def test_unsupported_keyword_deep_inside_is_rejected(self) -> None:
        document = minimal_document()
        document["$defs"]["ping"]["properties"]["list"] = {"type": "array", "items": {"type": "string", "pattern": "x"}}
        with self.assertRaises(SchemaDefinitionError):
            Schema(document)

    def test_unknown_top_level_extension_is_rejected(self) -> None:
        with self.assertRaises(SchemaDefinitionError):
            Schema(minimal_document(**{"x-other": {}}))
        Schema(minimal_document(**{"x-binary": {"anything": True}}))

    def test_malformed_keyword_values_are_rejected(self) -> None:
        cases = {
            "type name": {"type": "int"},
            "type list with unhashable": {"type": [{}]},
            "required not list": {"required": "type"},
            "empty enum": {"enum": []},
            "minimum not number": {"minimum": "0"},
            "maxLength negative": {"maxLength": -1},
            "items as list": {"items": [{"type": "string"}]},
            "dangling ref": {"$ref": "#/$defs/nowhere"},
            "external ref": {"$ref": "other.json#/x"},
            "nested $defs": {"$defs": {}},
            "boolean schema": {"properties": {"x": True}},
        }
        for name, fragment in cases.items():
            with self.subTest(name):
                document = minimal_document()
                document["$defs"]["ping"]["properties"]["extra"] = fragment
                with self.assertRaises(SchemaDefinitionError):
                    Schema(document)

    def test_dispatch_requirements(self) -> None:
        missing_root = minimal_document()
        del missing_root["$defs"]["brainMessage"]
        duplicate = minimal_document()
        duplicate["$defs"]["clientMessage"]["oneOf"].append({"$ref": "#/$defs/ping"})
        no_const = minimal_document()
        no_const["$defs"]["ping"]["properties"]["type"] = {"type": "string"}
        type_optional = minimal_document()
        type_optional["$defs"]["ping"]["required"] = []
        wrong_dialect = minimal_document(**{"$schema": "http://json-schema.org/draft-07/schema#"})
        for name, document in [
            ("missing root", missing_root),
            ("duplicate type", duplicate),
            ("no const", no_const),
            ("type optional", type_optional),
            ("wrong dialect", wrong_dialect),
        ]:
            with self.subTest(name), self.assertRaises(SchemaDefinitionError):
                Schema(document)

    def test_missing_file_is_a_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "jarvis.v1.json"
            with self.assertRaises(SchemaDefinitionError) as ctx:
                Schema.from_file(missing)
            self.assertIn("not found", str(ctx.exception))
            missing.write_text("{not json")
            with self.assertRaises(SchemaDefinitionError):
                Schema.from_file(missing)


class KeywordSemanticsTest(unittest.TestCase):
    def setUp(self) -> None:
        document = minimal_document()
        document["$defs"]["value"] = {"description": "set per test"}
        self.document = document

    def check(self, definition: dict, valid: list, invalid: list) -> None:
        self.document["$defs"]["value"] = definition
        loaded = Schema(self.document)
        for value in valid:
            with self.subTest(valid=value):
                loaded.validate_def("value", value)
        for value in invalid:
            with self.subTest(invalid=value), self.assertRaises(SchemaError):
                loaded.validate_def("value", value)

    def test_const_and_enum_keep_bool_apart_from_numbers(self) -> None:
        self.check({"const": 1}, [1, 1.0], [True, "1"])
        self.check({"enum": [False, 0]}, [False, 0], [None, ""])
        self.check({"const": True}, [True], [1])

    def test_type_lists(self) -> None:
        self.check({"type": ["string", "null"]}, ["a", None], [0, False])

    def test_number_accepts_int_and_float(self) -> None:
        self.check({"type": "number", "minimum": 0, "maximum": 1}, [0, 0.5, 1], [-0.1, 1.5, True])

    def test_string_length_counts_code_points(self) -> None:
        self.check({"type": "string", "maxLength": 2}, ["éé", "👍👍"], ["abc"])

    def test_one_of_needs_exactly_one_match(self) -> None:
        self.check({"oneOf": [{"type": "integer"}, {"type": "number"}]}, [1.5], [1, "x"])


class ClientKindTest(unittest.TestCase):
    def test_hello_accepts_every_client_kind(self) -> None:
        for kind in ("web", "mac", "desktop"):
            with self.subTest(kind):
                schema.validate("client", {**HELLO, "client": {"kind": kind, "version": "0.1.0", "tools": []}})


if __name__ == "__main__":
    unittest.main()
