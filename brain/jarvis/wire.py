"""Binary media frames and protocol constants of the client-brain WebSocket protocol (v1).

Every binary WebSocket message is one frame: a 16-byte big-endian header ``>BBHIQ``
(kind u8, flags u8, stream u16, seq u32, t_us u64) followed by the payload.
``protocol/jarvis.v1.json`` (top-level ``x-binary``) documents the same layout for the web client.
"""

from __future__ import annotations

import struct
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum

PROTOCOL_VERSION = 1

HEADER = struct.Struct(">BBHIQ")
HEADER_SIZE = HEADER.size

FLAG_FIRST = 1
FLAG_LAST = 2
_KNOWN_FLAGS = FLAG_FIRST | FLAG_LAST

U16_MAX = 2**16 - 1
U32_MAX = 2**32 - 1
U64_MAX = 2**64 - 1


class Kind(IntEnum):
    """Binary frame kinds. The direction is fixed per kind."""

    MIC = 1  # client to brain: PCM16 LE mono at welcome.audio.in_rate, stream 0
    SCREEN = 2  # client to brain: screen JPEG piece, stream = frame id
    CAMERA = 3  # client to brain: camera JPEG piece, stream = frame id
    VOICE = 4  # brain to client: PCM16 LE mono at welcome.audio.out_rate, stream = response number & 0xFFFF
    SNAPSHOT = 5  # client to brain: snapshot piece (PNG or JPEG), stream = snapshot id
    PLAYED = 6  # client to brain: PCM16 LE mono at welcome.audio.out_rate that its speakers played, stream 0


class CloseCode(IntEnum):
    """Application WebSocket close codes."""

    PROTOCOL_VERSION = 4400
    BAD_TOKEN = 4401  # bad or missing token, or no hello within 2 s
    BAD_ORIGIN = 4403  # Host or Origin is not a loopback origin
    TAKEN_OVER = 4409  # another client took over the session
    SERVICE_RESTART = 1012  # the brain restarts with new settings; the client reconnects (not fatal)


class WireError(ValueError):
    """A frame cannot be encoded or decoded."""


@dataclass(frozen=True, slots=True)
class Frame:
    kind: Kind
    flags: int
    stream: int
    seq: int
    t_us: int
    payload: bytes


def _check_range(name: str, value: int, maximum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WireError(f"{name} must be an int, got {type(value).__name__}")
    if not 0 <= value <= maximum:
        raise WireError(f"{name}={value} is outside 0..{maximum}")


def encode_frame(
    kind: Kind | int,
    payload: bytes | bytearray | memoryview,
    *,
    stream: int = 0,
    seq: int,
    t_us: int,
    flags: int = 0,
) -> bytes:
    """Build one binary frame. Raises WireError on an unknown kind, an undefined flag bit or an out-of-range field."""
    try:
        kind = Kind(kind)
    except ValueError:
        raise WireError(f"unknown frame kind {kind!r}") from None
    _check_range("flags", flags, 0xFF)
    if flags & ~_KNOWN_FLAGS:
        raise WireError(f"flags={flags:#04x} sets bits other than FIRST and LAST")
    _check_range("stream", stream, U16_MAX)
    _check_range("seq", seq, U32_MAX)
    _check_range("t_us", t_us, U64_MAX)
    return HEADER.pack(kind, flags, stream, seq, t_us) + bytes(payload)


def decode_frame(data: bytes | bytearray | memoryview) -> Frame:
    """Parse one binary frame. Raises WireError on data shorter than the header or an unknown kind.

    Flag bits other than FIRST and LAST are kept as received, so a later minor version can add flags.
    """
    data = bytes(data)
    if len(data) < HEADER_SIZE:
        raise WireError(f"frame of {len(data)} bytes is shorter than the {HEADER_SIZE}-byte header")
    kind, flags, stream, seq, t_us = HEADER.unpack_from(data)
    try:
        kind = Kind(kind)
    except ValueError:
        raise WireError(f"unknown frame kind {kind}") from None
    return Frame(kind=kind, flags=flags, stream=stream, seq=seq, t_us=t_us, payload=data[HEADER_SIZE:])


class SeqCounter:
    """Per-kind sequence numbers for one sender: 0, 1, 2, ... wrapping from 2**32 - 1 back to 0."""

    def __init__(self) -> None:
        self._next: defaultdict[Kind, int] = defaultdict(int)

    def next(self, kind: Kind) -> int:
        """Return the seq for the next frame of this kind and advance the counter."""
        seq = self._next[kind]
        self._next[kind] = (seq + 1) & U32_MAX
        return seq


class PieceAssembler:
    """Joins the FIRST..LAST pieces of one image kind back into whole payloads, one payload at a time.

    The sender finishes one payload before it starts the next, and seq counts per kind, so the pieces
    of one payload carry one stream id and consecutive seq numbers. Anything else drops the payload
    in assembly and is reported to ``on_drop`` with a reason:

    - ``unfinished``: a FIRST piece came before the LAST piece of the payload in assembly;
    - ``interleaved``: a piece of another stream id, without FIRST, came during assembly;
    - ``missing_piece``: a seq gap inside the payload;
    - ``oversize``: the payload grew past ``max_bytes``;
    - ``orphan_piece``: a piece without FIRST and nothing in assembly.

    After a drop the remaining pieces of the broken payload are discarded without further reports.
    Stream ids are only compared for equality, so a u16 frame id that wraps needs no special case.
    """

    def __init__(self, max_bytes: int, on_drop: Callable[[str], None]) -> None:
        if max_bytes <= 0:
            raise ValueError(f"max_bytes must be positive, got {max_bytes}")
        self._max_bytes = max_bytes
        self._on_drop = on_drop
        self._stream: int | None = None  # stream id of the payload in assembly
        self._next_seq = 0
        self._parts: list[bytes] = []
        self._size = 0
        self._skip: int | None = None  # stream id whose remaining pieces are discarded after a drop

    def add(self, frame: Frame) -> bytes | None:
        """Take one piece. Returns the whole payload when ``frame`` completes it, otherwise None."""
        last = bool(frame.flags & FLAG_LAST)
        if frame.flags & FLAG_FIRST:
            if self._stream is not None:
                self._drop("unfinished", None)
            self._skip = None
            self._stream = frame.stream
        elif self._stream is None:
            if frame.stream != self._skip:
                self._on_drop("orphan_piece")
            elif last:
                self._skip = None
            return None
        elif frame.stream != self._stream or frame.seq != self._next_seq:
            self._drop("interleaved" if frame.stream != self._stream else "missing_piece", None if last else frame.stream)
            return None
        self._next_seq = (frame.seq + 1) & U32_MAX
        self._size += len(frame.payload)
        if self._size > self._max_bytes:
            self._drop("oversize", None if last else frame.stream)
            return None
        self._parts.append(frame.payload)
        if not last:
            return None
        payload = b"".join(self._parts)
        self._clear()
        return payload

    def _drop(self, reason: str, skip: int | None) -> None:
        self._clear()
        self._skip = skip
        self._on_drop(reason)

    def _clear(self) -> None:
        self._stream = None
        self._parts = []
        self._size = 0


def response_stream(response: int) -> int:
    """The u16 form of a response number, used as the kind-4 stream and in JSON ``response`` fields."""
    return response & U16_MAX


def response_newer(a: int, b: int) -> bool:
    """True if u16 response number ``a`` is newer than ``b`` under modular (serial number) comparison.

    ``a`` is newer when it is 1 to 32767 steps ahead of ``b`` modulo 2**16. Equal numbers are not newer.
    """
    return 0 < ((a - b) & U16_MAX) < 0x8000
