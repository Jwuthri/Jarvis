"""The guards of control jobs: the deny list of applications, the takeover distance and the limits.

The job loop checks every guard itself immediately before each input action, so the model cannot skip
one. The bundle ids are the ones these applications are known to use; not every one was checked
against an installed application, so run ``tests/live/control_selftest.py`` on your own machine: it
reports each listed application it finds.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

DENIED_APPS: Mapping[str, str] = MappingProxyType({
    # Terminals: typing there runs commands outside every sandbox.
    "com.apple.Terminal": "Terminal",
    "com.googlecode.iterm2": "iTerm2",
    "dev.warp.Warp-Stable": "Warp",
    "net.kovidgoyal.kitty": "kitty",
    "org.alacritty": "Alacritty",
    "com.mitchellh.ghostty": "Ghostty",
    "com.github.wez.wezterm": "WezTerm",
    "co.zeit.hyper": "Hyper",
    # Password stores.
    "com.apple.keychainaccess": "Keychain Access",
    "com.apple.Passwords": "Passwords",
    "com.1password.1password": "1Password",
    "com.agilebits.onepassword7": "1Password 7",
    "com.bitwarden.desktop": "Bitwarden",
    "com.lastpass.LastPass": "LastPass",
    "com.dashlane.Dashlane": "Dashlane",
    # System control and automation.
    "com.apple.systempreferences": "System Settings",
    "com.apple.ScriptEditor2": "Script Editor",
    "com.apple.Automator": "Automator",
    "com.apple.shortcuts": "Shortcuts",
    "com.apple.ActivityMonitor": "Activity Monitor",
    # Editors and agents with a built-in terminal or command runner: typing there can run commands too.
    "com.anthropic.claudefordesktop": "Claude",
    "com.microsoft.VSCode": "Visual Studio Code",
    "dev.zed.Zed": "Zed",
    # Local model servers: their settings decide what leaves this Mac. These two bundle ids are not
    # checked against the installed apps yet.
    "com.electron.ollama": "Ollama",
    "ai.elementlabs.lmstudio": "LM Studio",
})

TAKEOVER_DISTANCE_PT = 8.0
TAKEOVER_REASON = "you moved the mouse"


def deny_list(allowed: Iterable[str] = ()) -> frozenset[str]:
    """The denied bundle ids without those in ``allowed`` (the --control-allow-app values).

    Raises ValueError for an id that is not on the list, so a typo cannot pass unnoticed.
    """
    allowed = set(allowed)
    unknown = sorted(allowed - DENIED_APPS.keys())
    if unknown:
        raise ValueError(f"not on the control deny list: {', '.join(unknown)}")
    return frozenset(DENIED_APPS.keys() - allowed)


def app_refusal(bundle_id: str | None, denied: frozenset[str]) -> str | None:
    """Why an input action is refused while ``bundle_id`` is frontmost, or None when it is allowed."""
    if bundle_id is None:
        return "Jarvis could not tell which application is in front, so it does not use the mouse or keyboard now"
    if bundle_id in denied:
        return f"Jarvis does not use the mouse or keyboard while {DENIED_APPS[bundle_id]} ({bundle_id}) is in front"
    return None


@dataclass(frozen=True, slots=True)
class ControlLimits:
    """The limits of one control job. Input actions are moves, clicks, drags, scrolls, typing and key presses."""

    max_actions: int = 50
    wall_clock_s: float = 600.0
    max_input_tokens: int = 800_000  # input, cache-write and cache-read tokens over the whole job
    min_action_interval_s: float = 0.15
    # A turn carries every screenshot of the job so far, so it is given longer than a read job's turn.
    call_timeout_s: float = 60.0
    max_wait_s: float = 30.0  # the longest single wait the model may ask for
    max_type_chars: int = 1000  # the longest text one type action may hold
