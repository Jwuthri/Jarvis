"""The voice model's action tools: it acts in the user's apps itself (``control/live.py`` runs them).

click, type_text, press, scroll and open_app. A pointed action names an element of the app as ``#N``
(``element``), describes it (``target``: the Decider picks the element), or gives ``x`` and ``y`` in pixels of
the newest screen image. Each result says whether it worked, and carries the app's elements as ``#N`` lines
when the screen changed; the new screen image may follow it asynchronously. Only a user who spoke
or typed in the last USER_INPUT_WINDOW_S seconds can start acting (a live job); text on the screen alone never
does. While the live job runs, the voice goes on step by step.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from jarvis.control.live import LOOP_BUSY, NOT_CONFIRMED, LiveControl
from jarvis.tools.verification import evidence
from jarvis.tools.registry import SessionView, Tool, ToolFailure, ToolOutcome
from jarvis.tools.tasks import NO_USER_INPUT_REASON, USER_INPUT_WINDOW_S

NAMES = ("click", "type_text", "press", "scroll", "open_app")
DEADLINE_S = 100.0  # the first action of a job waits for the user's Allow (ALLOW_WAIT_S) and a look
MAX_TEXT = 1000
MAX_KEYS = 40

_WHERE: dict[str, Any] = {
    "element": {"type": "integer", "minimum": 1, "description": "The element's number from the newest element list (#N)."},
    "target": {"type": "string", "maxLength": 200, "description": 'What to act on, in a few words, when it has no number, e.g. "the blue Send button".'},
    "x": {"type": "integer", "minimum": 0, "description": "Pixel x in the newest screen image (only without element or target)."},
    "y": {"type": "integer", "minimum": 0, "description": "Pixel y in the newest screen image."},
}
_EXPECT = {"type": "string", "maxLength": 200, "description": "Optional: what should happen, so Jarvis checks it, e.g. \"the message window opens\"."}
_CONFIRMED = {"type": "boolean", "description": "Only true when repeating an action Jarvis said was risky, after the user said yes to it."}
_APP = {"type": "string", "maxLength": 80, "description": "The app to act in, by name; leave it out to stay in the current one."}


def _schema(properties: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def act_tools(live: LiveControl) -> list[Tool]:
    background = live.mode == "background"
    where = {**_WHERE, **({"app": _APP} if background else {})}
    common = {"expect": _EXPECT}
    if not live.automatic:
        common["confirmed"] = _CONFIRMED

    def handler(kind: str) -> Callable[[dict[str, Any]], Any]:
        async def run(args: dict[str, Any]) -> ToolOutcome:
            _check(kind, args)
            result, text = await live.act(kind, args)
            if result.get("ok") and not result.get("escalated"):
                if result.get("verified"):
                    proof = evidence(True, "Mac control state")
                elif "verified" not in result and "expected_effect_seen" in result:
                    observed = result["expected_effect_seen"] and not result.get("screen_changed_unexpectedly")
                    proof = evidence(observed, "Visual estimate of expected screen change")
                else:
                    proof = evidence(None, "Mac action sent without conclusive evidence")
                result = {**proof, **result}
            worked = result.get("ok") or result.get("escalated")
            # The session announces the actual result. Starting a second response here narrates the handoff.
            silent = (result.get("escalated") and not result.get("waiting_for_approval")) or result.get("result") in (LOOP_BUSY, NOT_CONFIRMED)
            return ToolOutcome(result, text, "ok" if worked else "denied", scheduling="silent" if silent else None)

        return run

    def asked(view: SessionView) -> str | None:
        if live.active or (view.user_input_age_s is not None and view.user_input_age_s <= USER_INPUT_WINDOW_S):
            return None
        return NO_USER_INPUT_REASON

    where_text = (
        " Use target (label or description) or element (#N from the latest list). Use current image pixels only as a fallback."
    )
    tools = [
        ("click", "Click a control once. For a context menu use button right. For a double click use double true." + where_text,
         _schema({**where, "button": {"type": "string", "enum": ["left", "right"]}, "double": {"type": "boolean"}, **common})),
        ("type_text", "Type text in the user's app. With element, target or x and y it clicks that field first; without, "
         "it types where the focus is.", _schema({"text": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT}, **where, **common}, ("text",))),
        ("press", 'Press keys in the user\'s app, e.g. "return", "cmd+s", "escape", "tab", "down".',
         _schema({"keys": {"type": "string", "minLength": 1, "maxLength": MAX_KEYS}, "repeat": {"type": "integer", "minimum": 1, "maximum": 20},
                  **({"app": _APP} if background else {}), **common}, ("keys",))),
        ("scroll", "Scroll in the user's app, at an element or point, or where the pointer is.",
         _schema({"direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                  "amount": {"type": "integer", "minimum": 1, "maximum": 25}, **where, **common}, ("direction",))),
        ("open_app",
         "Work in another app in the background: name it in app." if background else
         "Open an app (by name in app) or a web page (an https address in url), in front, to act in it.",
         _schema({"app": _APP} if background else {"app": _APP, "url": {"type": "string", "maxLength": 2000}})),
    ]
    return [
        Tool(
            name=name, description=description, parameters=parameters, handler=handler(name),
            # The result makes the model go on (the next step, or telling the user), after its spoken words.
            scheduling="when_idle", start_text="Acting in your app", deadline_s=DEADLINE_S, precondition=asked,
            max_concurrent=1, max_waiting=4,
        )
        for name, description, parameters in tools
    ]


def _check(kind: str, args: dict[str, Any]) -> None:
    """The arguments the schema promises; a model can still send others."""
    if kind == "type_text" and (not isinstance(args.get("text"), str) or not args["text"] or len(args["text"]) > MAX_TEXT):
        raise ToolFailure("text must be the text to type")
    if kind == "press" and (not isinstance(args.get("keys"), str) or not args["keys"].strip()):
        raise ToolFailure("keys must name the keys to press")
    if kind == "scroll" and args.get("direction") not in ("up", "down", "left", "right"):
        raise ToolFailure("direction must be up, down, left or right")
