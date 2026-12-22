"""Text rules of the local voice: what speech to text wrote, and what the ``say`` program reads aloud."""

from __future__ import annotations

import re

CODE_LEFT_OUT = "I left out some code."
MIN_SENTENCE_CHARS = 20  # a shorter piece is spoken together with the next one
LONG_SENTENCE_CHARS = 200  # a longer piece is cut at a comma or semicolon after this many characters
MAX_SENTENCE_CHARS = 300  # and never runs past this many without a cut at a space

# Words that speech-to-text models are known to write for noise or silence. The list is a guess, not measured.
NOISE_PHRASES = frozenset({"thank you", "thanks for watching", "thank you for watching", "you"})

_FENCED_CODE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_SAY_COMMAND = re.compile(r"\[\[.*?\]\]")  # say reads embedded commands such as [[volm 0]] between double brackets
_LINK = re.compile(r"\[([^\]\n]*)\]\([^)\n]*\)")
_STRONG = re.compile(r"\*\*|__")
_STAR_EMPHASIS = re.compile(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])")
_UNDERSCORE_EMPHASIS = re.compile(r"(?<![\w_])_(?=\S)(.+?)(?<=\S)_(?![\w_])")
_LINE_MARKER = re.compile(r"^[ \t]*(?:#+[ \t]*|[-*][ \t]+|\d+[.)][ \t]+)", re.MULTILINE)
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
_SPACES = re.compile(r"[ \t\f\v]+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")

_BLANK_AUDIO = re.compile(r"\[BLANK_AUDIO\]", re.IGNORECASE)
_SOUND_TAG = re.compile(r"\[([^\[\]]*)\]|\(([^()]*)\)")
_NOISE_EDGES = " \t\r\n.,!?;:'\"-…"


def spoken_text(text: str) -> str:
    """``text`` as plain spoken sentences: no markdown, no code, no emoji, no commands for ``say``."""
    text = _FENCED_CODE.sub(f"\n{CODE_LEFT_OUT}\n", text)
    text = _SAY_COMMAND.sub(" ", text).replace("[[", " ").replace("]]", " ")
    text = _LINK.sub(r"\1", text)
    text = text.replace("`", "")
    text = _LINE_MARKER.sub("", text)
    text = _STRONG.sub("", text)
    text = _STAR_EMPHASIS.sub(r"\1", text)
    text = _UNDERSCORE_EMPHASIS.sub(r"\1", text)
    text = _EMOJI.sub("", text)
    lines = (_SPACES.sub(" ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def sentences(text: str) -> list[str]:
    """``text`` cut into the pieces ``say`` speaks one at a time.

    Cuts after ``.``, ``!`` or ``?`` followed by white space, and at line breaks, so "3.5" stays whole.
    A piece under 20 characters joins the next one (the last one joins the one before it). A piece over
    200 characters is cut after its last comma or semicolon between characters 200 and 300; a piece over
    300 characters with no such mark is cut at its last space before character 300.
    """
    pieces = [p.strip() for p in _SENTENCE_END.split(text) if p.strip()]
    merged: list[str] = []
    carry = ""
    for piece in pieces:
        piece = f"{carry} {piece}" if carry else piece
        if len(piece) < MIN_SENTENCE_CHARS:
            carry = piece
            continue
        carry = ""
        merged.append(piece)
    if carry:
        if merged:
            merged[-1] = f"{merged[-1]} {carry}"
        else:
            merged.append(carry)
    result: list[str] = []
    for piece in merged:
        result.extend(_cut_long(piece))
    return result


_THOUGHT = re.compile(r"<think>.*?</think>", re.DOTALL)
_HIDDEN = re.compile(r"<(?:think|tool_call)\b")  # nothing from here on is spoken until the block is closed (or ever, for a call)
_OPEN_LIST_NUMBER = re.compile(r"(?:^|\n)[ \t]*\d+[.)]\s*\Z")


class SentenceStream:
    """An answer cut into the pieces to speak while the model still writes it. Close to what ``sentences`` of the
    ``spoken_text`` of the whole answer gives; only a short last piece is not joined to the one before it."""

    def __init__(self) -> None:
        self._raw = ""

    def feed(self, text: str) -> list[str]:
        """Take what the model just wrote; give the pieces that are complete now."""
        self._raw = _THOUGHT.sub("", self._raw + text)
        hidden = _HIDDEN.search(self._raw)
        seen = self._raw if hidden is None else self._raw[: hidden.start()]
        ready = 0
        for match in _SENTENCE_END.finditer(seen):
            head = seen[: match.end()]
            if head.count("```") % 2 or head.count("[[") > head.count("]]") or _OPEN_LIST_NUMBER.search(head):
                continue
            if len(spoken_text(seen[ready : match.end()])) >= MIN_SENTENCE_CHARS:
                ready = match.end()
        if not ready:
            return []
        done, self._raw = self._raw[:ready], self._raw[ready:]
        return sentences(spoken_text(done))

    def finish(self) -> list[str]:
        """The rest, once the model is done."""
        rest, self._raw = _HIDDEN.split(self._raw, maxsplit=1)[0], ""
        return sentences(spoken_text(rest))


def _cut_long(piece: str) -> list[str]:
    parts: list[str] = []
    while len(piece) > LONG_SENTENCE_CHARS:
        window = piece[:MAX_SENTENCE_CHARS]
        mark = max(window.rfind(",", LONG_SENTENCE_CHARS), window.rfind(";", LONG_SENTENCE_CHARS))
        if 0 <= mark < len(piece) - 1:
            cut = mark + 1
        elif len(piece) > MAX_SENTENCE_CHARS and (space := window.rfind(" ")) > 0:
            cut = space
        else:
            break
        head, piece = piece[:cut].strip(), piece[cut:].strip()
        parts.append(head)
    if piece:
        parts.append(piece)
    return parts


def clean_transcript(text: str) -> str:
    """Speech-to-text output without sound tags: ``[BLANK_AUDIO]``, "(coughs)", "[music]", music notes."""
    text = _BLANK_AUDIO.sub(" ", text)
    text = _SOUND_TAG.sub(_drop_short_tag, text)
    text = text.replace("♪", " ")
    return " ".join(text.split())


def _drop_short_tag(match: re.Match[str]) -> str:
    inner = match.group(1) if match.group(1) is not None else match.group(2)
    return " " if len(inner.split()) <= 3 else match.group(0)


def is_noise_phrase(text: str) -> bool:
    """True for words speech-to-text models write for noise ("thank you", "you"), or for no words at all."""
    return text.strip(_NOISE_EDGES).lower() in NOISE_PHRASES or not text.strip(_NOISE_EDGES)
