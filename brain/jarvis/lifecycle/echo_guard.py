"""Echo guard: Jarvis's own voice, played on loudspeakers and caught by the mic, does not reach the provider.

The client's echo canceller leaves part of Jarvis's voice in the mic. The provider's turn detection takes that
leftover for the user and cuts the reply. The leftover and the user's voice can be just as loud, so no fixed level
separates them. The guard compares each mic frame with the audio that was playing just before it instead.

Modes (``ECHO_GUARD_MODES``):

- ``"off"``: every mic frame passes. For a headset.
- ``"half-duplex"``: no mic frame passes while a reply plays or during its tail. The user interrupts with a key
  or a button in the client. A caller can still ask for the rule of auto for single frames (``passes(listen=True)``).
- ``"auto"``: a mic frame passes only when it is clearly louder than the echo that the playing audio can cause.

Time. The caller tells the guard when each reply starts to play (``playback_begin``), gives it the reply's audio
in order (``playback_audio``) and says when the reply stopped playing (``playback_end``). Sample n of a reply plays
at its start plus n / rate. Replies play one after another, so a reply never starts before the one ahead of it has
ended. Audio that arrives after its place on the timeline has passed (the provider was slow) plays when it arrives:
the gap becomes silence. The guard keeps the level of every 20 ms of reply audio with the time it plays: the
reference. The reference level for a mic frame is the loudest reference frame from 0.6 s before to 0.15 s after
the frame's time; that window covers the unknown delay of the output, the room and the mic, and the error of the
start time. When a reply's audio runs out on its timeline but the client has not reported it as played (a late or
stalled client), the loudest level of its last window stays the reference. After ``playback_end`` nothing of that
reply plays any more. Its last window stays the reference for ``TAIL_S`` (the delay of the room and of the audio
pipelines), then falls by ``DECAY_DB_PER_S`` like the sound in a room. The guard is active while a reply plays or
its tail is loud enough to sound like a voice; when it is not active, every mic frame passes.

Mode auto. The excess of a mic frame is its level minus the reference level. The guard learns one number, the
echo level: how loud the echo is in the mic compared to the playing audio. It starts high, is set from the first
half second of Jarvis's voice, may fall over the next two seconds when the user's voice was in that first half
second, and then follows the 95th percentile of the excess while Jarvis speaks alone. A
frame is near speech when it is at least ``MARGIN_DB`` above the reference plus the echo level, and not quieter
than ``MIN_VOICE_DBFS``. The gate opens when 4 of the last 6 frames are near speech, so one click does not open it,
and it stays open until 0.4 s after the last near-speech frame. While the gate is closed, the caller sends silence
instead of the mic frame. Within one stretch of playback, learning raises the echo level by at most ``RISE_DB``,
so a voice that talks over Jarvis without getting through does not raise the bar by much.

Feedback. When the provider hears speech start, the caller asks which opening of the gate it came from
(``speech_started``); only an opening that began while a reply played on its timeline counts. When the words of
that turn turn out to be Jarvis's own, the caller says so (``heard_own_voice``): the echo level rises above the
loudest excess of that opening, by at most ``OWN_VOICE_RISE_DB``, and the gate closes. So echo that got much louder
(the volume went up) may get through a few times before the guard has learned it.

A voice that is not clearly louder in the mic than Jarvis's own echo cannot get through; that is the limit of a
level guard, and ``half-duplex`` or a headset is the way around it.
"""

from __future__ import annotations

import logging
import math
import re
import sys
import time
from array import array
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

SILENT_DBFS = -120.0

ECHO_GUARD_MODES = ("auto", "half-duplex", "off")
DEFAULT_ECHO_GUARD = "auto"

FRAME_S = 0.02  # length of one reference frame
WINDOW_BEFORE_S = 0.6  # the reference window reaches this far back from a mic frame's time ...
WINDOW_AFTER_S = 0.15  # ... and this far ahead
TAIL_S = 0.25  # after a reply stopped playing, its last window stays the reference this long ...
DECAY_DB_PER_S = 120.0  # ... and then falls this fast, like the sound in a room

MARGIN_DB = 6.0  # a near-speech frame is this much louder than the echo can be
MIN_VOICE_DBFS = -55.0  # a quieter frame is never near speech
AUDIBLE_DBFS = -60.0  # the guard learns only while the reference is louder than this
RECENT_FRAMES = 6  # the gate opens when OPEN_FRAMES of the last RECENT_FRAMES frames are near speech
OPEN_FRAMES = 4
HANG_S = 0.4  # the gate stays open this long after the last near-speech frame

# The echo level starts at its highest value, so the echo of the first words never opens the gate. The first
# frames the guard learns from come in FIRST_BLOCKS blocks of FIRST_FRAMES frames that hold sound (EVIDENCE_DB
# above the mic's floor). After each block, the echo level is the lowest 95th percentile of the blocks so far plus
# FIRST_MARGIN_DB. So a user who talks over the first words of Jarvis raises it only until a block without the
# voice ends. Frames with only the floor in them are left out, as long as the client may simply not play yet;
# a block also ends after FIRST_WAIT_FRAMES frames of learning, and then all of its frames count.
# The lowest echo level. With the brain's echo canceller on, the learned level sits here and rare residual bursts reach
# 30 dB under the reference; -35 keeps them out (app/scripts/echo-check.swift, 4 runs: 1 opening at -40, 0 at -35).
ECHO_LEVEL_MIN_DB = -35.0
ECHO_LEVEL_MAX_DB = 12.0
FIRST_FRAMES = 25
FIRST_BLOCKS = 4
FIRST_WAIT_FRAMES = 150
FIRST_MARGIN_DB = 3.0
EVIDENCE_DB = 6.0
FLOOR_RISE_DB = 0.05  # the mic's floor follows a quieter frame at once and rises this much per frame
QUANTILE = 0.95
STEP_DB = 0.5
RISE_DB = 3.0  # within one stretch of playback, learning raises the echo level by at most this much
OWN_VOICE_MARGIN_DB = 1.0  # heard_own_voice puts the echo level this far above the opening that got through ...
OWN_VOICE_RISE_DB = 6.0  # ... but raises it by at most this much each time
SPEECH_LOOKBACK_S = 1.0  # speech_started looks for an opening of the gate that closed at most this long ago
OPENINGS_KEPT = 8

# A word of a transcript, for own_words. Chinese and Japanese are written without spaces, so each of their
# characters counts as a word.
_CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_WORD = re.compile(rf"[{_CJK}]|[^\W{_CJK}]+")


def pcm16_dbfs(pcm: bytes) -> float:
    """RMS level of little-endian PCM16 audio in dBFS (full-scale sine is about -3), SILENT_DBFS for silence."""
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if sys.byteorder == "big":
        samples.byteswap()
    if not samples:
        return SILENT_DBFS
    mean_square = sum(s * s for s in samples) / len(samples)
    if mean_square == 0:
        return SILENT_DBFS
    return max(SILENT_DBFS, 10 * math.log10(mean_square / (32768.0 * 32768.0)))


def own_words(heard: str, spoken: str) -> bool:
    """Whether the transcript ``heard`` is Jarvis's own words ``spoken``.

    Both texts are lower-cased and split into words without punctuation (in Chinese and Japanese, each character
    is a word). True when ``heard`` has at least 2 words and is all one run of consecutive words of ``spoken``,
    or when the longest run of consecutive words it shares with ``spoken`` has at least 4 words and covers at least
    60 % of it. So "yes", "yes send the email" after "Do you want me to send the email?" and "what is the weather
    tomorrow" after "The weather tomorrow is sunny" never match.
    """
    heard_words = _words(heard)
    spoken_words = _words(spoken)
    if len(heard_words) < 2 or not spoken_words:
        return False
    # Longest common run of words, by dynamic programming over the two word lists.
    longest = 0
    previous = [0] * (len(spoken_words) + 1)
    for word in heard_words:
        current = [0] * (len(spoken_words) + 1)
        for j, other in enumerate(spoken_words, start=1):
            if word == other:
                current[j] = previous[j - 1] + 1
                longest = max(longest, current[j])
        previous = current
    return longest == len(heard_words) or (longest >= 4 and longest >= 0.6 * len(heard_words))


def has_words(text: str) -> bool:
    """Whether a transcript holds at least one word."""
    return bool(_words(text))


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower().replace("'", "").replace("\u2019", ""))


@dataclass(frozen=True)
class EchoGuardStats:
    """What the guard has learned and counted."""

    echo_level_db: float  # the learned echo level: echo in the mic relative to the playing audio
    reference_dbfs: float  # the reference level of the latest mic frame, SILENT_DBFS when the guard was not active
    frames: int  # mic frames seen while the guard was active, since it was made
    held: int  # of those, the frames held back


@dataclass
class _Reply:
    response: int
    starts_at: float  # earliest play time of the first sample; raised to the real start when replies ahead drop
    levels: list[float] = field(default_factory=list)  # level of each 20 ms reference frame, in play order
    remainder: bytes = b""  # audio shorter than one reference frame, waiting for more
    ended_at: float | None = None  # clock time after which nothing of it plays


@dataclass
class _Opening:
    """One opening of the gate: from the frame that opened it to the frame it closed at."""

    number: int
    peak: float | None  # the loudest excess of its frames, None while no frame had an audible reference
    playing: bool  # it opened while a reply played on its timeline, not in a tail or after one
    passed: bool = False  # a frame of it went to the provider (in half-duplex only with listen)
    closed_at: float | None = None


@dataclass
class _Stretch:
    """Counters of one stretch of playback, for its log line."""

    frames: int = 0
    held: int = 0
    held_peak: float = SILENT_DBFS
    passed_peak: float = SILENT_DBFS
    reference_sum: float = 0.0
    reference_count: int = 0


class EchoGuard:
    """Decides for each mic frame whether it reaches the provider while Jarvis's voice plays. See the module doc."""

    def __init__(self, mode: str = DEFAULT_ECHO_GUARD, *, rate: int, clock: Callable[[], float] = time.monotonic) -> None:
        """``rate``: sample rate of the playback audio. Mic frames may have any rate and length."""
        if mode not in ECHO_GUARD_MODES:
            raise ValueError(f"echo guard mode must be one of {', '.join(ECHO_GUARD_MODES)}, got {mode!r}")
        if rate <= 0:
            raise ValueError(f"playback rate must be positive, got {rate}")
        self.mode = mode
        self._clock = clock
        samples = max(1, round(rate * FRAME_S))
        self._frame_bytes = 2 * samples
        self._frame_s = samples / rate
        self._replies: list[_Reply] = []
        # Replies that ended and were dropped: late audio or a second end report for them is ignored.
        self._finished: deque[int] = deque(maxlen=32)
        self._echo_level = ECHO_LEVEL_MAX_DB
        # The excesses of the current first block, each with whether its frame held sound; None after the last one.
        self._block: list[tuple[float, bool]] | None = []
        self._blocks: list[float] = []  # the 95th percentile of each first block that ended
        self._floor: float | None = None  # the level of the mic when nothing sounds in the room
        self._rise_base = self._echo_level  # learning keeps the echo level below this plus RISE_DB
        # The gate: the last frames as (near speech, excess or None when the reference was not audible).
        self._recent: deque[tuple[bool, float | None]] = deque(maxlen=RECENT_FRAMES)
        self._last_near = -math.inf
        self._openings: deque[_Opening] = deque(maxlen=OPENINGS_KEPT)
        self._opening: _Opening | None = None  # the open one; the gate is closed when None
        # What closed-gate frames teach, as (excess, the frame held sound), waits here until they can no longer be
        # the start of an opening gate, so the first syllable of the user's voice does not teach the guard that echo
        # is louder. None teaches nothing.
        self._pending: deque[tuple[float, bool] | None] = deque()
        self._stretch: _Stretch | None = None
        self._frames = 0
        self._held = 0
        self._reference = SILENT_DBFS

    @property
    def stats(self) -> EchoGuardStats:
        return EchoGuardStats(self._echo_level, self._reference, self._frames, self._held)

    def playback_begin(self, response: int, starts_at: float) -> None:
        """Reply ``response`` starts; its first sample is expected to leave the speakers at clock time ``starts_at``."""
        if self.mode == "off":
            return
        self._refresh(self._clock())
        if response in self._finished or any(reply.response == response for reply in self._replies):
            raise ValueError(f"reply {response} has begun already")
        self._replies.append(_Reply(response, starts_at))
        if self._stretch is None:
            self._stretch = _Stretch()
            self._rise_base = self._echo_level

    def playback_audio(self, response: int, pcm: bytes) -> None:
        """The next PCM16 mono little-endian audio of reply ``response``, in order. Ignored once the reply ended.

        Audio whose place on the timeline has passed plays from now on: the time it came late is silence.
        """
        if self.mode == "off":
            return
        reply = self._reply(response)
        if reply is None or reply.ended_at is not None:
            return
        now = self._clock()
        start = self._starts()[self._replies.index(reply)]
        late = now - (start + len(reply.levels) * self._frame_s)
        if start <= now and late > 0:
            reply.levels.extend([SILENT_DBFS] * math.ceil(late / self._frame_s - 1e-9))
        data = reply.remainder + pcm
        whole = len(data) - len(data) % self._frame_bytes
        for offset in range(0, whole, self._frame_bytes):
            reply.levels.append(pcm16_dbfs(data[offset : offset + self._frame_bytes]))
        reply.remainder = data[whole:]

    def playback_end(self, response: int, latency_s: float = 0.0) -> None:
        """Reply ``response`` stopped: it was fully played or cut, and nothing of it plays after ``latency_s`` from now.

        ``latency_s`` is the delay of the client's audio output after the point its report describes.
        """
        if self.mode == "off":
            return
        if latency_s < 0:
            raise ValueError(f"output latency must not be negative, got {latency_s}")
        reply = self._reply(response)
        if reply is None or reply.ended_at is not None:
            return
        if len(reply.remainder) >= 2:
            reply.levels.append(pcm16_dbfs(reply.remainder))
        reply.remainder = b""
        reply.ended_at = self._clock() + latency_s

    def passes(self, pcm: bytes, *, listen: bool = False) -> bool:
        """Whether this mic frame (PCM16 mono, captured just before now) goes to the provider.

        False: the caller sends silence of the same length instead. ``listen``: in half-duplex, the frame passes
        by the rule of auto, so a voice clearly louder than the echo gets through.
        """
        if self.mode == "off":
            return True
        now = self._clock()
        level = pcm16_dbfs(pcm)
        floor = self._floor
        self._floor = level if floor is None or level < floor else floor + FLOOR_RISE_DB
        starts = self._refresh(now)
        if not self._replies:
            self._reference = SILENT_DBFS
            return True
        reference = max(self._reference_of(i, start, now, starts) for i, start in enumerate(starts))
        self._reference = reference
        # Whether a reply plays on its timeline now. The guard learns only while one does, and not in its first
        # WINDOW_BEFORE_S: the echo of its first words may still be on its way to the mic then.
        playing = any(
            start <= now <= start + len(reply.levels) * self._frame_s and (reply.ended_at is None or now <= reply.ended_at)
            for reply, start in zip(self._replies, starts)
        )
        learn = any(
            reply.ended_at is None and start + WINDOW_BEFORE_S <= now <= start + len(reply.levels) * self._frame_s
            for reply, start in zip(self._replies, starts)
        )
        open_ = self._judge(now, level, reference, learn=learn, playing=playing)
        passed = open_ and (self.mode == "auto" or listen)
        stretch = self._stretch
        assert stretch is not None  # a stretch starts with the first reply
        stretch.frames += 1
        self._frames += 1
        if reference > AUDIBLE_DBFS:
            stretch.reference_sum += reference
            stretch.reference_count += 1
        if passed:
            stretch.passed_peak = max(stretch.passed_peak, level)
            if self._opening is not None:
                self._opening.passed = True
        else:
            stretch.held += 1
            self._held += 1
            stretch.held_peak = max(stretch.held_peak, level)
        return passed

    def speech_started(self) -> int | None:
        """The provider heard speech start just now: the opening of the gate it came from, if it can be echo.

        That is the newest opening that let a frame through and is open now or closed less than
        ``SPEECH_LOOKBACK_S`` ago, when it opened while a reply played on its timeline. None otherwise: when no mic
        sound got through the guard lately, the speech was not its leftover echo; and speech that began in the tail
        of a reply or after it is taken for the user's, so a quick answer that repeats Jarvis's words teaches
        nothing.
        """
        now = self._clock()
        for opening in reversed(self._openings):
            if opening.closed_at is not None and now - opening.closed_at > SPEECH_LOOKBACK_S:
                return None
            if opening.passed:
                return opening.number if opening.playing else None
        return None

    def heard_own_voice(self, opening: int) -> None:
        """The words of the user turn that began in ``opening`` (from ``speech_started``) were Jarvis's own: echo.

        The echo level rises to the loudest excess of that opening plus ``OWN_VOICE_MARGIN_DB``, by at most
        ``OWN_VOICE_RISE_DB``, so a wrong report costs little and wears off while Jarvis speaks. It ends the first
        blocks, whose estimate would undo the rise. The gate closes if that opening is still open. An opening the
        guard no longer keeps changes nothing.
        """
        found = next((o for o in self._openings if o.number == opening), None)
        if found is None:
            return
        if found.peak is not None:
            raised = min(found.peak + OWN_VOICE_MARGIN_DB, self._echo_level + OWN_VOICE_RISE_DB)
            self._echo_level = _clamp(max(self._echo_level, raised))
            self._rise_base = self._echo_level
            if self._blocks:
                self._block = None
        if found is self._opening:
            self._close(self._clock())
            self._recent.clear()

    def _reply(self, response: int) -> _Reply | None:
        """The reply with this id, or None when it ended and was dropped already."""
        for reply in self._replies:
            if reply.response == response:
                return reply
        if response in self._finished:
            return None
        raise ValueError(f"reply {response} has not begun")

    def _starts(self) -> list[float]:
        """The play time of each reply's first sample: a reply starts when the one ahead of it has ended."""
        starts: list[float] = []
        free = -math.inf
        for reply in self._replies:
            start = max(reply.starts_at, free)
            starts.append(start)
            free = reply.ended_at if reply.ended_at is not None else start + len(reply.levels) * self._frame_s
        return starts

    def _refresh(self, now: float) -> list[float]:
        """Drops replies whose tail is over, ends the stretch when nothing plays any more, returns the starts."""
        starts = self._starts()
        for reply, start in zip(self._replies, starts):
            reply.starts_at = start  # the replies ahead may drop now; the schedule of the others stays
        # A tail is over once the echo it can cause would not count as a voice anyway.
        quiet = MIN_VOICE_DBFS - MARGIN_DB - self._echo_level
        kept: list[float] = []
        replies: list[_Reply] = []
        for i, (reply, start) in enumerate(zip(self._replies, starts)):
            ended = reply.ended_at
            if ended is not None and now > ended + TAIL_S and self._reference_of(i, start, now, starts) < quiet:
                self._finished.append(reply.response)
            else:
                replies.append(reply)
                kept.append(start)
        self._replies = replies
        if not replies and self._stretch is not None:
            self._end_stretch(now)
        return kept

    def _reference_of(self, i: int, start: float, now: float, starts: list[float]) -> float:
        """The reference level that reply ``i`` gives a mic frame at ``now``: its loudest frame in the window."""
        reply = self._replies[i]
        stop = start + len(reply.levels) * self._frame_s
        if reply.ended_at is not None:
            stop = min(stop, reply.ended_at)
        low = now - WINDOW_BEFORE_S
        high = min(now + WINDOW_AFTER_S, stop)
        next_started = i + 1 < len(starts) and starts[i + 1] <= now
        if not next_started:
            # Nothing plays after this reply yet: when its timeline is over, its last window stays.
            low = min(low, stop - WINDOW_BEFORE_S - WINDOW_AFTER_S)
        first = max(0, math.ceil((low - start) / self._frame_s - 1e-9))
        end = min(len(reply.levels), math.ceil((high - start) / self._frame_s - 1e-9))
        if first >= end:
            return SILENT_DBFS
        level = max(reply.levels[first:end])
        if reply.ended_at is not None and now > reply.ended_at + TAIL_S:
            level -= DECAY_DB_PER_S * (now - reply.ended_at - TAIL_S)
        return max(SILENT_DBFS, level)

    def _judge(self, now: float, level: float, reference: float, *, learn: bool, playing: bool) -> bool:
        """Moves the gate with this frame and learns from it (only with ``learn``); True when the gate is open.

        ``playing``: a reply plays on its timeline now.
        """
        audible = reference > AUDIBLE_DBFS
        excess = level - reference if audible else None
        near = level >= reference + self._echo_level + MARGIN_DB and level >= MIN_VOICE_DBFS
        self._recent.append((near, excess))
        if near:
            self._last_near = now
        if self._opening is not None and now - self._last_near > HANG_S:
            self._close(now)
        if self._opening is None and sum(near for near, _ in self._recent) >= OPEN_FRAMES:
            self._pending.clear()
            excesses = [e for _, e in self._recent if e is not None]
            number = self._openings[-1].number + 1 if self._openings else 1
            self._opening = _Opening(number, max(excesses, default=None), playing)
            self._openings.append(self._opening)
            return True
        if self._opening is not None:
            if excess is not None and (self._opening.peak is None or excess > self._opening.peak):
                self._opening.peak = excess
            return True
        sound = self._floor is not None and level >= self._floor + EVIDENCE_DB
        self._pending.append((excess, sound) if learn and excess is not None else None)
        while len(self._pending) >= RECENT_FRAMES:
            self._learn(self._pending.popleft())
        return False

    def _close(self, now: float) -> None:
        if self._opening is not None:
            self._opening.closed_at = now
            self._opening = None
        self._last_near = -math.inf

    def _learn(self, item: tuple[float, bool] | None) -> None:
        """One step of learning from (excess, the frame held sound) of a closed-gate frame while Jarvis speaks."""
        if item is None:
            return
        excess = item[0]
        block = self._block
        if block is not None:
            block.append(item)
            heard = [e for e, s in block if s]
            if len(heard) == FIRST_FRAMES or len(block) == FIRST_WAIT_FRAMES:
                ranked = sorted(heard if len(heard) == FIRST_FRAMES else [e for e, _ in block])
                self._blocks.append(ranked[int(QUANTILE * (len(ranked) - 1))])
                self._echo_level = _clamp(min(self._blocks) + FIRST_MARGIN_DB)
                self._rise_base = self._echo_level
                self._block = [] if len(self._blocks) < FIRST_BLOCKS else None
            return
        # The 95th-percentile tracker: up by 0.95 of a step when the excess is at or above it, down by 0.05.
        if excess >= self._echo_level:
            raised = min(self._echo_level + STEP_DB * QUANTILE, self._rise_base + RISE_DB)
            self._echo_level = _clamp(max(self._echo_level, raised))
        else:
            self._echo_level = _clamp(self._echo_level - STEP_DB * (1 - QUANTILE))

    def _end_stretch(self, now: float) -> None:
        """Nothing plays any more: one log line for the stretch, and the gate starts fresh next time."""
        stretch = self._stretch
        assert stretch is not None
        self._stretch = None
        while self._pending:
            self._learn(self._pending.popleft())
        self._close(now)
        self._recent.clear()
        if self.mode == "half-duplex":
            log.info(
                "echo guard (half-duplex): Jarvis spoke; %d of %d mic frames held back (loudest %s)",
                stretch.held, stretch.frames, _dbfs_text(stretch.held_peak),
            )
            return
        if not self._blocks:
            needed = "unknown (the echo level is not learned yet)"
        elif stretch.reference_count:
            typical = stretch.reference_sum / stretch.reference_count
            needed = _dbfs_text(max(MIN_VOICE_DBFS, typical + self._echo_level + MARGIN_DB))
        else:
            needed = "unknown (nothing audible played)"
        log.info(
            "echo guard: Jarvis spoke; %d of %d mic frames held back; echo level %.1f dB; loudest held frame %s, "
            "loudest passed frame %s; a voice needs about %s in the mic to get through now",
            stretch.held, stretch.frames, self._echo_level, _dbfs_text(stretch.held_peak),
            _dbfs_text(stretch.passed_peak), needed,
        )


def _clamp(echo_level: float) -> float:
    return min(ECHO_LEVEL_MAX_DB, max(ECHO_LEVEL_MIN_DB, echo_level))


def _dbfs_text(level: float) -> str:
    return "none" if level <= SILENT_DBFS else f"{level:.1f} dBFS"
