"""Key names for control jobs: the model's key and modifier names, their macOS virtual key codes, and
the combinations Jarvis refuses.

The computer use tool names keys the way xdotool does ("Return", "ctrl+s", "alt+Tab"), joined with
"+"; modifiers are "shift", "ctrl", "alt" and "super", and the Mac names "cmd", "command", "option"
and "control" are accepted as well. Names are compared without case. "Delete" is the key that deletes
forwards, as in xdotool; "BackSpace" is the Mac's delete key.

Key codes are the kVK_* constants of HIToolbox/Events.h (Carbon). The letter, digit and punctuation
codes are positions on an ANSI keyboard, so with another layout a shortcut may land on a different
character; typed text does not depend on the layout (see ``macos``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Modifier = Literal["shift", "ctrl", "alt", "cmd"]

MODIFIER_NAMES: dict[str, Modifier] = {
    "shift": "shift",
    "ctrl": "ctrl", "control": "ctrl",
    "alt": "alt", "option": "alt", "opt": "alt",
    "super": "cmd", "cmd": "cmd", "command": "cmd", "meta": "cmd",
}

# kVK_Shift, kVK_Control, kVK_Option, kVK_Command (Events.h).
MODIFIER_KEY_CODES: dict[Modifier, int] = {"shift": 0x38, "ctrl": 0x3B, "alt": 0x3A, "cmd": 0x37}

_LETTERS = {
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06, "x": 0x07, "c": 0x08,
    "v": 0x09, "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10, "t": 0x11, "o": 0x1F,
    "u": 0x20, "i": 0x22, "p": 0x23, "l": 0x25, "j": 0x26, "k": 0x28, "n": 0x2D, "m": 0x2E,
}
_DIGITS = {"1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17, "9": 0x19, "7": 0x1A, "8": 0x1C, "0": 0x1D}
_PUNCTUATION = {
    "=": 0x18, "equal": 0x18, "-": 0x1B, "minus": 0x1B, "]": 0x1E, "bracketright": 0x1E, "[": 0x21,
    "bracketleft": 0x21, "'": 0x27, "apostrophe": 0x27, "quote": 0x27, ";": 0x29, "semicolon": 0x29,
    "\\": 0x2A, "backslash": 0x2A, ",": 0x2B, "comma": 0x2B, "/": 0x2C, "slash": 0x2C, ".": 0x2F,
    "period": 0x2F, "`": 0x32, "grave": 0x32,
}
_NAMED = {
    "return": 0x24, "enter": 0x24, "tab": 0x30, "space": 0x31, "backspace": 0x33, "escape": 0x35,
    "esc": 0x35, "delete": 0x75, "home": 0x73, "end": 0x77, "page_up": 0x74, "pageup": 0x74, "prior": 0x74,
    "page_down": 0x79, "pagedown": 0x79, "next": 0x79, "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E,
    "f1": 0x7A, "f2": 0x78, "f3": 0x63, "f4": 0x76, "f5": 0x60, "f6": 0x61, "f7": 0x62, "f8": 0x64,
    "f9": 0x65, "f10": 0x6D, "f11": 0x67, "f12": 0x6F,
}
KEY_CODES: dict[str, int] = {**_LETTERS, **_DIGITS, **_PUNCTUATION, **_NAMED}
# Canonical names, so "Enter" and "Return" or "esc" and "Escape" are one key when a rule compares them.
_CANONICAL = {"enter": "return", "esc": "escape", "pageup": "page_up", "prior": "page_up", "pagedown": "page_down", "next": "page_down"}

# Power, eject, sleep and log-out keys have no key code here; they are named so that a refusal says why.
_SYSTEM_KEYS = frozenset({
    "power", "poweroff", "xf86poweroff", "eject", "xf86eject", "sleep", "xf86sleep", "xf86logoff", "logoff",
    "xf86screensaver", "lock",
})

# Combinations that log out, lock the screen or force-quit (macOS keyboard shortcuts): refused when the
# combination holds at least these modifiers with this key. Restart and shut down need the power or eject
# key, which is refused by name.
FORBIDDEN: tuple[tuple[frozenset[Modifier], str, str], ...] = (
    (frozenset({"cmd", "shift"}), "q", "log out"),
    (frozenset({"cmd", "ctrl"}), "q", "lock the screen"),
    (frozenset({"cmd", "alt"}), "escape", "force-quit applications"),
)

# Shortcuts that act outside the one app a background job works in, or take the app or its window away
# from the job: refused in background mode on top of FORBIDDEN, with the same "at least these modifiers"
# rule. Events posted to one process may never reach the system's own shortcuts; they are refused anyway.
BACKGROUND_FORBIDDEN: tuple[tuple[frozenset[Modifier], str, str], ...] = (
    (frozenset({"cmd"}), "tab", "switch apps"),
    (frozenset({"cmd"}), "space", "open Spotlight"),
    (frozenset({"ctrl"}), "space", "change the input source"),
    (frozenset({"cmd"}), "q", "quit the app"),
    (frozenset({"cmd"}), "h", "hide the app"),
    (frozenset({"cmd"}), "m", "minimise the window"),
    (frozenset({"cmd", "alt"}), "d", "show or hide the Dock"),
    *((frozenset({"cmd", "shift"}), digit, "take a screenshot or a recording") for digit in ("3", "4", "5", "6")),
    *((frozenset({"ctrl"}), arrow, "switch spaces or open Mission Control") for arrow in ("left", "right", "up", "down")),
    *((frozenset({"ctrl"}), digit, "switch spaces") for digit in "123456789"),
    *((frozenset({"ctrl"}), key, "move the keyboard to the menu bar or the Dock") for key in ("f2", "f3")),
    (frozenset({"ctrl", "cmd"}), "f", "move the window to a full-screen space"),
    *((frozenset(), key, "open Mission Control, Launchpad or the desktop") for key in ("f3", "f4", "f11")),
)


def background_refusal(combo: KeyCombo) -> str | None:
    """Why ``combo`` is refused in background mode, or None. The message holds parsed key names only."""
    for needed, key, effect in BACKGROUND_FORBIDDEN:
        if combo.key == key and needed <= combo.modifiers:
            return f"Jarvis does not press {'+'.join(combo.names)} in the background: it would {effect}"
    return None


SHOWN_NAME_CHARS = 20
# The refusals as logged: they never hold the model's text.
NOT_A_MODIFIER = "a modifier that is not a modifier key"
UNKNOWN_KEY = "a key name Jarvis does not know"
NOT_A_COMBINATION = "a malformed key combination"


class KeyRefused(ValueError):
    """A key name or combination that Jarvis cannot press.

    The message may quote the model's text, so it goes only back to the model. ``logged`` is the same
    refusal without anything the model wrote, for the audit log and the brain's log: a model sometimes
    sends the words it means to type as a key name.
    """

    def __init__(self, message: str, logged: str | None = None) -> None:
        super().__init__(message)
        self.logged = message if logged is None else logged


class ForbiddenKey(KeyRefused):
    """A key or combination Jarvis refuses to press: it would log out, lock, restart, shut down or force-quit."""


@dataclass(frozen=True, slots=True)
class KeyCombo:
    """Modifiers held while ``key`` is pressed. ``key`` is a canonical name; it may be a modifier itself."""

    modifiers: frozenset[Modifier]
    key: str
    code: int

    @property
    def names(self) -> list[str]:
        """The pressed keys for the audit line, modifiers first in a fixed order."""
        return [*(name for name in ("ctrl", "alt", "shift", "cmd") if name in self.modifiers), self.key]


def parse_modifiers(text: object) -> frozenset[Modifier]:
    """The modifiers of a click or scroll ("shift", "ctrl+shift"); an absent value holds none."""
    if text is None:
        return frozenset()
    if not isinstance(text, str) or not text.strip():
        raise KeyRefused("the modifiers must be key names such as shift or ctrl+shift")
    modifiers = set()
    for part in _parts(text):
        if part not in MODIFIER_NAMES:
            raise KeyRefused(f"{_show(part)} is not a modifier key; use shift, ctrl, alt or cmd", NOT_A_MODIFIER)
        modifiers.add(MODIFIER_NAMES[part])
    return frozenset(modifiers)


def parse_combo(text: object) -> KeyCombo:
    """A key or "+"-joined combination. Raises KeyRefused for an unknown key or a refused combination."""
    if not isinstance(text, str) or not text.strip():
        raise KeyRefused("the key must be a key name such as Return or a combination such as cmd+c")
    parts = _parts(text)
    for part in parts:
        if part in _SYSTEM_KEYS:
            raise ForbiddenKey(f"Jarvis does not press {_show(part)}: power, eject, sleep and lock keys are refused")
    *held, last = parts
    modifiers: set[Modifier] = set()
    for part in held:
        if part not in MODIFIER_NAMES:
            raise KeyRefused(
                f"{_show(part)} is not a modifier key; in a combination every key but the last must be shift, ctrl, alt or cmd",
                NOT_A_MODIFIER,
            )
        modifiers.add(MODIFIER_NAMES[part])
    if last in MODIFIER_NAMES:
        modifier = MODIFIER_NAMES[last]
        combo = KeyCombo(frozenset(modifiers - {modifier}), modifier, MODIFIER_KEY_CODES[modifier])
    elif last in KEY_CODES:
        combo = KeyCombo(frozenset(modifiers), _CANONICAL.get(last, last), KEY_CODES[last])
    else:
        raise KeyRefused(f"Jarvis cannot press the key {_show(last)}", UNKNOWN_KEY)
    for needed, key, effect in FORBIDDEN:
        if combo.key == key and needed <= combo.modifiers:
            raise ForbiddenKey(f"Jarvis does not press {'+'.join(combo.names)}: it would {effect}")
    return combo


def _parts(text: str) -> list[str]:
    # "ctrl++" and "+" name the plus key, which has no key code of its own; they fail as empty parts.
    parts = [part.strip().casefold() for part in text.split("+")]
    if any(not part for part in parts):
        raise KeyRefused(f"{_show(text)} is not a key combination", NOT_A_COMBINATION)
    return parts


def _show(name: str) -> str:
    """A name from the model, quoted and cut short for an error message."""
    return repr(name[:SHOWN_NAME_CHARS])
