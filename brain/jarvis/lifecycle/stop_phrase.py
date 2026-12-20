"""The spoken stop phrase: a final user transcript that halts the session like the STOP button.

Only an utterance that is the whole phrase counts, so "Jarvis, stop." halts and "Jarvis, stop the
music" or a bare "stop" do not: a word inside a longer request never stops anything by accident.
"""

from __future__ import annotations

import unicodedata

STOP_PHRASES = frozenset({"jarvis stop", "stop stop", "cancel everything"})


def normalise(text: str) -> str:
    """``text`` in NFKC form, case-folded, without punctuation, with every run of white space one space."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    kept = "".join(ch for ch in folded if not unicodedata.category(ch).startswith("P"))
    return " ".join(kept.split())


def is_stop_phrase(text: str) -> bool:
    return normalise(text) in STOP_PHRASES
