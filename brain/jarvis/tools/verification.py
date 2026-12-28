"""Session-local evidence. A check may observe an action again, never perform it again."""
from __future__ import annotations

import asyncio
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from jarvis.tools.automation import action, string
from jarvis.tools.registry import Tool, ToolFailure, ToolOutcome


@dataclass(frozen=True)
class Observation:
    matched: bool | None
    state: dict[str, bool | None]


Probe = Callable[[], Awaitable[bool | None | Observation]]
Result = dict[str, Any]


def evidence(matched: bool | None, check: str) -> Result:
    status = "unknown" if matched is None else "verified" if matched else "mismatch"
    result = {"verified": matched is True, "verification": {"status": status, "check": check}}
    if not matched:
        result["guidance"] = "Report uncertainty or mismatch. Inspect the state before any retry."
    return result


class Verifier:
    """Retain the last 24 read-only checks for at most two minutes."""
    def __init__(self) -> None:
        self._generation = 0
        self._checks: OrderedDict[str, tuple[float, str, Probe]] = OrderedDict()

    def clear(self) -> None:
        self._generation += 1
        self._checks.clear()

    def tools(self) -> list[Tool]:
        return [action(self.run, "verify_action", "Check a filled field, checkbox or Mac state again using its verification_id. "
                       "Never repeats the original action.", {"verification_id": string(32)}, "verification_id")]

    def _expire(self) -> None:
        now = time.monotonic()
        while self._checks and next(iter(self._checks.values()))[0] <= now:
            self._checks.popitem(last=False)

    async def check(self, label: str, probe: Probe, *, settle: float = 0, retain: bool = True) -> Result:
        generation = self._generation
        deadline = time.monotonic() + settle
        try:
            async with asyncio.timeout(settle + 3):
                while True:
                    reading = await probe()
                    matched = reading.matched if isinstance(reading, Observation) else reading
                    if matched or time.monotonic() >= deadline:
                        break
                    await asyncio.sleep(.12)
        except Exception:
            reading = matched = None
        result = evidence(matched, label)
        if isinstance(reading, Observation):
            result["observed"] = reading.state
        if retain and generation == self._generation:
            self._expire()
            key = secrets.token_hex(6)
            self._checks[key] = (time.monotonic() + 120, label, probe)
            asyncio.get_running_loop().call_later(120, self._checks.pop, key, None)
            if len(self._checks) > 24:
                self._checks.popitem(last=False)
            result["verification_id"] = key
            result["recheck_tool"] = "verify_action"
        return result

    async def run(self, name: str, args: Result) -> ToolOutcome:
        self._expire()
        key = args["verification_id"]
        if key not in self._checks:
            raise ToolFailure("No current check for that action. Inspect the target again.")
        _, label, probe = self._checks[key]
        result = await self.check(label, probe, retain=False)
        return ToolOutcome({**result, "verification_id": key}, "State checked")
