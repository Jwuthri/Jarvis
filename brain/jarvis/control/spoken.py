"""Conservative English homophone checks against the current control list."""

from __future__ import annotations

import re
from functools import lru_cache

from jarvis import decide
from jarvis.control.elements import ElementTable


@lru_cache(maxsize=1)
def _dictionary() -> bytes:
    # Cache public pronunciation data only. Never cache a user's words or screen labels.
    import cmudict

    with cmudict.dict_stream() as stream:
        return stream.read()


def spoken_matches(description: str, table: ElementTable) -> list[int]:
    """Return all identical pronunciations. Never guess with edit distance or phonetic prefixes."""
    match = re.fullmatch(r"(?:the )?([a-z]{3,32}) (button|checkbox|icon)", description.casefold())
    if not match:
        return []
    word = match[1]
    labels = {n: element.name.casefold() for n, (element, _) in table.items.items()}
    if word in labels.values():
        return []
    vocabulary = {name for name in labels.values() if re.fullmatch("[a-z]{2,32}", name)}
    if not vocabulary:
        return []
    pattern = rb"^(" + b"|".join(name.encode("ascii") for name in vocabulary | {word}) + rb")(?:\(\d+\))? ([^#\r\n]+)"
    sounds: dict[str, set[bytes]] = {}
    for token, phones in re.findall(pattern, _dictionary(), re.MULTILINE):
        sounds.setdefault(token.decode("ascii"), set()).add(phones.strip())
    # A word with multiple pronunciations supplies insufficient evidence.
    if len(sounds.get(word, ())) != 1:
        return []
    return [n for n, name in labels.items() if sounds.get(name) == sounds[word]]


def reversible_match(table: ElementTable, number: int) -> bool:
    """A correction is eligible only for a visible switch whose state can be read."""
    element = table.items[number][0]
    return (element.role == "AXCheckBox" and element.checked is not None
            and decide.risk_level("click " + element.name) == 0)


def inflected_checkboxes(description: str, table: ElementTable, proposed: str = "") -> list[int]:
    """Candidates for a second opinion on a spoken checkbox name with a dropped ending."""
    match = re.fullmatch(r"(?:the )?([a-z]{4,30}) (checkbox|button|icon)", description.casefold())
    if not match:
        return []
    word = match[1]
    names = {n: e.name.casefold() for n, (e, _) in table.items.items()}
    if word in names.values() or decide.risk_level("click " + word):
        return []
    endings = {"s", "d" if word.endswith("e") else "ed"}
    # A longer dictation may have added an ending. Consider it only when the
    # voice tool independently named the exact switch and no other stem matches.
    if len(word) >= 7 and word.endswith(("ed", "ing", "s")):
        stem = [n for n, name in names.items() if name.startswith(word[:6])]
        if len(stem) == 1 and names[stem[0]] == proposed.strip().casefold() and reversible_match(table, stem[0]):
            name = names[stem[0]]
            if (word in {name + "s", name.removesuffix("e") + "ed", name.removesuffix("e") + "ing"}
                    or (word.endswith("ing") and len(name) >= 8 and word[:-4] == name[:-3]
                        and name[-3] in "aeiou" and word[-4] in "aeiouy")):
                return stem
    if match[2] != "checkbox":
        return []
    candidates = [n for n, name in names.items() if name in {word + end for end in endings}]
    return candidates if len(candidates) == 1 and reversible_match(table, candidates[0]) else []
