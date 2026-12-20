"""Audio helpers for the scripts that talk to real providers."""

import array
import wave
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"  # short spoken sentences made with the macOS `say` command


def read_pcm(path: Path, threshold: int = 500) -> tuple[bytes, int]:
    """Return 16-bit mono PCM bytes (trailing silence trimmed) and the sample rate of a WAV fixture.

    Trimming matters: `say` leaves about 220 ms of silence at the end, and the latency clock starts
    when the last chunk is sent, so untrimmed fixtures would under-report latency by that much.
    """
    with wave.open(str(path), "rb") as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2, "fixture must be 16-bit mono"
        samples = array.array("h", w.readframes(w.getnframes()))
        rate = w.getframerate()
    end = max(i for i, x in enumerate(samples) if abs(x) > threshold) + 1
    return samples[:end].tobytes(), rate


def chunks(pcm: bytes, rate: int, ms: int = 40):
    """Yield PCM chunks of `ms` milliseconds each."""
    step = rate * 2 * ms // 1000
    for i in range(0, len(pcm), step):
        yield pcm[i : i + step]


def silence(rate: int, ms: int) -> bytes:
    return b"\x00\x00" * (rate * ms // 1000)
