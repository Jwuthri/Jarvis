"""redact(text): credentials replaced by "[redacted]" in every tool result and every audit string.

The patterns are bounded so that no input can make a match take more than linear time: the worker's
tool results reach 40 KB, and a pattern that backtracks quadratically would stall the brain.

Two kinds of secret span lines: the body of a private key block, and the indented lines under a secret
key whose value starts on the next line (a YAML block scalar). ``LineRedactor`` carries that state
from line to line, so a tool that shows part of a file still redacts them when the line that opens
the block is not shown.
"""

from __future__ import annotations

import re

REDACTED = "[redacted]"

_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----")
_PEM_BLOCK = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----"
    # A block cut short by a line or size cap is redacted to the end of the text.
    r"(?:.*?-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----|.*\Z)",
    re.DOTALL,
)
_TOKENS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?<![A-Za-z0-9])[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])gh[poshur]_[A-Za-z0-9]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])glpat-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{30,}"),
    re.compile(r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{36}"),
    re.compile(r"xox[abprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])"),
]
# On a miss consume the rest of the first segment in one pass. Another "eyJ" inside it
# would meet the same dots with an even shorter header, so retrying it only adds work.
_JWT = re.compile(r"(eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]+)|eyJ[A-Za-z0-9_-]*")
_BEARER = re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/\-]{16,}=*")
# HTTP Basic credentials are base64 of "user:password". A plain word after "basic" ("basic usage") is
# kept: the value must hold a digit, "+", "/" or "=".
_BASIC = re.compile(r"(?i)(\bbasic\s+)([A-Za-z0-9+/]{8,}={0,2})(?![A-Za-z0-9+/=])")
# scheme://user:password@host: the password is replaced.
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]{0,30}://[^\s:/@]{0,200}:)[^\s/@]{1,200}(?=@)")
# key = value, key: value, "key": "value". The key name is kept, the value replaced. A name is a whole
# run of name characters (possessive and bounded, so the search stays linear), and it is a secret's
# name when it contains one of the words below anywhere, however long the rest of it is.
_ASSIGNMENT_NAME = re.compile(r"(?<![A-Za-z0-9_.\-])([A-Za-z0-9_.\-]{1,200}+)([\"']?[ \t]*(?:=(?!=)|:)[ \t]*)")
_SECRET_WORD = re.compile(r"(?i)api[_\-]?key|secret|token|passwd|password|pwd")
# A quoted value may hold escaped quotes; the two branches of each repetition start differently, so
# they cannot backtrack against each other.
_ASSIGNMENT_VALUE = re.compile(
    r"\"(?:[^\"\\\n]|\\.){1,500}\"|'(?:[^'\\\n]|\\.){1,500}'|[^\s,;\"']{1,500}"
)
_ALREADY_REDACTED = (REDACTED, f'"{REDACTED}"', f"'{REDACTED}'")
# A secret key with its value on the following, more indented lines: "password: |", "token: >-",
# or "secrets:" with nothing after it.
_BLOCK_KEY = re.compile(
    r"(?i)[ \t]*[\"']?[A-Za-z0-9_.\-]{0,40}(?:api[_\-]?key|secret|token|passwd|password|pwd)[A-Za-z0-9_.\-]{0,40}"
    r"[\"']?[ \t]*:[ \t]*(?:[|>][+\-0-9]{0,3})?[ \t]*(?:#.*)?"
)
# Long base64-like runs that mix upper case, lower case and digits: private key bodies and other
# high-entropy secrets that no prefix names. Hex digests (no upper case) are left alone, and so are
# paths, whose "/"-separated parts are short; a random base64 run almost always has a long part.
_BASE64_MIN_PART = 24
_BASE64_RUN = re.compile(r"(?<![A-Za-z0-9+/=_\-])[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=_\-])")


def _assignments(text: str) -> str:
    parts: list[str] = []
    done = 0  # text before this index is already in parts
    for name in _ASSIGNMENT_NAME.finditer(text):
        if name.start() < done or not _SECRET_WORD.search(name.group(1)):
            continue
        value = _ASSIGNMENT_VALUE.match(text, name.end())
        if value is None or value.group(0) in _ALREADY_REDACTED:
            continue
        parts.append(text[done : name.end()])
        parts.append(REDACTED)
        done = value.end()
    if not parts:
        return text
    parts.append(text[done:])
    return "".join(parts)


def _basic(match: re.Match[str]) -> str:
    value = match.group(2)
    if any(c.isdigit() or c in "+/=" for c in value):
        return match.group(1) + REDACTED
    return match.group(0)


def _base64_run(match: re.Match[str]) -> str:
    run = match.group(0)
    if max(len(part) for part in run.split("/")) < _BASE64_MIN_PART:
        return run
    if any(c.isupper() for c in run) and any(c.islower() for c in run) and any(c.isdigit() for c in run):
        return REDACTED
    return run


def _redact_line(text: str) -> str:
    """The patterns that a single line can show in full."""
    text = _PEM_BLOCK.sub(REDACTED, text)
    for pattern in _TOKENS:
        text = pattern.sub(REDACTED, text)
    text = _JWT.sub(lambda m: REDACTED if m[1] else m[0], text)
    text = _BEARER.sub(lambda m: m.group(1) + REDACTED, text)
    text = _BASIC.sub(_basic, text)
    text = _URL_USERINFO.sub(lambda m: m.group(1) + REDACTED, text)
    text = _assignments(text)
    return _BASE64_RUN.sub(_base64_run, text)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


class LineRedactor:
    """Redacts a text one line at a time. Every line must pass through ``line`` or ``skip``, in order."""

    def __init__(self) -> None:
        self._in_private_key = False
        self._block_indent: int | None = None  # the indentation of the secret key that opened a block

    def line(self, line: str) -> str:
        """``line`` (without its line break) redacted."""
        held = self._advance(line)
        return _redact_line(line) if held is None else held

    def skip(self, line: str) -> None:
        """Take ``line`` into account without redacting it: for lines that are not shown."""
        self._advance(line)

    def _advance(self, line: str) -> str | None:
        """Update the state for ``line``; the redacted line when it belongs to a block, else None."""
        if self._in_private_key:
            if _PEM_END.search(line):
                self._in_private_key = False
            return REDACTED
        if self._block_indent is not None:
            indent = _indent(line)
            if indent == len(line):
                return line  # a blank line inside the block
            if indent > self._block_indent:
                return line[:indent] + REDACTED
            self._block_indent = None
        if "-----BEGIN" in line:
            begin = _PEM_BEGIN.search(line)
            if begin is not None and _PEM_END.search(line, begin.end()) is None:
                self._in_private_key = True
                return _redact_line(line[: begin.start()]) + REDACTED
        if ":" in line and _BLOCK_KEY.fullmatch(line):
            self._block_indent = _indent(line)
        return None


def redact(text: str) -> str:
    text = _PEM_BLOCK.sub(REDACTED, text)
    lines = LineRedactor()
    return "\n".join(lines.line(line) for line in text.split("\n"))
