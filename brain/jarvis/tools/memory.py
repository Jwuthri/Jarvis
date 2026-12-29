"""The remember voice tool: stores one short fact the user asked Jarvis to remember.

Only a user who spoke or typed in the last USER_INPUT_WINDOW_S seconds can make Jarvis remember
something, as with run_task: text on a shared window alone must never write to memory. A fact that
looks like a secret (``MemoryStore.add`` raises LooksSecret) is refused, and so is a fact once the store is full.
The voice model has no tool to list or delete facts; the user does that in the client.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from jarvis.memory import FACT_MAX_CHARS, MAX_FACTS, LooksSecret, MemoryFact, MemoryFull, MemoryStore, neutral
from jarvis.tools.registry import SessionView, Tool, ToolFailure, ToolOutcome
from jarvis.tools.tasks import USER_INPUT_WINDOW_S

log = logging.getLogger(__name__)

NAME = "remember"
DEADLINE_S = 5.0  # a local file append
DESCRIPTION = (
    "Save one short fact for later sessions, only when the user asks you to remember something: a preference, "
    "a name, how they like things done. Write it in the user's words, at most "
    f"{FACT_MAX_CHARS} characters. Never save passwords, keys or other secrets."
)
PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "fact": {
            "type": "string",
            "minLength": 1,
            "maxLength": FACT_MAX_CHARS,
            "description": "The fact to remember, short and in the user's words.",
        },
    },
    "required": ["fact"],
    "additionalProperties": False,
}
START_TEXT = "Remembering"
OK_TEXT = "Remembered a fact"
NO_USER_INPUT_REASON = "I can only remember something right after the user asks me to. Ask the user what to remember."
SECRET_REASON = "Not saved: it looks like a secret, such as a password or a key. Secrets are never remembered."
FULL_REASON = (
    f"Not saved: the memory already holds {MAX_FACTS} facts. The user can delete facts in the memory panel."
)

OnAdded = Callable[[MemoryFact], Awaitable[None]]


def _user_asked_recently(view: SessionView) -> str | None:
    if view.temporary:
        return "Temporary chats cannot save memories."
    age = view.user_input_age_s
    if age is None or age > USER_INPUT_WINDOW_S:
        return NO_USER_INPUT_REASON
    return None


def remember_tool(store: MemoryStore, on_added: OnAdded, *, transcript: Callable[[], Awaitable[str]] | None = None) -> Tool:
    """The remember tool over ``store``. ``on_added`` runs after a fact is stored; the session sends
    "memory.added" from it."""

    async def handler(args: dict[str, Any]) -> ToolOutcome:
        if transcript:
            request = await transcript()
            if (re.match(r"\s*(?:please )?search (?:my )?(?:saved )?memor(?:y|ies) for\b", request, re.I)
                    and not re.search(r"\b(?:remember|save|store|update)\b", request, re.I)):
                raise ToolFailure("Memory search is read-only. Nothing saved. Answer using recall_memory.")
            if re.search(r"\b(?:local note|note (?:called|named)|pending lookup)\b", request, re.I):
                raise ToolFailure("Nothing remembered. Use note_save for named notes or defer_lookup for pending reads.")
        fact = args.get("fact")
        if not isinstance(fact, str) or not fact.strip():
            raise ToolFailure("the fact to remember was missing")
        if neutral(fact).startswith("Vocabulary correction: "):
            raise ToolFailure("Use correct_vocabulary with explicit approval for speech hints.")
        try:
            stored = store.add(fact)
        except LooksSecret:
            log.info("remember refused: the fact looks like a secret")
            return ToolOutcome({"refused": True, "reason": SECRET_REASON}, "Not saved: it looks like a secret", "denied")
        except MemoryFull:
            log.info("remember refused: the memory holds %d facts", MAX_FACTS)
            return ToolOutcome({"refused": True, "reason": FULL_REASON}, "Not saved: the memory is full", "denied")
        except ValueError as exc:
            raise ToolFailure(str(exc)) from None
        except OSError as exc:
            log.error("remember: the memory file could not be written (%s)", exc.strerror or type(exc).__name__)
            raise ToolFailure("the memory could not be saved") from None
        await on_added(stored)
        return ToolOutcome({"memory_id": stored.memory_id}, OK_TEXT)

    return Tool(
        name=NAME,
        description=DESCRIPTION,
        parameters=PARAMETERS,
        handler=handler,
        # The result waits for the spoken preamble of the call, then the model confirms in a few words.
        scheduling="when_idle",
        start_text=START_TEXT,
        deadline_s=DEADLINE_S,
        precondition=_user_asked_recently,
    )
