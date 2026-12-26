"""Match a named event in Apple Calendar's visible grid against the user's own words."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from jarvis.control.elements import Element

CALENDAR = "com.apple.iCal"
TEXT_ROLES = {"AXTextField", "AXSearchField", "AXTextArea", "AXComboBox"}


def _normal(text: str) -> str:
    return " ".join(text.casefold().split())


@dataclass(frozen=True)
class EventTarget:
    title: str
    date: str | None
    times: tuple[str, ...]
    calendar: str | None

    @classmethod
    def from_request(cls, request: str) -> EventTarget | None:
        """Only constrain direct, single-item requests explicitly referring to an on-screen event."""
        text = _normal(request)
        titles = re.findall(r'["“]([^"“”]+)["”]', text)
        if len(titles) != 1:
            return None
        words = re.sub(r'["“][^"“”]+["”]', "", text)
        if not re.search(r"\b(delete|remove)\b", words) or not re.search(r"\bcalendar\b", words):
            return None
        day = re.search(r"\b[a-z]+ \d{1,2}, \d{4}\b", words)
        times = re.findall(r"\b\d{1,2}:\d{2} [ap]m\b", words)
        visible = re.search(r"\b(visible|selected) (?:calendar )?(event|meeting|appointment)\b", words)
        if not visible and not (day and times and re.search(r"\b(event|meeting|appointment)\b", words)):
            return None
        calendar = re.search(r"\b(?:on|in) the ([\w -]+?) calendar\b", words)
        return cls(titles[0].strip(), day[0] if day else None, tuple(times), calendar[1] if calendar else None)

    @classmethod
    def named_in_view(cls, request: str, items: Sequence[Element]) -> EventTarget | None:
        """A spoken title typically has no quotation marks. Bind only a complete, literal title."""
        match = re.fullmatch(
            r"(?:(?:can|could|would) you )?(?:please )?(?:delete|remove) (?:the )?(.+?)(?: please)?[.?!]?",
            _normal(request),
        )
        if not match:
            return None
        target = cls(match[1].strip('"“”'), None, (), None)
        return target if any(item.calendar and target.matches(item.name) for item in items) else None

    def matches(self, description: object) -> bool:
        if not isinstance(description, str):
            return False
        title, sep, when = _normal(description).partition(". starts on ")
        if not sep or title != self.title:
            return False
        if self.date and not when.startswith(self.date + " at "):
            return False
        times = re.findall(r"\b\d{1,2}:\d{2} [ap]m\b", when)
        return tuple(times[:len(self.times)]) == self.times

    def unique(self, items: Sequence[Element]) -> Element | None:
        matches = [e for e in items if self.matches(e.name)]
        if len(matches) != 1:
            return None
        event = matches[0]
        if self.calendar and _normal(event.calendar or "") != self.calendar:
            return None
        return event

    def removed(self, before: Sequence[Element], after: Sequence[Element]) -> bool:
        """Only claim local removal when exactly one event disappeared with the rest of this grid intact."""
        event = self.unique(before)
        if not event or not event.calendar or any(self.matches(e.name) for e in after):
            return False
        remaining = Counter((e.calendar, e.name) for e in before if e.calendar)
        del remaining[event.calendar, event.name]
        # An empty window, missing AX tree or a changed view does not prove deletion.
        return bool(remaining) and remaining == Counter((e.calendar, e.name) for e in after if e.calendar)

    def focused(self, focus: tuple[object, ...] | None) -> bool:
        if not focus or focus[0] in TEXT_ROLES:
            return False
        # A container can expose its selected children in place of focusing the event.
        if len(focus) > 4:
            if len(focus) != 7 or focus[5] != 1 or not isinstance(focus[6], tuple):
                return False
            focus = focus[6]
        return len(focus) == 4 and focus[0] not in TEXT_ROLES and self.matches(focus[3])
