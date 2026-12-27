"""Reset and scoring rules for the 100-command Mac click benchmark.

Keep these functions independent of the controller. Only the fixture driver sees the goals.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

State = str | dict[str, float | None]


def check_reset(app: str, goals: Sequence[str], state: State) -> None:
    """Reject partial resets before sending text or audio to the model."""
    if app == "Calculator":
        expected = "5" if goals[0] in ("Clear", "Delete", "0") else "0"
        valid = state == expected
    elif not isinstance(state, dict):
        valid = False
    elif app == "Preview":
        valid = (state.get("Markup") == state.get("highlight") == 0
                 and abs((state.get("width") or 0) - 506.67) < 0.25)
    elif app == "TextEdit":
        active = "align right" if goals[0] == "align left" else "align left"
        valid = len(state) == 8 and state.get(active) == 1 and all(v == int(k == active) for k, v in state.items())
    elif app in ("Google Chrome", "Safari"):
        valid = len(state) == 19 and all(v == 0 for v in state.values())
    elif app == "Finder":
        valid = state == {"Group": 0, "column view": 0}
    else:
        raise ValueError(f"Unknown fixture {app}")
    if isinstance(state, dict):
        valid = valid and all(goal in ("zoom in", "zoom out") or state.get(goal) == 0 for goal in goals)
    if not valid:
        raise ValueError(f"{app} fixture did not reset")


def reserve(directory: Path, command: int, build: str, app: str, goals: Sequence[str], state: State) -> None:
    """Run under the serial driver lock. Never resubmit a trial after a timeout or crash."""
    check_reset(app, goals, state)
    if build != "before":
        reference = json.loads((directory / "out" / f"{command}-before.json").read_text())
        if (app, list(goals), state) != (reference["app"], reference["goals"], reference["before"]):
            raise ValueError(f"Changed starting state for command {command}")
    (directory / f"{command}-{build}.submitted").touch(exist_ok=False)


def reached(goals: Sequence[str], before: State, after: State) -> bool:
    if isinstance(before, str):
        expected = "0" if goals[0] in ("Clear", "Delete") else before.lstrip("0") + "".join(goals)
        return after == expected
    if not isinstance(after, dict):
        return False
    for goal in goals:
        if goal in ("zoom in", "zoom out"):
            old, new = before.get("width"), after.get("width")
            if old is None or new is None or (new - old) * (1 if goal == "zoom in" else -1) <= 0:
                return False
        elif before.get(goal) != 0 or after.get(goal) != 1:
            return False
    return True


def extra_activations(row: dict[str, str]) -> list[str]:
    """Flag controls that became active without being requested, independently of the press log."""
    before, after = json.loads(row["state_before"]), json.loads(row["state_after"])
    if not isinstance(before, dict) or not isinstance(after, dict):
        return []
    goals = row["expected"].split("|")
    return sorted(k for k, value in after.items() if k not in goals and before.get(k) == 0 and value == 1)


def check_result(row: dict[str, str]) -> None:
    """Recompute the action score from the exported activation log and independent end readings."""
    before, after = json.loads(row["state_before"]), json.loads(row["state_after"])
    goals = row["expected"].split("|")
    check_reset(row["app"], goals, before)
    correct = (row["activated"] == row["expected"] and row["settled"] == "1"
               and reached(goals, before, after) and row["interrupted"] == "0")
    if int(row["correct_change"]) != correct or not 0 <= int(row["clean"]) <= int(row["correct_ack"]) <= correct:
        raise ValueError(f"Inconsistent score for command {row['command']} in {row['build']}")
