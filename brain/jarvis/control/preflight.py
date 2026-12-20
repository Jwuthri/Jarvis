"""The start-up preflight of control jobs: they are offered only when every check passes. Fail closed.

Checks, in order: the brain was started with --allow-control; it runs on macOS; screencapture, sips
and lsappinfo exist (and open in background mode); Screen Recording is already granted to this
process; and in drive and background mode, Accessibility too. A dry run posts no input event, so it
does not need Accessibility. The permissions
are read without prompting (CGPreflightScreenCaptureAccess, AXIsProcessTrusted), so the preflight
never opens a macOS permission dialog: the user grants them in System Settings, then restarts the
brain.
"""

from __future__ import annotations

import logging
import os
import platform
from dataclasses import dataclass
from typing import Protocol

from jarvis.control.dry_run import DEFAULT_CONTROL_MODE, MODE_NAMES, ControlMode
from jarvis.control.macos import SYSTEM_TOOLS, QuartzReader

# Background mode also opens a target app that is not running, with open -g.
OPEN_TOOL = "/usr/bin/open"

log = logging.getLogger(__name__)

PRIVACY_PANE = "System Settings > Privacy & Security"


@dataclass(frozen=True, slots=True)
class ControlStatus:
    """Whether control jobs are offered, in which mode, and why not."""

    on: bool
    reason: str  # what passed when on, what failed when off
    mode: ControlMode = DEFAULT_CONTROL_MODE

    def log_line(self) -> str:
        if not self.on:
            return f"control OFF: {self.reason}"
        return f"control ON ({MODE_NAMES[self.mode]}): {self.reason}"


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
    """The real checks, all reads. The frameworks are loaded only when the earlier checks passed, so other
    systems never load them."""

    def __init__(self) -> None:
        self._quartz: QuartzReader | None = None

    def system(self) -> str:
        return platform.system()

    def tool_exists(self, path: str) -> bool:
        return os.path.isfile(path) and os.access(path, os.X_OK)

    def screen_capture_granted(self) -> bool:
        return self._load().screen_capture_granted()

    def accessibility_granted(self) -> bool:
        return self._load().accessibility_granted()

    def _load(self) -> QuartzReader:
        if self._quartz is None:
            self._quartz = QuartzReader()
        return self._quartz


def preflight(*, enabled: bool, mode: ControlMode = DEFAULT_CONTROL_MODE, probe: Probe | None = None) -> ControlStatus:
    """The control status of this brain in ``mode``; log ``status.log_line()`` once at start-up."""
    if not enabled:
        return ControlStatus(False, "not enabled (start the brain with --allow-control)", mode)
    probe = MacProbe() if probe is None else probe
    try:
        system = probe.system()
        if system != "Darwin":
            return ControlStatus(False, f"control jobs need macOS, this is {system or 'an unknown system'}", mode)
        tools = SYSTEM_TOOLS + ((OPEN_TOOL,) if mode == "background" else ())
        missing = [path for path in tools if not probe.tool_exists(path)]
        if missing:
            return ControlStatus(False, f"missing {', '.join(missing)}", mode)
        if not probe.screen_capture_granted():
            return ControlStatus(False, f"Screen Recording is not granted to this process ({PRIVACY_PANE} > Screen Recording)", mode)
        if mode in ("drive", "background") and not probe.accessibility_granted():
            return ControlStatus(False, f"Accessibility is not granted to this process ({PRIVACY_PANE} > Accessibility)", mode)
    except (OSError, AttributeError) as exc:
        # OSError: a framework could not be loaded; AttributeError: a function is missing from it.
        log.exception("the control preflight failed")
        return ControlStatus(False, f"the macOS checks could not run ({type(exc).__name__})", mode)
    if mode == "drive":
        return ControlStatus(True, "Screen Recording and Accessibility granted; screencapture, sips and lsappinfo found", mode)
    if mode == "background":
        return ControlStatus(True, "Screen Recording and Accessibility granted; screencapture, sips, lsappinfo and open found", mode)
    return ControlStatus(
        True, "Screen Recording granted (a dry run does not need Accessibility); screencapture, sips and lsappinfo found", mode
    )
