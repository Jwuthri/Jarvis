"""Screen and camera frame pacing (design section 9) and the brain's own limit on frames sent to the provider.

The client change-gates frames and sends at most ``capture.pace.screen_fps`` screen frames and
``capture.pace.camera_fps`` camera frames. The brain picks those rates from the conversation state
with ``Pacer`` and, because a client can misbehave, enforces the provider's ceiling on all images
together itself with ``RateGate``. Both are pure and take the clock as an argument, so tests drive time
by hand. Frame bytes never pass through this module; ``FrameCounters`` keeps counts and sizes.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from jarvis.live.base import Capabilities

Clock = Callable[[], float]  # monotonic seconds

HEARTBEAT_S = 30.0  # the client sends an unchanged screen again after this long
IDLE_SCREEN_FPS = 0.33  # the rate while nobody speaks, if the provider's ceiling is higher
# With the screen and the camera both on, the screen gets this share of the rate and the camera the rest.
SCREEN_SHARE = 2 / 3
SPEECH_BUSY_S = 2.0  # user speech keeps the conversation busy this long after it stops
START_BUSY_S = 4.0  # a live run is busy this long after the provider session is ready
MAX_FRAME_BYTES = 2 * 1024 * 1024  # a reassembled screen or camera frame larger than this is dropped
JPEG_MAGIC = b"\xff\xd8\xff"


@dataclass(frozen=True, slots=True)
class Pace:
    """The values of capture.pace."""

    screen_fps: float
    camera_fps: float
    heartbeat_s: float

    def to_json(self) -> dict[str, float]:
        return {"screen_fps": self.screen_fps, "camera_fps": self.camera_fps, "heartbeat_s": self.heartbeat_s}


PAUSED = Pace(screen_fps=0.0, camera_fps=0.0, heartbeat_s=HEARTBEAT_S)


def is_jpeg(data: bytes) -> bool:
    return data.startswith(JPEG_MAGIC)


class Pacer:
    """Chooses the screen and camera frame rates from the conversation state.

    The provider's ``caps.max_fps`` is the ceiling for all images together. The conversation is busy
    while the user speaks and for ``speech_busy_s`` after, while the model speaks, and for
    ``start_busy_s`` after the provider session became ready. Busy gives the ceiling; otherwise
    ``min(ceiling, idle_fps)``. That rate goes to the one source that is on, or is shared when both
    are: ``SCREEN_SHARE`` of it to the screen, the rest to the camera. No frames (0 fps) when the
    session is not live, no source is on, or the provider has no vision.
    """

    def __init__(
        self,
        clock: Clock = time.monotonic,
        *,
        speech_busy_s: float = SPEECH_BUSY_S,
        start_busy_s: float = START_BUSY_S,
        idle_fps: float = IDLE_SCREEN_FPS,
        heartbeat_s: float = HEARTBEAT_S,
    ) -> None:
        self._clock = clock
        self._speech_busy_s = speech_busy_s
        self._start_busy_s = start_busy_s
        self._idle_fps = idle_fps
        self._heartbeat_s = heartbeat_s
        self.reset()

    def reset(self) -> None:
        self._user_speaking = False
        self._speech_end: float | None = None
        self._live_since: float | None = None

    def live_started(self) -> None:
        """The provider session is ready (also after a reconnect). Speech of an earlier run is forgotten."""
        self._live_since = self._clock()
        self._user_speaking = False
        self._speech_end = None

    def speech_started(self) -> None:
        self._user_speaking = True

    def speech_stopped(self) -> None:
        self._user_speaking = False
        self._speech_end = self._clock()

    def busy(self, *, model_speaking: bool) -> bool:
        return model_speaking or self._user_speaking or self.busy_ends_in(model_speaking=False) is not None

    def busy_ends_in(self, *, model_speaking: bool) -> float | None:
        """Seconds until the conversation stops being busy by the passing of time alone.

        None when that cannot happen by time alone: it is not busy, or someone is speaking (an event
        then changes it).
        """
        if model_speaking or self._user_speaking:
            return None
        now = self._clock()
        ends = [
            start + window - now
            for start, window in ((self._speech_end, self._speech_busy_s), (self._live_since, self._start_busy_s))
            if start is not None and start + window > now
        ]
        return max(ends) if ends else None

    def pace(
        self, caps: Capabilities, *, live: bool, screen_on: bool, model_speaking: bool, camera_on: bool = False
    ) -> Pace:
        if not live or not (screen_on or camera_on) or caps.video == "none" or caps.max_fps <= 0:
            return Pace(screen_fps=0.0, camera_fps=0.0, heartbeat_s=self._heartbeat_s)
        ceiling = float(caps.max_fps)
        fps = ceiling if self.busy(model_speaking=model_speaking) else min(ceiling, self._idle_fps)
        if screen_on and camera_on:
            return Pace(screen_fps=fps * SCREEN_SHARE, camera_fps=fps - fps * SCREEN_SHARE, heartbeat_s=self._heartbeat_s)
        return Pace(screen_fps=fps if screen_on else 0.0, camera_fps=fps if camera_on else 0.0, heartbeat_s=self._heartbeat_s)


class RateGate:
    """Lets one item through per ``1 / max_fps`` seconds."""

    def __init__(self, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._last: float | None = None

    def wait_s(self, max_fps: float) -> float:
        """Seconds until the next item may pass: 0 now, ``math.inf`` if max_fps allows none."""
        if max_fps <= 0:
            return math.inf
        if self._last is None:
            return 0.0
        return max(0.0, self._last + 1 / max_fps - self._clock())

    def passed(self) -> None:
        """Record that an item went through now."""
        self._last = self._clock()


class FrameCounters:
    """Counts and sizes of the frames of one source for the session log; never the bytes themselves."""

    def __init__(self) -> None:
        self.frames = 0  # complete frames reassembled from pieces
        self.forwarded = 0
        self.bytes_forwarded = 0
        self.largest_bytes = 0
        self.dropped: dict[str, int] = {}  # by reason, malformed piece sequences included

    def frame(self, size: int) -> None:
        self.frames += 1
        self.largest_bytes = max(self.largest_bytes, size)

    def forward(self, size: int) -> None:
        self.forwarded += 1
        self.bytes_forwarded += size

    def drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1

    def summary(self) -> dict[str, Any]:
        return {
            "frames": self.frames,
            "forwarded": self.forwarded,
            "bytes_forwarded": self.bytes_forwarded,
            "largest_bytes": self.largest_bytes,
            "dropped": dict(sorted(self.dropped.items())),
        }
