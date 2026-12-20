"""The start-up preflight of control jobs: they are offered only when every check passes. Fail closed.

Checks, in order: the brain was started with --allow-control; it runs on macOS; screencapture, sips
and lsappinfo exist; Screen Recording and Accessibility are already granted to this process. The
permissions are read without prompting (CGPreflightScreenCaptureAccess, AXIsProcessTrusted), so the
preflight never opens a macOS permission dialog: the user grants them in System Settings, then
restarts the brain.
"""

from __future__ import annotations

import logging
import os
import platform
from dataclasses import dataclass
from typing import Protocol

from jarvis.control.macos import SYSTEM_TOOLS, Quartz

log = logging.getLogger(__name__)

PRIVACY_PANE = "System Settings > Privacy & Security"


@dataclass(frozen=True, slots=True)
class ControlStatus:
    """Whether control jobs are offered, and why not."""

    on: bool
    reason: str  # what passed when on, what failed when off

    def log_line(self) -> str:
        return f"control {'ON' if self.on else 'OFF'}: {self.reason}"


class Probe(Protocol):
    def system(self) -> str:
        """platform.system()"""
        ...

    def tool_exists(self, path: str) -> bool:
        ...

    def screen_capture_granted(self) -> bool:
        ...

    def accessibility_granted(self) -> bool:
        ...


class MacProbe:
    """The real checks. Quartz is loaded only when the earlier checks passed, so other systems never load it."""

    def __init__(self) -> None:
        self._quartz: Quartz | None = None

    def system(self) -> str:
        return platform.system()

    def tool_exists(self, path: str) -> bool:
        return os.path.isfile(path) and os.access(path, os.X_OK)

    def screen_capture_granted(self) -> bool:
        return self._load().screen_capture_granted()

    def accessibility_granted(self) -> bool:
        return self._load().accessibility_granted()

    def _load(self) -> Quartz:
        if self._quartz is None:
            self._quartz = Quartz()
        return self._quartz


def preflight(*, enabled: bool, probe: Probe | None = None) -> ControlStatus:
    """The control status of this brain; log ``status.log_line()`` once at start-up."""
    if not enabled:
        return ControlStatus(False, "not enabled (start the brain with --allow-control)")
    probe = MacProbe() if probe is None else probe
    try:
        system = probe.system()
        if system != "Darwin":
            return ControlStatus(False, f"control jobs need macOS, this is {system or 'an unknown system'}")
        missing = [path for path in SYSTEM_TOOLS if not probe.tool_exists(path)]
        if missing:
            return ControlStatus(False, f"missing {', '.join(missing)}")
        if not probe.screen_capture_granted():
            return ControlStatus(False, f"Screen Recording is not granted to this process ({PRIVACY_PANE} > Screen Recording)")
        if not probe.accessibility_granted():
            return ControlStatus(False, f"Accessibility is not granted to this process ({PRIVACY_PANE} > Accessibility)")
    except (OSError, AttributeError) as exc:
        # OSError: a framework could not be loaded; AttributeError: a function is missing from it.
        log.exception("the control preflight failed")
        return ControlStatus(False, f"the macOS checks could not run ({type(exc).__name__})")
    return ControlStatus(True, "Screen Recording and Accessibility granted; screencapture, sips and lsappinfo found")
