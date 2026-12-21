"""Echo cancellation in the brain: WebRTC AEC3 (LiveKit's prebuilt build) on the mic stream.

A client that cannot cancel Jarvis's voice well itself (Apple's voice processing leaves bursts of echo with a USB
webcam mic and the built-in speakers) sends what its speakers played as kind-6 frames, in the same tick as the mic
audio captured meanwhile. The canceller takes that as its reference and removes Jarvis's voice from the mic before
the echo guard and the provider see it. It starts with the first kind-6 frame, so a client that sends none (one with
its own canceller) gets its mic unchanged.

Both streams go through AEC3 in 10 ms blocks; the reference block goes in before the mic block of the same moment.
AEC3 estimates the delay of the speakers, the room and the mic itself.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

BLOCK_S = 0.01  # AEC3 takes exactly 10 ms per call


def available() -> bool:
    """Whether the canceller can run (the optional livekit package is installed)."""
    try:
        from livekit import rtc  # noqa: F401
    except ImportError:
        return False
    return True


class EchoCanceller:
    """AEC3 on PCM16 LE mono mic audio at ``in_rate``, with played audio at ``out_rate`` as its reference."""

    def __init__(self, *, in_rate: int, out_rate: int) -> None:
        from livekit import rtc

        self._rtc = rtc
        self._apm = rtc.AudioProcessingModule(echo_cancellation=True, noise_suppression=True, high_pass_filter=True)
        self._in_rate = in_rate
        self._out_rate = out_rate
        self._in_block = 2 * round(in_rate * BLOCK_S)
        self._out_block = 2 * round(out_rate * BLOCK_S)
        self._played = b""  # less than one reference block, waiting for more
        self._mic = b""  # less than one mic block, waiting for more

    def played(self, pcm: bytes) -> None:
        """Audio the client's speakers played (silence included), in order."""
        data = self._played + pcm
        whole = len(data) - len(data) % self._out_block
        for i in range(0, whole, self._out_block):
            frame = self._rtc.AudioFrame(data[i : i + self._out_block], self._out_rate, 1, self._out_block // 2)
            self._apm.process_reverse_stream(frame)
        self._played = data[whole:]

    def mic(self, pcm: bytes) -> bytes:
        """The mic audio with the echo removed. Whole 10 ms blocks come out; a remainder waits for the next call."""
        data = self._mic + pcm
        whole = len(data) - len(data) % self._in_block
        out = bytearray()
        for i in range(0, whole, self._in_block):
            frame = self._rtc.AudioFrame(data[i : i + self._in_block], self._in_rate, 1, self._in_block // 2)
            self._apm.process_stream(frame)
            out += bytes(frame.data)
        self._mic = data[whole:]
        return bytes(out)
