"""Echo gate: while Jarvis's voice plays, mic frames quieter than a threshold do not reach the provider.

The client's echo canceller leaves part of Jarvis's own voice in the mic, and the provider's turn
detection takes that leftover for the user and interrupts the reply. Real barge-in is close, loud
speech, so it passes; once a frame passes, the gate stays open for HOLD_S so the quieter syllables of
the same phrase are not cut. When nothing plays, every frame passes.
"""

from __future__ import annotations

import logging
import math
import sys
import time
from array import array
from collections.abc import Callable

log = logging.getLogger(__name__)

# ponytail: the calibration knob is --echo-gate-dbfs. Raise it (towards 0) if echo still interrupts,
# lower it if barge-in needs a shout; the per-stretch log line shows the levels on both sides.
DEFAULT_THRESHOLD_DBFS = -30.0
HOLD_S = 0.3
SILENT_DBFS = -120.0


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


class EchoGate:
    def __init__(self, threshold_dbfs: float = DEFAULT_THRESHOLD_DBFS, clock: Callable[[], float] = time.monotonic) -> None:
        self.threshold_dbfs = threshold_dbfs
        self._clock = clock
        self._open_until = -math.inf
        self._playing = False
        # One stretch of playback: frames seen and dropped, and the loudest of each side, for the log.
        self._frames = 0
        self._dropped = 0
        self._dropped_peak = SILENT_DBFS
        self._passed_peak = SILENT_DBFS

    def passes(self, pcm: bytes, playing: bool) -> bool:
        """Whether this mic frame goes to the provider. ``playing``: Jarvis's voice may be playing now."""
        if not playing:
            self._end_stretch()
            return True
        self._playing = True
        self._frames += 1
        level = pcm16_dbfs(pcm)
        now = self._clock()
        if level >= self.threshold_dbfs:
            self._open_until = now + HOLD_S
        if now < self._open_until:
            self._passed_peak = max(self._passed_peak, level)
            return True
        self._dropped += 1
        self._dropped_peak = max(self._dropped_peak, level)
        return False

    def _end_stretch(self) -> None:
        if not self._playing:
            return
        log.info(
            "echo gate: %d of %d mic frames dropped while Jarvis spoke (dropped peak %.1f dBFS, passed peak %.1f dBFS, threshold %.1f)",
            self._dropped, self._frames, self._dropped_peak, self._passed_peak, self.threshold_dbfs,
        )
        self._playing = False
        self._open_until = -math.inf
        self._frames = self._dropped = 0
        self._dropped_peak = self._passed_peak = SILENT_DBFS
