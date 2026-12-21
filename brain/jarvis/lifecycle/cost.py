"""The cost meter and the spending caps: live-provider prices, dollars per session, hour and day, and caps.

Prices. ``LIVE_PRICES`` holds one ``LivePrice`` per live provider model, filled only from the
provider's own pricing page (URL and date beside each entry). A token-billed model has a rate in USD
per million tokens for each key of the adapter's ``Usage.tokens_by_modality``; a model billed by
time has a price per connected minute. A model without an entry is unpriced: the meter counts no
dollars for it and its hour cap is off (``unpriced_warning`` gives the one start-up line). The prices
of the other models (look_closely, jobs, summaries) live in ``jarvis.claude_prices``; the session
prices those calls there and adds the dollars here with ``add_claude_usd``.

Some usage keys count tokens that another key already counts: OpenAI's ``reasoning_out`` is part of
``text_out``, and the ``cached`` keys are part of the input keys. Such a key's rate is the cached
price minus the input price (negative), or 0.0 when the provider bills those tokens at the full rate
or the page lists no cached price, so they are counted once. A key that a priced model reports but
its table does not name is logged once and not counted.

``--prices FILE`` adds or replaces entries. The file is one JSON object; each key is a live model id
and replaces the built-in entry of that model whole::

    {
      "gpt-realtime-2.1": {"usd_per_million_tokens": {"text_in": 4.0, "audio_in": 32.0, "text_out": 24.0}},
      "grok-voice-3.0": {"usd_per_minute": 0.08}
    }

An entry has ``usd_per_million_tokens`` (an object of usage key to number), ``usd_per_minute`` (a
number of at least 0), or both, and nothing else.

Meter. ``CostMeter`` sums dollars for this session (the voice and the other models), the rolling last
hour (live provider only, which is what the hour cap limits) and today (the voice and the other models,
kept apart; the day file keeps the key ``claude_usd`` for the other models). Today is also split by
the role that spent it: every priced event names its role (the role names of the settings: voice, talk,
vision, worker, control, summary), and the "usage" message reports the split as ``usd_today_by_role``.
This split is reporting only: no cap looks at it. Today's totals and the split are written to
``<state-dir>/usage/YYYY-MM-DD.json`` (folder 0700, file 0600) after every priced event, so a restart
keeps them; the day is the local date and changes at local midnight. A day file written before the
split was kept has no ``by_role``: its whole total then counts under ``UNKNOWN_ROLE``, since which role
spent it is not known, and what is spent later that day is split as usual. A ``by_role`` that does not
add up to the day's total is a damaged file, like any other bad value in it.
The rolling hour is kept in memory only. Every figure is an estimate from token counts or connected
time, never a bill. Settings applied from the settings screen change the live model and the caps with
``reconfigure``; the totals, the rolling hour, the grants, the warnings and a cap reached stay.

Caps. ``Caps`` is a pure state machine that the meter feeds: at 80 % of a cap's current allowance it
emits one "warn" event per allowance (the rolling hour warns again once it has fallen below 80 %);
at the allowance it emits "capped" and stays capped until ``resume``. ``resume`` (the user's click)
clears the caps and grants one more allowance of the cap's size to each window still at its limit:
an hour grant lapses one hour after it was given, a day grant at midnight. A cap of 0 is no cap.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from jarvis import claude_prices

if TYPE_CHECKING:
    # Only for the type: the catalog imports this module.
    from jarvis.providers.catalog import Role

log = logging.getLogger(__name__)

Window = Literal["hour", "day"]
WINDOWS: tuple[Window, ...] = ("hour", "day")

DEFAULT_CAP_HOUR_USD = 3.0
DEFAULT_CAP_DAY_USD = 10.0
HOUR_S = 3600.0
WARN_FRACTION = 0.8
USAGE_MIN_INTERVAL_S = 2.0  # at most one "usage" message per this many seconds
USAGE_FOLDER = "usage"
# Dollar sums are floats: 0.8 * 3.0 is 2.4000000000000004, so a spend of exactly $2.40 must still warn.
USD_TOLERANCE = 1e-9
MILLION = 1_000_000
# The key of today's split that holds the spending of a day file without a split.
UNKNOWN_ROLE = "unknown"
# The split and the day's total are sums of the same dollars in a different order, so their float sums
# can differ in the last digits; a larger gap than this (the "usage" message's rounding) means a damaged file.
SPLIT_TOLERANCE_USD = 1e-6


class CostError(Exception):
    """A price file or a usage file could not be used. The message says which and why."""


@dataclass(frozen=True, slots=True)
class LivePrice:
    """A live model's prices: USD per million tokens by usage key, and USD per connected minute."""

    usd_per_million_tokens: Mapping[str, float] = field(default_factory=dict)
    usd_per_minute: float | None = None

    def __post_init__(self) -> None:
        if not self.usd_per_million_tokens and self.usd_per_minute is None:
            raise ValueError("a live price needs token rates, a price per minute, or both")
        for key, rate in self.usd_per_million_tokens.items():
            if not isinstance(key, str) or not key or not _is_number(rate):
                raise ValueError(f"token rate {key!r}: {rate!r} is not a number")
        if self.usd_per_minute is not None and (not _is_number(self.usd_per_minute) or self.usd_per_minute < 0):
            raise ValueError(f"the price per minute must be a number of at least 0, got {self.usd_per_minute!r}")
        object.__setattr__(self, "usd_per_million_tokens", MappingProxyType(dict(self.usd_per_million_tokens)))

    def token_cost(self, tokens: Mapping[str, int]) -> tuple[float, tuple[str, ...]]:
        """The USD cost of one usage report, and the keys with tokens that have no rate (not counted)."""
        usd = 0.0
        unknown = []
        for key, count in tokens.items():
            rate = self.usd_per_million_tokens.get(key)
            if rate is None:
                if count:
                    unknown.append(key)
                continue
            usd += count * rate / MILLION
        return usd, tuple(unknown)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


# Read on 2026-12-19 from https://developers.openai.com/api/docs/pricing (Multimodal models, GPT-Realtime).
# Cached input is $0.40 for text and audio and $0.50 for images; the codec reports only the total
# cached count, so the smallest discount (text: 4.00 to 0.40) is applied to all of it, which errs
# high. reasoning_out is part of text_out (in the recorded fixtures reasoning_tokens <= text_tokens
# and output_tokens = text_tokens + audio_tokens). gpt-live-transcribe has only an estimated price
# per minute on that page and the adapters report no usage for it, so transcription is not counted.
_GPT_REALTIME_2_1 = LivePrice({
    "text_in": 4.00, "audio_in": 32.00, "image_in": 5.00, "cached_in": 0.40 - 4.00,
    "text_out": 24.00, "audio_out": 64.00, "reasoning_out": 0.0,
})
_GPT_REALTIME_2_1_MINI = LivePrice({
    "text_in": 0.60, "audio_in": 10.00, "image_in": 0.80, "cached_in": 0.06 - 0.60,
    "text_out": 2.40, "audio_out": 20.00, "reasoning_out": 0.0,
})
# Read on 2026-12-19 from https://aistudio.google.com/docs/pricing (redirected from
# https://ai.google.dev/gemini-api/docs/pricing), paid tier. Output rates include thinking tokens;
# whether responseTokensDetails already holds the thoughts is not documented, so thoughts_out is
# priced on its own, which errs high if it does. Cached tokens are part of the prompt counts
# (https://aistudio.google.com/api-reference/live: promptTokenCount "is still the total effective
# prompt size" when content is cached), so their rate is the cached price minus the input price.
_GEMINI_LIVE_1 = LivePrice({
    "text_in": 0.75, "audio_in": 3.00, "image_in": 1.00, "video_in": 1.00,
    "text_cached": 0.0375 - 0.75, "audio_cached": 0.15 - 3.00, "image_cached": 0.05 - 1.00, "video_cached": 0.05 - 1.00,
    "text_out": 4.50, "audio_out": 12.00, "thoughts_out": 4.50,
})
# gemini-3.8-live has the same prices on https://aistudio.google.com/docs/pricing and, for Vertex AI
# (non-global regions, the only rows listed), on https://cloud.google.com/vertex-ai/generative-ai/pricing,
# both read on 2026-12-19. Neither lists a cached price, so cached tokens count at the full input rate.
_GEMINI_3_8_LIVE = LivePrice({
    "text_in": 0.75, "audio_in": 3.00, "image_in": 1.00, "video_in": 1.00,
    "text_cached": 0.0, "audio_cached": 0.0, "image_cached": 0.0, "video_cached": 0.0,
    "text_out": 4.50, "audio_out": 12.00, "thoughts_out": 4.50,
})

LIVE_PRICES: Mapping[str, LivePrice] = MappingProxyType({
    "gpt-realtime-2.1": _GPT_REALTIME_2_1,
    "gpt-realtime-2.1-mini": _GPT_REALTIME_2_1_MINI,
    "gemini-live-1": _GEMINI_LIVE_1,
    "gemini-3.8-live": _GEMINI_3_8_LIVE,
    # Read on 2026-12-19 from https://docs.grok.com/docs/models (redirected from
    # https://docs.x.ai/docs/models), Voice Pricing: "$0.08 / min". Its "$0.004 / text input" names
    # no unit, so typed text is not counted.
    "grok-voice-3.0": LivePrice(usd_per_minute=0.08),
})


def load_prices(path: Path, base: Mapping[str, LivePrice] = LIVE_PRICES) -> dict[str, LivePrice]:
    """``base`` with the entries of the price file at ``path`` added or replacing; raises CostError."""
    try:
        data = json.loads(path.expanduser().read_text(encoding="utf-8"))
    except OSError as exc:
        raise CostError(f"the price file {path} could not be read ({exc.strerror or type(exc).__name__})") from None
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CostError(f"the price file {path} is not valid JSON ({exc})") from None
    if not isinstance(data, dict):
        raise CostError(f"the price file {path} must hold one JSON object of model id to price")
    prices = dict(base)
    for model, entry in data.items():
        prices[model] = _price_entry(path, model, entry)
    return prices


def _price_entry(path: Path, model: str, entry: Any) -> LivePrice:
    where = f"the price file {path}, model {model!r}"
    if not model:
        raise CostError(f"the price file {path} names an empty model id")
    if not isinstance(entry, dict) or not entry:
        raise CostError(f"{where}: the entry must be a non-empty object")
    unknown = set(entry) - {"usd_per_million_tokens", "usd_per_minute"}
    if unknown:
        raise CostError(f"{where}: unknown fields {', '.join(sorted(unknown))}")
    rates = entry.get("usd_per_million_tokens", {})
    if not isinstance(rates, dict):
        raise CostError(f"{where}: usd_per_million_tokens must be an object of usage key to number")
    try:
        return LivePrice(rates, entry.get("usd_per_minute"))
    except ValueError as exc:
        raise CostError(f"{where}: {exc}") from None


def unpriced_warning(live_model: str, prices: Mapping[str, LivePrice], chat_models: Iterable[str]) -> str | None:
    """The one start-up warning line naming the models the meter cannot price, or None when all are priced.

    ``chat_models`` are the models of the other roles that are priced by the table of ``claude_prices``
    (a role whose provider reports the cost of each call is left out by the caller)."""
    parts = []
    if live_model not in prices:
        parts.append(f"live model {live_model} is unpriced: its cost is not counted and the hour cap is off")
    unpriced = sorted({model for model in chat_models if model not in claude_prices.PRICES})
    if unpriced:
        parts.append(f"model(s) {', '.join(unpriced)} unpriced: their cost is not counted")
    return "; ".join(parts) if parts else None


# Caps.

@dataclass(frozen=True, slots=True)
class CapEvent:
    """``kind`` "warn": 80 % of the allowance is used; "capped": the allowance is used up."""

    kind: Literal["warn", "capped"]
    window: Window
    used_usd: float
    limit_usd: float


_WINDOW_WORDS = {"hour": "the spending limit for one hour", "day": "today's spending limit"}


def cap_warning_text(event: CapEvent) -> str:
    """The brain's line that tells the voice model about a "warn" event."""
    if event.kind != "warn":
        raise ValueError(f"only a warn event has a warning line, got {event.kind!r}")
    return (
        f"Jarvis has used {WARN_FRACTION:.0%} of {_WINDOW_WORDS[event.window]} "
        f"(${event.used_usd:.2f} of ${event.limit_usd:.2f}). Tell the user so in a few words."
    )


class Caps:
    """The hour and day caps as a state machine without clocks of its own: callers pass the time.

    ``cap_hour_usd`` and ``cap_day_usd`` of 0 mean no cap for that window. ``observe`` is called after
    every priced event with the current spending of both windows.
    """

    def __init__(self, cap_hour_usd: float, cap_day_usd: float) -> None:
        self.set_caps(cap_hour_usd, cap_day_usd)
        self._hour_grants: deque[float] = deque()  # times of the hour grants still in force
        self._day_grants = 0
        self._warned: set[tuple[Window, float]] = set()  # (window, allowance) already warned about
        self._capped: set[Window] = set()

    @property
    def capped(self) -> frozenset[Window]:
        return frozenset(self._capped)

    def set_caps(self, cap_hour_usd: float, cap_day_usd: float) -> None:
        """Set the size of each cap (0: no cap); the grants, the warnings and a cap reached are kept."""
        for name, value in (("cap_hour_usd", cap_hour_usd), ("cap_day_usd", cap_day_usd)):
            if not _is_number(value) or value < 0:
                raise ValueError(f"{name} must be a number of at least 0, got {value!r}")
        self.cap_hour_usd = float(cap_hour_usd)
        self.cap_day_usd = float(cap_day_usd)

    def limits(self, now: float) -> dict[Window, float]:
        """The allowance in force for each window: its cap times one plus its grants; 0 means no cap."""
        while self._hour_grants and now - self._hour_grants[0] >= HOUR_S:
            self._hour_grants.popleft()
        return {
            "hour": self.cap_hour_usd * (1 + len(self._hour_grants)),
            "day": self.cap_day_usd * (1 + self._day_grants),
        }

    def new_day(self) -> None:
        """Local midnight: the day's grants and warnings lapse. A day cap stays until ``resume``."""
        self._day_grants = 0
        self._warned = {entry for entry in self._warned if entry[0] != "day"}

    def observe(self, used: Mapping[Window, float], now: float) -> list[CapEvent]:
        events = []
        limits = self.limits(now)
        for window in WINDOWS:
            limit, spent = limits[window], used[window]
            if limit <= 0 or window in self._capped:
                continue
            if spent >= limit - USD_TOLERANCE:
                self._capped.add(window)
                events.append(CapEvent("capped", window, spent, limit))
            elif spent >= WARN_FRACTION * limit - USD_TOLERANCE:
                if (window, limit) not in self._warned:
                    self._warned.add((window, limit))
                    events.append(CapEvent("warn", window, spent, limit))
            elif window == "hour":
                # The rolling hour fell back below the warning level: a later rise warns again.
                self._warned = {entry for entry in self._warned if entry[0] != "hour"}
        return events

    def resume(self, used: Mapping[Window, float], now: float) -> tuple[Window, ...]:
        """The user's Resume click: every cap is lifted; each window still at its limit gets one more allowance.

        Returns the windows that got an allowance.
        """
        limits = self.limits(now)
        granted: list[Window] = []
        for window in WINDOWS:
            if window not in self._capped:
                continue
            if limits[window] > 0 and used[window] >= limits[window] - USD_TOLERANCE:
                granted.append(window)
                if window == "hour":
                    self._hour_grants.append(now)
                else:
                    self._day_grants += 1
        self._capped.clear()
        return tuple(granted)


# Persistence of today's totals.

@dataclass(frozen=True, slots=True)
class DayTotals:
    """One day's dollars: the live provider's, the other models', and their sum split by role."""

    live_usd: float = 0.0
    claude_usd: float = 0.0
    by_role: Mapping[str, float] = field(default_factory=dict)  # role name (or UNKNOWN_ROLE) to dollars

    def __post_init__(self) -> None:
        object.__setattr__(self, "by_role", MappingProxyType(dict(self.by_role)))

    @property
    def total_usd(self) -> float:
        return self.live_usd + self.claude_usd

    def plus(self, usd: float, *, live: bool, role: Role) -> DayTotals:
        """These totals with ``usd`` spent by ``role`` added; a role that spent nothing is left out of the split."""
        by_role = dict(self.by_role)
        if usd > 0:
            by_role[role] = by_role.get(role, 0.0) + usd
        if live:
            return DayTotals(self.live_usd + usd, self.claude_usd, by_role)
        return DayTotals(self.live_usd, self.claude_usd + usd, by_role)


class UsageFiles:
    """``<state-dir>/usage/YYYY-MM-DD.json`` (folder 0700, files 0600): one day's totals each."""

    def __init__(self, state_dir: Path) -> None:
        self.folder = state_dir.expanduser() / USAGE_FOLDER
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)  # mkdir's mode is reduced by the umask and ignored for an existing folder

    def path(self, day: date) -> Path:
        return self.folder / f"{day.isoformat()}.json"

    def load(self, day: date) -> DayTotals:
        """The day's totals, zero when there is no file yet. Raises CostError for a file it cannot read."""
        path = self.path(day)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return DayTotals()
        except OSError as exc:
            raise CostError(f"the usage file {path} could not be opened ({exc.strerror or type(exc).__name__})") from None
        try:
            with os.fdopen(fd, "rb") as handle:
                data = json.loads(handle.read().decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CostError(f"the usage file {path} could not be read ({type(exc).__name__})") from None
        if not isinstance(data, dict) or data.get("date") != day.isoformat():
            raise CostError(f"the usage file {path} does not hold the totals of {day.isoformat()}")
        live, claude = data.get("live_usd"), data.get("claude_usd")
        if not (_is_number(live) and _is_number(claude) and live >= 0 and claude >= 0):
            raise CostError(f"the usage file {path} holds no valid live_usd and claude_usd")
        by_role = data.get("by_role")
        if by_role is None:
            # A file from before the split: its total was spent by roles that are not known.
            by_role = {UNKNOWN_ROLE: live + claude} if live + claude > 0 else {}
        elif not (
            isinstance(by_role, dict)
            and all(isinstance(role, str) and role and _is_number(usd) and usd >= 0 for role, usd in by_role.items())
        ):
            raise CostError(f"the usage file {path} holds no valid by_role")
        elif abs(sum(by_role.values()) - (live + claude)) > SPLIT_TOLERANCE_USD:
            raise CostError(f"the usage file {path} holds a by_role that does not add up to live_usd and claude_usd")
        return DayTotals(float(live), float(claude), {role: float(usd) for role, usd in by_role.items()})

    def save(self, day: date, totals: DayTotals) -> None:
        """Replace the day's file at once (written to a private temporary file, then renamed)."""
        path = self.path(day)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        record = {
            "date": day.isoformat(), "live_usd": totals.live_usd, "claude_usd": totals.claude_usd, "by_role": dict(totals.by_role),
        }
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(json.dumps(record).encode("utf-8"))
            os.replace(temporary, path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise


# The meter.

@dataclass(frozen=True, slots=True)
class Reading:
    session_usd: float
    hour_usd: float  # the live provider's rolling hour
    today: DayTotals
    cap_hour_usd: float  # the allowance in force; 0 means no cap
    cap_day_usd: float

    def message(self) -> dict[str, Any]:
        """The protocol's "usage" message."""
        return {
            "type": "usage",
            "usd_session": round(self.session_usd, 6),
            "usd_hour": round(self.hour_usd, 6),
            "usd_today": round(self.today.total_usd, 6),
            "usd_today_by_role": {role: round(usd, 6) for role, usd in self.today.by_role.items()},
            "cap_hour_usd": self.cap_hour_usd,
            "cap_day_usd": self.cap_day_usd,
            "estimated": True,
        }


class CostMeter:
    """Dollars of one brain process; see the module docstring.

    ``live_price`` None means the live model is unpriced: nothing it uses is counted and its hour cap
    is off. ``clock`` is monotonic seconds (the rolling hour, grants, message pacing); ``today`` is the
    local date. A usage file that cannot be read or written raises CostError (OSError on write): the
    session must not run with caps it cannot keep.
    """

    def __init__(
        self,
        state_dir: Path,
        live_model: str,
        live_price: LivePrice | None,
        *,
        cap_hour_usd: float = DEFAULT_CAP_HOUR_USD,
        cap_day_usd: float = DEFAULT_CAP_DAY_USD,
        clock: Callable[[], float] = time.monotonic,
        today: Callable[[], date] = date.today,
    ) -> None:
        self.live_model = live_model
        self.live_price = live_price
        self.caps = Caps(cap_hour_usd if live_price is not None else 0.0, cap_day_usd)
        self._files = UsageFiles(state_dir)
        self._clock = clock
        self._today = today
        self._day = today()
        self._totals = self._files.load(self._day)
        self._session_usd = 0.0
        self._hour: deque[tuple[float, float]] = deque()  # (time, USD) of live spending in the last hour
        self._unknown_keys: set[str] = set()
        self._pending = False  # a priced event since the last usage message
        self._sent_at: float | None = None

    @property
    def capped(self) -> frozenset[Window]:
        return self.caps.capped

    def add_live_tokens(self, tokens: Mapping[str, int], *, role: Role) -> list[CapEvent]:
        """Count one ``Usage`` event of the live backend, spent by ``role`` (the voice, or the local voice's
        talk model). A model priced only by time ignores tokens."""
        if self.live_price is None or not self.live_price.usd_per_million_tokens:
            return []
        usd, unknown = self.live_price.token_cost(tokens)
        for key in unknown:
            if key not in self._unknown_keys:
                self._unknown_keys.add(key)
                log.warning("live model %s reported %s tokens, which have no price; they are not counted", self.live_model, key)
        if usd < 0:
            # Only a price file whose cached discount exceeds the input rate can make this happen.
            log.error("live model %s: a usage report priced at $%.6f; the prices of this model are inconsistent", self.live_model, usd)
            return []
        return self._charge(usd, live=True, role=role)

    def add_live_seconds(self, seconds: float, *, role: Role) -> list[CapEvent]:
        """Count connected time of a live model billed per minute, spent by ``role``; a token-billed model ignores it."""
        if not _is_number(seconds) or seconds < 0:
            raise ValueError(f"connected seconds must be a number of at least 0, got {seconds!r}")
        if self.live_price is None or self.live_price.usd_per_minute is None:
            return []
        return self._charge(seconds / 60 * self.live_price.usd_per_minute, live=True, role=role)

    def reconfigure(
        self, live_model: str, live_price: LivePrice | None, *, cap_hour_usd: float, cap_day_usd: float
    ) -> None:
        """Settings were applied: a new live model and new caps (the hour cap is off while the live model is
        unpriced). The totals, the rolling hour, the grants, the warnings and a cap reached are kept."""
        self.caps.set_caps(cap_hour_usd if live_price is not None else 0.0, cap_day_usd)
        self.live_model = live_model
        self.live_price = live_price
        self._pending = True

    def add_claude_usd(self, usd: float, *, role: Role) -> list[CapEvent]:
        """Count the cost of the calls of the other models (worker and control jobs, look_closely, summaries),
        spent by ``role``."""
        if not _is_number(usd) or usd < 0:
            raise ValueError(f"a cost must be a number of at least 0, got {usd!r}")
        return self._charge(usd, live=False, role=role)

    def resume(self) -> tuple[Window, ...]:
        """The user's Resume click on a cap: see ``Caps.resume``. Logged."""
        if not self.caps.capped:
            return ()
        self._roll_day()
        now = self._clock()
        capped = sorted(self.caps.capped)
        granted = self.caps.resume(self._used(now), now)
        limits = self.caps.limits(now)
        log.info(
            "cap lifted by the user's resume (was capped: %s); one more allowance for %s; allowances now hour $%.2f, day $%.2f",
            ", ".join(capped), ", ".join(granted) or "no window", limits["hour"], limits["day"],
        )
        self._pending = True
        return granted

    def reading(self) -> Reading:
        self._roll_day()
        now = self._clock()
        limits = self.caps.limits(now)
        return Reading(self._session_usd, self._hour_usd(now), self._totals, limits["hour"], limits["day"])

    def usage_due_in(self) -> float | None:
        """Seconds until the next "usage" message may go (0.0: now), or None when there is nothing new."""
        if not self._pending:
            return None
        if self._sent_at is None:
            return 0.0
        return max(0.0, self._sent_at + USAGE_MIN_INTERVAL_S - self._clock())

    def take_usage(self) -> dict[str, Any] | None:
        """The "usage" message when one is due (see ``usage_due_in``), else None. Marks it sent."""
        if self.usage_due_in() != 0.0:
            return None
        self._pending = False
        self._sent_at = self._clock()
        return self.reading().message()

    # Internals.

    def _charge(self, usd: float, *, live: bool, role: Role) -> list[CapEvent]:
        self._roll_day()
        now = self._clock()
        self._totals = self._totals.plus(usd, live=live, role=role)
        if live:
            self._hour.append((now, usd))
        self._session_usd += usd
        self._files.save(self._day, self._totals)
        self._pending = True
        events = self.caps.observe(self._used(now), now)
        for event in events:
            log.warning(
                "cost %s: %s spending $%.4f of an allowance of $%.2f", event.kind, event.window, event.used_usd, event.limit_usd,
            )
        return events

    def _used(self, now: float) -> dict[Window, float]:
        return {"hour": self._hour_usd(now), "day": self._totals.total_usd}

    def _hour_usd(self, now: float) -> float:
        while self._hour and now - self._hour[0][0] >= HOUR_S:
            self._hour.popleft()
        return sum(usd for _, usd in self._hour)

    def _roll_day(self) -> None:
        day = self._today()
        if day == self._day:
            return
        log.info("a new day (%s): today's cost starts again", day.isoformat())
        self._day = day
        self._totals = self._files.load(day)
        self.caps.new_day()
        self._pending = True
