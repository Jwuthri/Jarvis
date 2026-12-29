"""Voice activity and end of turn for the local voice: an energy detector on 20 ms frames, with no package.

The mic audio is PCM16 LE mono at ``IN_RATE``. Input of any length is cut into frames of 320 samples; the
rest waits for the next call. Every count is in samples, never wall time, because audio kept from before a
wake arrives faster than real time.

- The level of a frame is ``20 * log10(rms / 32768)`` in dBFS. A frame of zeros (what the echo guard sends
  instead of Jarvis's own echo) is never voiced and never counts towards the noise floor.
- The noise floor is a low percentile of the levels of the recent non-zero frames, clamped to [-75, -30]
  dBFS. The first 500 ms of non-zero audio calibrate it and can open nothing, so steady noise from a fan
  sets the floor instead of starting speech; speech that began then is kept by the pre-roll.
- A frame is voiced when it is ``margin_db`` above the floor and not quieter than ``min_speech_dbfs``.
- ``start_frames`` voiced frames among the last 6 open a candidate. It becomes speech (event ``start``)
  once it holds ``min_speech_ms`` of voiced frames; a candidate that sees ``end_silence_ms`` of unvoiced
  frames first is dropped and emits nothing, so a cough or a door stops nothing.
- Speech ends (event ``end``) after ``end_silence_ms`` of unvoiced frames, whose audio is cut off, or at
  ``max_utterance_ms``.
- With ``speech`` (turn.TurnModels.speech_gate) a frame is voiced only when that hears speech in it too, so
  music, typing and a door open nothing.
- With ``pauses_ms`` an event ``pause`` comes after that much silence. The backend asks Smart Turn whether the
  sentence sounds finished and ends the turn there with ``finish``; else the silence goes on to ``end_silence_ms``.
"""

from __future__ import annotations

import math
import sys
from array import array
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from jarvis.live.local_voice.base import IN_RATE

FRAME_SAMPLES = IN_RATE // 50  # 20 ms
FRAME_BYTES = 2 * FRAME_SAMPLES
FRAME_MS = 20
RECENT_FRAMES = 6  # the window of the start rule
CALIBRATION_FRAMES = 25  # 500 ms of non-zero audio set the first noise floor
FLOOR_EVERY_FRAMES = 10  # the floor is recomputed this often once calibrated
FLOOR_MIN_DBFS = -75.0
FLOOR_MAX_DBFS = -30.0
CALIBRATION_FLOOR_DBFS = -50.0  # the floor is never above this while it calibrates


@dataclass(frozen=True, slots=True)
class VadSettings:
    margin_db: float = 12.0  # speech is at least this much louder than the noise floor
    min_speech_dbfs: float = -45.0  # and never quieter than this
    start_frames: int = 4  # voiced frames among the last 6 that open a candidate utterance
    min_speech_ms: int = 200  # voiced time a candidate needs before it counts as speech
    end_silence_ms: int = 700  # unvoiced time that ends the turn (--vad-silence-ms)
    pauses_ms: tuple[int, ...] = ()  # unvoiced times, below end_silence_ms, that make a "pause" event
    max_utterance_ms: int = 20000  # longest utterance; it ends there
    preroll_ms: int = 500  # audio kept before the start frame
    floor_window_ms: int = 3000  # the noise floor is a low percentile of this much recent audio
    floor_percentile: float = 10.0
    tail_ms: int = 0  # Retain quiet final consonants for recognizers that benefit from context.

    def __post_init__(self) -> None:
        if not 1 <= self.start_frames <= RECENT_FRAMES:
            raise ValueError(f"start_frames must be 1 to {RECENT_FRAMES}, got {self.start_frames}")
        for name in ("min_speech_ms", "end_silence_ms", "max_utterance_ms", "floor_window_ms"):
            if getattr(self, name) < FRAME_MS:
                raise ValueError(f"{name} must be at least {FRAME_MS} ms, got {getattr(self, name)}")
        if not 0 <= self.tail_ms <= self.end_silence_ms:
            raise ValueError("tail_ms must fit inside the endpoint silence")
        if self.preroll_ms < 0:
            raise ValueError(f"preroll_ms must not be negative, got {self.preroll_ms}")
        if not 0.0 <= self.floor_percentile <= 100.0:
            raise ValueError(f"floor_percentile must be 0 to 100, got {self.floor_percentile}")


@dataclass(frozen=True, slots=True)
class VadEvent:
    kind: Literal["start", "pause", "end"]
    pcm: bytes = b""  # "end": the utterance, pre-roll included, trailing silence cut
    voiced_ms: int = 0  # "end"
    level_db: float = 0.0  # "end": mean level of the voiced frames minus the floor at the end, in dB
    silence_ms: int = 0  # Quiet audio retained at the end of a pause or completed turn.
    at: int = 0  # "pause": which silence it is, for ``finish``


def frame_level(frame: bytes) -> float | None:
    """The level of one frame in dBFS, or None for a frame of zeros."""
    samples = array("h")
    samples.frombytes(frame)
    if sys.byteorder == "big":
        samples.byteswap()
    power = sum(s * s for s in samples)
    if power == 0:
        return None
    return 20.0 * math.log10(math.sqrt(power / len(samples)) / 32768.0)


class Vad:
    """Finds the start and the end of each utterance in a stream of mic audio."""

    def __init__(self, settings: VadSettings, speech: Callable[[bytes], bool] | None = None) -> None:
        self._settings = settings
        self._speech = speech
        self._pauses = {-(-ms // FRAME_MS) for ms in settings.pauses_ms}
        self._min_speech_frames = -(-settings.min_speech_ms // FRAME_MS)
        self._end_frames = -(-settings.end_silence_ms // FRAME_MS)
        self._max_frames = settings.max_utterance_ms // FRAME_MS
        self._buffer = bytearray()
        self._levels: deque[float] = deque(maxlen=max(1, settings.floor_window_ms // FRAME_MS))
        self._nonzero = 0  # non-zero frames seen, for calibration and the recompute schedule
        self._floor = CALIBRATION_FLOOR_DBFS
        self._preroll: deque[bytes] = deque(maxlen=settings.preroll_ms // FRAME_MS)
        self._recent: deque[float | None] = deque(maxlen=RECENT_FRAMES)  # the level of each voiced frame, else None
        self._reset_utterance()

    @property
    def floor_db(self) -> float:
        """The noise floor in dBFS."""
        return self._floor

    def reset(self) -> None:
        """Drop an open utterance or candidate; the noise floor stays."""
        self._reset_utterance()
        self._preroll.clear()
        self._recent.clear()

    def feed(self, pcm: bytes) -> list[VadEvent]:
        """Take mic audio; return the events it completes, in order."""
        self._buffer += pcm
        events: list[VadEvent] = []
        whole = len(self._buffer) - len(self._buffer) % FRAME_BYTES
        for offset in range(0, whole, FRAME_BYTES):
            event = self._frame(bytes(self._buffer[offset : offset + FRAME_BYTES]))
            if event is not None:
                events.append(event)
        del self._buffer[:whole]
        return events

    def finish(self, at: int) -> VadEvent | None:
        """End the turn in the silence ``at`` of a pause event, or None when the user spoke again since."""
        if not self._started or not self._silent_run or self._frame_count - self._silent_run != at:
            return None
        return self._end(cut=self._silent_run)

    # Internals.

    def _reset_utterance(self) -> None:
        self._open = False  # a candidate (or speech) holds frames
        self._started = False  # the candidate became speech
        self._frames: list[bytes] = []
        self._frame_count = 0  # frames since the candidate opened, pre-roll left out
        self._voiced_frames = 0
        self._voiced_levels = 0.0
        self._silent_run = 0

    def _frame(self, frame: bytes) -> VadEvent | None:
        level = frame_level(frame)
        if level is not None:
            self._learn_floor(level)
        speech = self._speech is None or self._speech(frame)  # it hears every frame, quiet ones too
        voiced = speech and level is not None and level >= max(self._floor + self._settings.margin_db, self._settings.min_speech_dbfs)
        if not self._open:
            recent = [lvl for lvl in list(self._recent)[1 - RECENT_FRAMES :] if lvl is not None]
            calibrated = self._nonzero >= CALIBRATION_FRAMES
            if calibrated and len(recent) + voiced >= self._settings.start_frames:
                # The voiced frames that opened it are in its pre-roll, and count.
                self._open = True
                self._frames = list(self._preroll)
                self._preroll.clear()
                self._voiced_frames = len(recent)
                self._voiced_levels = sum(recent)
            else:
                self._recent.append(level if voiced else None)
                self._preroll.append(frame)
                return None
        self._recent.append(level if voiced else None)
        self._frames.append(frame)
        self._frame_count += 1
        if voiced:
            assert level is not None
            self._voiced_frames += 1
            self._voiced_levels += level
            self._silent_run = 0
        else:
            self._silent_run += 1
        if not self._started:
            if self._voiced_frames >= self._min_speech_frames:
                self._started = True
                return VadEvent("start")
            if self._silent_run >= self._end_frames:
                self._close()
            return None
        if self._silent_run >= self._end_frames:
            return self._end(cut=self._silent_run)
        if self._frame_count >= self._max_frames:
            return self._end(cut=self._silent_run)
        if self._silent_run in self._pauses:
            return VadEvent(
                "pause", pcm=b"".join(self._frames), silence_ms=self._silent_run * FRAME_MS, at=self._frame_count - self._silent_run,
            )
        return None

    def _end(self, *, cut: int) -> VadEvent:
        tail = min(cut, self._settings.tail_ms // FRAME_MS)
        cut -= tail
        frames = self._frames[: len(self._frames) - cut]
        mean = self._voiced_levels / self._voiced_frames if self._voiced_frames else self._floor
        event = VadEvent(
            "end",
            pcm=b"".join(frames),
            silence_ms=tail * FRAME_MS,
            voiced_ms=self._voiced_frames * FRAME_MS,
            level_db=mean - self._floor,
        )
        self._close()
        return event

    def _close(self) -> None:
        """End the candidate or utterance; its last frames become the pre-roll of the next one."""
        held = self._frames
        self._reset_utterance()
        self._preroll.clear()
        self._preroll.extend(held)  # the deque keeps only the newest pre-roll frames

    def _learn_floor(self, level: float) -> None:
        self._levels.append(level)
        self._nonzero += 1
        calibrating = self._nonzero <= CALIBRATION_FRAMES
        if not calibrating and self._nonzero % FLOOR_EVERY_FRAMES:
            return
        ordered = sorted(self._levels)
        floor = ordered[int(self._settings.floor_percentile / 100.0 * (len(ordered) - 1))]
        # The last calibration frame is the first that may open a candidate: it sees the learned floor,
        # so steady noise from the start never opens one.
        if self._nonzero < CALIBRATION_FRAMES:
            floor = min(CALIBRATION_FLOOR_DBFS, floor)
        self._floor = min(FLOOR_MAX_DBFS, max(FLOOR_MIN_DBFS, floor))
