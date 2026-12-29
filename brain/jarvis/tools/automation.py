"""Common voice-tool boundary for optional browser and proactive capabilities."""

import math
from collections.abc import Awaitable, Callable
from typing import Any

from jarvis.tools.registry import SessionView, Tool, ToolFailure, ToolOutcome
from jarvis.tools.tasks import NO_USER_INPUT_REASON, USER_INPUT_WINDOW_S

Approve = Callable[[str, str], Awaitable[bool]]
Fields = dict[str, dict[str, Any]]
Dispatch = Callable[[str, dict[str, Any]], Awaitable[ToolOutcome]]


def string(limit: int, description: str = "") -> dict[str, Any]:
    return {"type": "string", "minLength": 1, "maxLength": limit, "description": description}


def integer(low: int, high: int) -> dict[str, Any]:
    return {"type": "integer", "minimum": low, "maximum": high}


def requested(view: SessionView) -> str | None:
    if view.temporary:
        return "Automation is unavailable in temporary chats."
    if view.user_input_age_s is None or view.user_input_age_s > USER_INPUT_WINDOW_S:
        return NO_USER_INPUT_REASON
    return None


def action(dispatch: Dispatch, name: str, description: str, fields: Fields, *required: str) -> Tool:
    async def run(args: dict[str, Any]) -> ToolOutcome:
        missing = [key for key in required if key not in args]
        if missing:
            raise ToolFailure(f"Missing required fields for {name}: {', '.join(missing)}. Nothing ran.")
        if args.keys() - fields.keys():
            raise ToolFailure(f"Unknown fields for {name}. Use only {', '.join(fields) or 'an empty object'}. Nothing ran.")
        # Some voice providers emit empty placeholders for optional strings.
        # Only opt-in fields with minLength zero may be omitted this way.
        args = {k: v for k, v in args.items()
                if not (v == "" and k not in required and fields[k].get("minLength") == 0)}
        for key, value in args.items():
            spec = fields[key]
            if spec["type"] == "string":
                valid = isinstance(value, str) and bool(value.strip()) and len(value) <= spec["maxLength"]
            elif spec["type"] == "integer":
                valid = type(value) is int and spec["minimum"] <= value <= spec["maximum"]
            else:
                valid = type(value) in (int, float) and 0 < value <= 1e12 and math.isfinite(value)
            if not valid or ("enum" in spec and value not in spec["enum"]):
                raise ToolFailure(f"Invalid {key}.")
        return await dispatch(name, args)

    return Tool(name=name, description=description, handler=run, deadline_s=110, scheduling="when_idle",
                start_text=name.replace("_", " ").capitalize(), precondition=requested,
                parameters={"type": "object", "properties": fields, "required": list(required),
                            "additionalProperties": False})
