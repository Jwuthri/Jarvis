"""The heard turns of a live run, in memory only, and the replay line that gives them to a new provider conversation.

A heard turn is a final transcript of the user, typed user text, the words of Jarvis that the user
heard (only the heard words of a cut reply; the text of a reply without audio, which the client shows
at once), or a job notice. When a provider conversation starts
over inside a live run (a reconnect that lost the context, a wake from standby, a resume after a
spending cap), the session records ``replay_text`` for the model as a silent context line, so it can
go on from what the user actually heard. Every turn is quoted with ``quotable``: brackets and quotes
in a transcript, a file or the worker's summary can never forge a brain marker or end the quotation.
Nothing here is written to disk or to a log.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Literal

from jarvis.tools.tasks import quotable

REPLAY_HEADER = "[earlier in this conversation, heard words only]"
REPLAY_TURNS = 10  # the newest turns the replay can hold
REPLAY_MAX_CHARS = 1500  # the whole replay line, header included
# The turns kept for the next summary: about an hour of busy talk. Older ones are dropped first.
SEGMENT_TURNS_KEPT = 500

TurnRole = Literal["user", "jarvis", "job"]
_SPEAKER: dict[TurnRole, str] = {"user": "User", "jarvis": "Jarvis", "job": "Job notice"}


@dataclass(frozen=True, slots=True)
class HeardTurn:
    role: TurnRole
    text: str


class TurnLog:
    """The heard turns: the newest ``recent`` ones for a replay, and those since the last ``take_segment``
    for a summary of the run."""

    def __init__(self, *, recent: int = REPLAY_TURNS, segment_kept: int = SEGMENT_TURNS_KEPT) -> None:
        if recent <= 0 or segment_kept <= 0:
            raise ValueError(f"recent and segment_kept must be positive, got {recent} and {segment_kept}")
        self._recent: deque[HeardTurn] = deque(maxlen=recent)
        self._segment: deque[HeardTurn] = deque(maxlen=segment_kept)

    def add(self, role: TurnRole, text: str) -> None:
        """Record one turn; a text with no words (a reply cut before its first word) is not a turn."""
        text = text.strip()
        if not text:
            return
        turn = HeardTurn(role, text)
        self._recent.append(turn)
        self._segment.append(turn)

    def recent(self) -> tuple[HeardTurn, ...]:
        """The newest turns, oldest first."""
        return tuple(self._recent)

    def restore(self, turns: list[HeardTurn]) -> None:
        """Seed a resumed chat without summarizing old turns again."""
        self._recent.extend(turns)

    def take_segment(self) -> tuple[HeardTurn, ...]:
        """The turns since the last call, oldest first; the next call starts empty. The recent turns stay."""
        turns = tuple(self._segment)
        self._segment.clear()
        return turns


def replay_text(turns: tuple[HeardTurn, ...], *, max_chars: int = REPLAY_MAX_CHARS) -> str | None:
    """The replay line for ``turns``: the header, then one quoted line per turn, oldest first.

    The oldest turns are left out until the whole text fits in ``max_chars``. None when no turn fits.
    """
    lines: list[str] = []
    size = len(REPLAY_HEADER)
    for turn in reversed(turns):
        line = f'{_SPEAKER[turn.role]}: "{quotable(turn.text)}"'
        if size + 1 + len(line) > max_chars:
            break
        lines.append(line)
        size += 1 + len(line)
    if not lines:
        return None
    return "\n".join([REPLAY_HEADER, *reversed(lines)])
