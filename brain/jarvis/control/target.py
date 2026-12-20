"""The one app a control job in background mode works in.

The target is chosen when the job is asked for, before the user allows it, so the Allow card can name
it: the app named in the request, or the app in front. Choosing reads only; an app that is not running
is opened (without coming to the front) only once the job is allowed.
"""

from __future__ import annotations

from dataclasses import dataclass


class TargetError(Exception):
    """No target app can be used. ``reason`` is short and safe to show to the user and the voice model."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ControlTarget:
    """``bundle_id`` and display ``name`` of the app; ``pid`` while it runs, None when it must be opened."""

    bundle_id: str
    name: str
    pid: int | None = None
