"""Provider-neutral pieces of the chat adapters for OpenAI, xAI, OpenRouter and Gemini.

The worker loop (worker/agent.py) and the control loop (control/loop.py) speak the shapes of the
Anthropic Messages API. An adapter for another provider translates them on every call with these
helpers, so neither loop changes: the tool list becomes plain function declarations (the computer
toolset of control jobs becomes one function per action, with coordinates in pixels of the latest
screenshot), the system blocks become one text, and each tool_result block is split into its parts.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from jarvis.control.loop import FIELDS, MAX_KEY_REPEAT, MAX_SCROLL_AMOUNT, MEMBERS, SCROLL_DIRECTIONS, TOOLSET_TYPE

POINT_TEXT = "[x, y] in whole pixels of the latest screenshot, counted from its top-left corner"
_PROPERTIES: dict[str, dict[str, Any]] = {
    "coordinate": {"type": "array", "items": {"type": "integer"}, "description": POINT_TEXT},
    "start_coordinate": {"type": "array", "items": {"type": "integer"}, "description": "where the drag starts: " + POINT_TEXT},
    "duration": {"type": "number", "description": "seconds to wait"},
    "scroll_direction": {"type": "string", "enum": list(SCROLL_DIRECTIONS)},
    "scroll_amount": {"type": "integer", "minimum": 1, "maximum": MAX_SCROLL_AMOUNT, "description": "how many steps to scroll"},
    "repeat": {"type": "integer", "minimum": 1, "maximum": MAX_KEY_REPEAT, "description": "how many times to press it"},
}
_TEXT = {
    "type": "the text to type",
    "key": 'the key or key combination, joined with +, for example "Return", "ctrl+s" or "cmd+shift+t"',
}
_MODIFIERS = 'modifier keys to hold during the action, joined with +, for example "shift" or "cmd+shift"'
_REQUIRED: dict[str, tuple[str, ...]] = {
    "wait": ("duration",), "mouse_move": ("coordinate",), "left_click_drag": ("start_coordinate", "coordinate"),
    "scroll": ("scroll_direction", "scroll_amount"), "type": ("text",), "key": ("text",),
}
_DESCRIPTIONS = {
    "screenshot": "Take a screenshot of what this job sees. Start with one, and take another to see the result of an action.",
    "wait": "Wait a number of seconds.",
    "mouse_move": "Move the pointer to a point.",
    "left_click": "Click the left mouse button at coordinate, or where the pointer is when coordinate is left out.",
    "right_click": "Click the right mouse button at coordinate, or where the pointer is when coordinate is left out.",
    "double_click": "Double-click the left mouse button at coordinate, or where the pointer is when coordinate is left out.",
    "left_click_drag": "Press the left mouse button at start_coordinate, move to coordinate and release it.",
    "scroll": "Scroll in a direction by a number of steps, at coordinate, or where the pointer is when coordinate is left out.",
    "type": "Type text with the keyboard.",
    "key": "Press a key or a key combination.",
}


@dataclass(frozen=True, slots=True)
class Function:
    """A plain function declaration: ``parameters`` is the JSON Schema of an object."""

    name: str
    description: str
    parameters: dict[str, Any]


def _computer_function(member: str) -> Function:
    properties: dict[str, Any] = {}
    for name in sorted(FIELDS[member]):
        if name == "text":
            properties[name] = {"type": "string", "description": _TEXT.get(member, _MODIFIERS)}
        else:
            properties[name] = dict(_PROPERTIES[name])
    description = _DESCRIPTIONS[member]
    if "coordinate" in FIELDS[member]:
        description += f" Coordinates are {POINT_TEXT}."
    return Function(member, description, {"type": "object", "properties": properties, "required": list(_REQUIRED.get(member, ()))})


# One function per action of control jobs, named like the toolset's members, in MEMBERS order.
COMPUTER_FUNCTIONS: tuple[Function, ...] = tuple(_computer_function(member) for member in MEMBERS)


def functions(tools: list[dict[str, Any]]) -> list[Function]:
    """The function declarations for a turn's ``tools``: an Anthropic tool ({name, description,
    input_schema}) as it is, and the computer toolset as COMPUTER_FUNCTIONS. ValueError for anything else."""
    out: list[Function] = []
    for tool in tools:
        if tool.get("type") == TOOLSET_TYPE:
            out.extend(COMPUTER_FUNCTIONS)
        elif isinstance(tool.get("name"), str) and isinstance(tool.get("input_schema"), dict):
            out.append(Function(tool["name"], tool.get("description", ""), tool["input_schema"]))
        else:
            raise ValueError(f"a tool that has no function form: {tool.get('type') or tool.get('name')!r}")
    return out


def system_text(system: list[dict[str, Any]]) -> str:
    """The system blocks as one text (cache_control dropped: these providers cache by themselves)."""
    return "\n\n".join(block["text"] for block in system if block.get("type") == "text")


@dataclass(frozen=True, slots=True)
class Image:
    media_type: str
    data: str  # base64

    def data_url(self) -> str:
        return f"data:{self.media_type};base64,{self.data}"


@dataclass(frozen=True, slots=True)
class ToolOutput:
    """One tool_result block: its text parts joined with a line break, its images, and its error flag."""

    call_id: str
    text: str
    images: tuple[Image, ...]
    is_error: bool


def tool_outputs(content: Any) -> list[ToolOutput] | None:
    """The tool results of a user message's content, or None when it is not a non-empty list of tool_result
    blocks. The control loop's ``toolset_name`` is dropped. ValueError for a part with no neutral form."""
    if not isinstance(content, list) or not content:
        return None
    if not all(isinstance(block, dict) and block.get("type") == "tool_result" for block in content):
        return None
    outputs: list[ToolOutput] = []
    for block in content:
        body = block.get("content", "")
        texts: list[str] = []
        images: list[Image] = []
        for part in [{"type": "text", "text": body}] if isinstance(body, str) else body:
            source = part.get("source") or {}
            if part.get("type") == "text":
                texts.append(part["text"])
            elif part.get("type") == "image" and source.get("type") == "base64":
                images.append(Image(source["media_type"], source["data"]))
            else:
                raise ValueError(f"a tool result part with no neutral form: {part.get('type')!r}")
        outputs.append(ToolOutput(block["tool_use_id"], "\n".join(texts), tuple(images), bool(block.get("is_error", False))))
    return outputs


def parse_arguments(raw: Any) -> Any:
    """A function call's arguments as the loops expect them: an object without null values, or the raw
    value when it is not a JSON object (the loop then answers with a tool error)."""
    value = raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except ValueError:
            return raw
    if isinstance(value, dict):
        return {key: item for key, item in value.items() if item is not None}
    return value
