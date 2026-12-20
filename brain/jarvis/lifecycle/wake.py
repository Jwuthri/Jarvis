"""Waking from standby by voice: an energy gate on the mic audio, and the audio kept for the new connection.

In standby no mic audio goes to anyone. The session feeds every mic chunk to ``EnergyGate`` and keeps
the newest ``PREROLL_S`` of it in a ``PcmWindow``. When the gate opens, the session connects to the
provider and sends that window first, then the audio that arrived while it connected, so the first
words are not lost. Both are pure (no clock, no I/O) and hold audio in memory only.

The gate's thresholds are design values, not measurements: no microphone was tested with them.
"""

from __future__ import annotations

import math
import sys
from array import array
from collections import deque

SPEECH_WINDOW_MS = 500  # the gate looks at this much of the newest audio
SPEECH_MIN_MS = 300  # and opens when at least this much of it is loud enough
MARGIN_DB = 10.0  # loud enough: this far above the noise floor
MIN_SPEECH_DBFS = -50.0  # and at least this loud, so faint hiss over digital silence never counts
# The noise floor follows a quieter level at once and a louder one with this time constant, so steady
# noise (a fan, an air conditioner) stops counting as speech after a few seconds.
FLOOR_RISE_S = 2.0
SILENCE_DBFS = -100.0  # the level of all-zero audio, which has no logarithm
PREROLL_S = 2.0  # the audio before the gate opened that the new connection gets
WAKE_AUDIO_MAX_S = 10.0  # at most this much audio waits for the connection; the oldest goes first


def pcm_bytes(rate: int, seconds: float) -> int:
    """Bytes of PCM16 mono audio at ``rate`` Hz that last ``seconds``."""
    return 2 * int(rate * seconds)


def level_dbfs(pcm: bytes) -> float:
    """The RMS level of PCM16 LE mono samples in dB below full scale; SILENCE_DBFS for silence or no samples."""
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if not samples:
        return SILENCE_DBFS
    if sys.byteorder == "big":
        samples.byteswap()
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    if rms == 0:
        return SILENCE_DBFS
    return max(SILENCE_DBFS, 20 * math.log10(rms / 32768))


class EnergyGate:
    """Opens when the mic level stays above an adaptive noise floor for ``speech_ms`` within ``window_ms``.

    The floor starts at the level of the first chunk, drops at once to any quieter level, and rises
    towards a louder one with the time constant ``floor_rise_s``. A chunk counts as speech when its
    level is at least ``margin_db`` above the floor and at least ``min_speech_dbfs``.
    """

    def __init__(
        self,
        rate: int,
        *,
        window_ms: int = SPEECH_WINDOW_MS,
        speech_ms: int = SPEECH_MIN_MS,
        margin_db: float = MARGIN_DB,
        min_speech_dbfs: float = MIN_SPEECH_DBFS,
        floor_rise_s: float = FLOOR_RISE_S,
    ) -> None:
        if rate <= 0:
            raise ValueError(f"rate must be positive, got {rate}")
        if not 0 < speech_ms <= window_ms:
            raise ValueError(f"speech_ms must be in (0, window_ms], got {speech_ms} and {window_ms}")
        if floor_rise_s <= 0:
            raise ValueError(f"floor_rise_s must be positive, got {floor_rise_s}")
        self._rate = rate
        self._window_samples = rate * window_ms // 1000
        self._speech_samples = rate * speech_ms // 1000
        self._margin_db = margin_db
        self._min_speech_dbfs = min_speech_dbfs
        self._floor_rise_s = floor_rise_s
        self._floor: float | None = None
        self._chunks: deque[tuple[int, bool]] = deque()  # (samples, loud enough) of the newest audio
        self._span = 0  # samples in _chunks
        self._loud = 0  # loud samples in _chunks

    @property
    def floor_dbfs(self) -> float | None:
        return self._floor

    def feed(self, pcm: bytes) -> bool:
        """Take the next mic chunk; True when the gate opens with it. The window starts empty again after."""
        samples = len(pcm) // 2
        if samples == 0:
            return False
        level = level_dbfs(pcm)
        if self._floor is None:
            self._floor = level
        loud = level >= self._floor + self._margin_db and level >= self._min_speech_dbfs
        if level < self._floor:
            self._floor = level
        else:
            self._floor += (level - self._floor) * (1 - math.exp(-samples / self._rate / self._floor_rise_s))
        self._chunks.append((samples, loud))
        self._span += samples
        self._loud += samples if loud else 0
        while self._span - self._chunks[0][0] >= self._window_samples:
            old, old_loud = self._chunks.popleft()
            self._span -= old
            self._loud -= old if old_loud else 0
        if self._loud < self._speech_samples:
            return False
        self._chunks.clear()
        self._span = self._loud = 0
        return True


class PcmWindow:
    """The newest mic audio up to ``max_bytes``, kept as the chunks it arrived in; the oldest go first."""

    def __init__(self, max_bytes: int) -> None:
        if max_bytes <= 0:
            raise ValueError(f"max_bytes must be positive, got {max_bytes}")
        self._max_bytes = max_bytes
        self._chunks: deque[bytes] = deque()
        self._size = 0

    @property
    def size(self) -> int:
        return self._size

    def __bool__(self) -> bool:
        return bool(self._chunks)

    def append(self, chunk: bytes) -> None:
        self._chunks.append(chunk)
        self._size += len(chunk)
        while self._size > self._max_bytes:
            self._size -= len(self._chunks.popleft())

    def popleft(self) -> bytes:
        chunk = self._chunks.popleft()
        self._size -= len(chunk)
        return chunk

    def resized(self, max_bytes: int) -> PcmWindow:
        """A new window of ``max_bytes`` that holds this one's newest audio that fits."""
        window = PcmWindow(max_bytes)
        for chunk in self._chunks:
            window.append(chunk)
        return window
