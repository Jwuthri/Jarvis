"""Validator for JSON protocol messages, driven by protocol/jarvis.v1.json.

It implements only the JSON Schema 2020-12 keywords in SUPPORTED_KEYWORDS. Any other keyword in the
schema document is rejected when the document is loaded, so a schema the validator does not fully
understand can never pass messages silently.

Deviation from JSON Schema: "integer" accepts only JSON numbers without a fraction part as parsed by
Python (int), so 1.0 is not an integer here. Non-finite numbers (NaN, Infinity) are never valid.
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any, Literal

Direction = Literal["client", "brain"]

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "protocol" / "jarvis.v1.json"

SUPPORTED_KEYWORDS = frozenset(
    {
        "$schema", "$id", "$defs", "$ref", "title", "description", "type", "properties", "required",
        "enum", "const", "items", "oneOf", "minimum", "maximum", "minLength", "maxLength", "examples",
    }
)
_DIALECT = "https://json-schema.org/draft/2020-12/schema"
_TOP_LEVEL_ONLY = frozenset({"$schema", "$id", "$defs"})
_DOCUMENT_EXTENSIONS = frozenset({"x-binary"})  # documentation, not schema; allowed at the top level only
_TYPE_NAMES = frozenset({"object", "array", "string", "integer", "number", "boolean", "null"})
_REF_PREFIX = "#/$defs/"
_ROOTS: dict[str, str] = {"client": "clientMessage", "brain": "brainMessage"}


class SchemaError(ValueError):
    """A message does not match the protocol schema. ``path`` locates the bad value, for example ``$.client.kind``."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


class SchemaDefinitionError(Exception):
    """The schema document is missing, malformed, or uses something this validator does not support."""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _has_type(value: Any, name: str) -> bool:
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return _is_number(value) and math.isfinite(value)
    return _json_type(value) == name


def _json_equal(a: Any, b: Any) -> bool:
    """Equality under JSON semantics: booleans never equal numbers, 1 equals 1.0."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_number(a) and _is_number(b):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def _child_path(path: str, key: str) -> str:
    return f"{path}.{key}" if key.isidentifier() else f"{path}[{json.dumps(key)}]"


class Schema:
    """A loaded and checked protocol schema document."""

    def __init__(self, document: Mapping[str, Any]) -> None:
        if not isinstance(document, Mapping):
            raise SchemaDefinitionError("the schema document must be a JSON object")
        if document.get("$schema") != _DIALECT:
            raise SchemaDefinitionError(f"the schema document must declare \"$schema\": \"{_DIALECT}\"")
        defs = document.get("$defs")
        if not isinstance(defs, Mapping):
            raise SchemaDefinitionError("the schema document must have a \"$defs\" object")
        self._defs: Mapping[str, Any] = defs
        self._check(document, "#", top_level=True)
        self._dispatch = {direction: self._build_dispatch(root) for direction, root in _ROOTS.items()}

    @classmethod
    def from_file(cls, path: Path) -> Schema:
        if not path.is_file():
            raise SchemaDefinitionError(f"protocol schema not found at {path}; it must be protocol/jarvis.v1.json in the repo root")
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SchemaDefinitionError(f"protocol schema {path} is not valid JSON: {exc}") from exc
        return cls(document)

    def validate(self, direction: Direction, message: Any) -> None:
        """Raise SchemaError unless ``message`` is a valid message for ``direction``."""
        dispatch = self._dispatch_for(direction)
        if not isinstance(message, dict):
            raise SchemaError("$", f"expected a message object, got {_json_type(message)}")
        if "type" not in message:
            raise SchemaError("$.type", "is required")
        message_type = message["type"]
        if not isinstance(message_type, str):
            raise SchemaError("$.type", f"expected string, got {_json_type(message_type)}")
        def_name = dispatch.get(message_type)
        if def_name is None:
            raise SchemaError("$.type", f"unknown {direction} message type {message_type!r}")
        self._validate(self._defs[def_name], message, "$")

    def validate_def(self, name: str, value: Any) -> None:
        """Raise SchemaError unless ``value`` matches ``$defs[name]``."""
        if name not in self._defs:
            raise KeyError(f"no definition named {name!r} in $defs")
        self._validate(self._defs[name], value, "$")

    def examples(self, direction: Direction) -> list[dict[str, Any]]:
        """Copies of every example of every message definition for ``direction``, in schema order."""
        return [
            copy.deepcopy(example)
            for def_name in self._dispatch_for(direction).values()
            for example in self._defs[def_name].get("examples", [])
        ]

    def def_names(self) -> list[str]:
        return list(self._defs)

    def _dispatch_for(self, direction: str) -> dict[str, str]:
        if direction not in self._dispatch:
            raise ValueError(f"direction must be 'client' or 'brain', got {direction!r}")
        return self._dispatch[direction]

    def _build_dispatch(self, root: str) -> dict[str, str]:
        """Map each message type const to its definition name, from the oneOf list of $defs[root]."""
        root_schema = self._defs.get(root)
        if not isinstance(root_schema, Mapping) or not isinstance(root_schema.get("oneOf"), list):
            raise SchemaDefinitionError(f"$defs.{root} must exist and have a oneOf list")
        dispatch: dict[str, str] = {}
        for index, branch in enumerate(root_schema["oneOf"]):
            where = f"$defs.{root}.oneOf[{index}]"
            if set(branch) != {"$ref"}:
                raise SchemaDefinitionError(f"{where}: each branch must be only a $ref to a message definition")
            def_name = branch["$ref"][len(_REF_PREFIX):]
            type_schema = self._defs[def_name].get("properties", {}).get("type", {})
            message_type = type_schema.get("const")
            if not isinstance(message_type, str):
                raise SchemaDefinitionError(f"$defs.{def_name}: properties.type must have a string const")
            if "type" not in self._defs[def_name].get("required", []):
                raise SchemaDefinitionError(f"$defs.{def_name}: 'type' must be required")
            if message_type in dispatch:
                raise SchemaDefinitionError(f"{where}: message type {message_type!r} is listed twice")
            dispatch[message_type] = def_name
        return dispatch

    def _check(self, node: Any, where: str, *, top_level: bool = False) -> None:
        """Check that ``node`` is a schema using only supported keywords with well-formed values."""
        if not isinstance(node, Mapping):
            raise SchemaDefinitionError(f"{where}: a schema must be an object, got {_json_type(node)}")
        for key, value in node.items():
            if top_level and key in _DOCUMENT_EXTENSIONS:
                continue
            if key not in SUPPORTED_KEYWORDS:
                raise SchemaDefinitionError(
                    f"{where}: unsupported schema keyword {key!r}; jarvis.schema supports only {sorted(SUPPORTED_KEYWORDS)}"
                )
            if key in _TOP_LEVEL_ONLY and not top_level:
                raise SchemaDefinitionError(f"{where}: {key!r} is allowed only at the top level of the document")
            self._check_keyword(key, value, f"{where}/{key}")

    def _check_keyword(self, key: str, value: Any, where: str) -> None:
        def fail(expected: str) -> SchemaDefinitionError:
            return SchemaDefinitionError(f"{where}: must be {expected}")

        if key in ("$schema", "$id", "title", "description"):
            if not isinstance(value, str):
                raise fail("a string")
        elif key in ("$defs", "properties"):
            if not isinstance(value, Mapping):
                raise fail("an object of schemas")
            for name, sub in value.items():
                self._check(sub, f"{where}/{name}")
        elif key == "$ref":
            if not isinstance(value, str) or not value.startswith(_REF_PREFIX):
                raise fail(f"a string of the form '{_REF_PREFIX}<name>'")
            if value[len(_REF_PREFIX):] not in self._defs:
                raise SchemaDefinitionError(f"{where}: {value!r} does not name an entry of $defs")
        elif key == "type":
            names = value if isinstance(value, list) else [value]
            valid = all(isinstance(n, str) and n in _TYPE_NAMES for n in names)
            if not names or not valid or len(set(names)) != len(names):
                raise fail(f"one of {sorted(_TYPE_NAMES)} or a non-empty list of distinct ones")
        elif key == "required":
            if not isinstance(value, list) or not all(isinstance(n, str) for n in value) or len(set(value)) != len(value):
                raise fail("a list of distinct strings")
        elif key == "enum":
            if not isinstance(value, list) or not value:
                raise fail("a non-empty list")
        elif key == "items":
            self._check(value, where)
        elif key == "oneOf":
            if not isinstance(value, list) or not value:
                raise fail("a non-empty list of schemas")
            for index, sub in enumerate(value):
                self._check(sub, f"{where}/{index}")
        elif key in ("minimum", "maximum"):
            if not _is_number(value) or not math.isfinite(value):
                raise fail("a finite number")
        elif key in ("minLength", "maxLength"):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise fail("a non-negative integer")
        elif key == "examples":
            if not isinstance(value, list):
                raise fail("a list")
        # "const" accepts any JSON value.

    def _validate(self, schema: Mapping[str, Any], value: Any, path: str) -> None:
        if "$ref" in schema:
            self._validate(self._defs[schema["$ref"][len(_REF_PREFIX):]], value, path)

        if "type" in schema:
            names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
            if not any(_has_type(value, name) for name in names):
                raise SchemaError(path, f"expected {' or '.join(names)}, got {_json_type(value)}")

        if "const" in schema and not _json_equal(value, schema["const"]):
            raise SchemaError(path, f"must be {json.dumps(schema['const'])}")
        if "enum" in schema and not any(_json_equal(value, option) for option in schema["enum"]):
            raise SchemaError(path, f"must be one of {json.dumps(schema['enum'])}")

        if isinstance(value, str):
            if "minLength" in schema and len(value) < schema["minLength"]:
                raise SchemaError(path, f"must have at least {schema['minLength']} characters")
            if "maxLength" in schema and len(value) > schema["maxLength"]:
                raise SchemaError(path, f"must have at most {schema['maxLength']} characters")

        if _is_number(value):
            if not math.isfinite(value):
                raise SchemaError(path, "must be a finite number")
            if "minimum" in schema and value < schema["minimum"]:
                raise SchemaError(path, f"must be >= {schema['minimum']}")
            if "maximum" in schema and value > schema["maximum"]:
                raise SchemaError(path, f"must be <= {schema['maximum']}")

        if isinstance(value, dict):
            for name in schema.get("required", []):
                if name not in value:
                    raise SchemaError(_child_path(path, name), "is required")
            for name, sub in schema.get("properties", {}).items():
                if name in value:
                    self._validate(sub, value[name], _child_path(path, name))

        if isinstance(value, list) and "items" in schema:
            for index, item in enumerate(value):
                self._validate(schema["items"], item, f"{path}[{index}]")

        if "oneOf" in schema:
            matches = 0
            for branch in schema["oneOf"]:
                try:
                    self._validate(branch, value, path)
                except SchemaError:
                    continue
                matches += 1
            if matches != 1:
                raise SchemaError(path, f"matches {matches} of the {len(schema['oneOf'])} oneOf branches, expected exactly 1")


@cache
def default_schema() -> Schema:
    """The repo's protocol/jarvis.v1.json, loaded and checked once per process."""
    return Schema.from_file(SCHEMA_PATH)


def validate(direction: Direction, message: Any) -> None:
    """Raise SchemaError unless ``message`` is a valid ``direction`` message of protocol/jarvis.v1.json."""
    default_schema().validate(direction, message)


def examples(direction: Direction) -> list[dict[str, Any]]:
    """Every message example for ``direction`` from protocol/jarvis.v1.json."""
    return default_schema().examples(direction)
