"""Native-resolution snapshots of the shared window: request ids, reassembly of kind-5 pieces, timeouts.

The brain sends ``snapshot.request{id, source}``; the client answers with the image as binary kind-5
pieces (stream = id), or with ``snapshot.failed{id, reason}`` when it cannot take one. When the brain
stops waiting for any other reason it sends ``snapshot.cancel{id}``, so the client stops uploading
pieces nobody reads. One snapshot is requested at a time; calls that come while it is on its way, or
shortly after it arrived, share it. Snapshot bytes stay in memory: this module logs sizes and counts only.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

from jarvis.tools.registry import DeadlineExceeded, Sleep, within
from jarvis.wire import U16_MAX, Frame, PieceAssembler

log = logging.getLogger(__name__)

MediaType = Literal["image/png", "image/jpeg"]
Source = Literal["screen", "camera"]

MAX_SNAPSHOT_BYTES = 12 * 1024 * 1024
# The client's sender moves at most 2 pieces of 8 KB per 20 ms tick (about 800 KB/s), so the wait is in
# two parts: the first piece must come soon (it covers encoding), the whole image may take longer.
# protocol/jarvis.v1.json (x-binary kind 5, "limits") states the same numbers for the client.
FIRST_PIECE_TIMEOUT_S = 4.0
TRANSFER_TIMEOUT_S = 8.0
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
NOT_SHARING = "not_sharing"  # the snapshot.failed reason when the client has no shared window
# The voice model sometimes asks two look_closely calls in one response, one per value (measured:
# 6 of 35 responses with a call). Calls that come within this long after a snapshot arrived read
# that snapshot instead of asking the client for another one.
SHARE_WINDOW_S = 2.0


class SnapshotError(Exception):
    """No snapshot. The message is a short reason the voice model can say."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    data: bytes = field(repr=False)  # never printed, so a logged Snapshot cannot leak the image
    media_type: MediaType


def media_type_of(data: bytes) -> MediaType | None:
    """The image type from the magic bytes, or None if it is neither PNG nor JPEG."""
    if data.startswith(PNG_MAGIC):
        return "image/png"
    if data.startswith(JPEG_MAGIC):
        return "image/jpeg"
    return None


RequestSender = Callable[[int, Source], Awaitable[None]]  # sends snapshot.request{id, source}
CancelSender = Callable[[int], None]  # sends snapshot.cancel{id} without waiting
Clock = Callable[[], float]  # monotonic seconds


@dataclass(slots=True)
class _Pending:
    id: int
    done: asyncio.Future[Snapshot]
    started: asyncio.Future[None]  # set by the first piece
    client_failed: bool = False  # the client said snapshot.failed, so it sends nothing more


@dataclass(slots=True)
class _Fetch:
    """One snapshot request on its way, and the calls of ``take`` waiting for it."""

    source: Source
    share: int  # SnapshotBroker._share when it was requested
    task: asyncio.Task[Snapshot]
    waiters: int = 0


@dataclass(frozen=True, slots=True)
class _Recent:
    snapshot: Snapshot
    source: Source
    share: int
    arrived: float  # clock() when it arrived


class SnapshotBroker:
    """Takes snapshots through the client, one request at a time, shared by the calls that need one together.

    ``take`` allocates a u16 id and sends the request through ``request``. It waits up to
    ``first_piece_timeout_s`` for the first piece, then up to ``transfer_timeout_s`` more for the
    whole image. The session feeds every kind-5 frame to ``piece`` and every snapshot.failed to
    ``failed``. Pieces of any other id than the awaited one are dropped and counted, so a late
    snapshot never answers a newer request. A broken piece sequence, a payload over ``max_bytes`` or a
    payload that is not a PNG or JPEG fails the snapshot at once. Whenever the broker gives up on a
    request the client may still be answering, it calls ``cancel`` with the id.

    A ``take`` of the same source while a snapshot is being fetched waits for that one, and a
    ``take`` up to ``share_window_s`` after a snapshot arrived gets that snapshot; either way all of
    them get the same snapshot or the same SnapshotError. Each caller can be cancelled on its own: the
    request is given up (and ``cancel`` called) only when its last waiting caller is cancelled.
    ``forget`` ends sharing with anything taken before it, for when the shared window may have
    changed. A ``take`` of another source while a snapshot is being fetched fails.
    """

    def __init__(
        self,
        request: RequestSender,
        cancel: CancelSender,
        *,
        sleep: Sleep = asyncio.sleep,
        first_piece_timeout_s: float = FIRST_PIECE_TIMEOUT_S,
        transfer_timeout_s: float = TRANSFER_TIMEOUT_S,
        max_bytes: int = MAX_SNAPSHOT_BYTES,
        share_window_s: float = SHARE_WINDOW_S,
        clock: Clock = time.monotonic,
    ) -> None:
        self._request = request
        self._cancel = cancel
        self._sleep = sleep
        self._first_piece_timeout_s = first_piece_timeout_s
        self._transfer_timeout_s = transfer_timeout_s
        self._max_bytes = max_bytes
        self._share_window_s = share_window_s
        self._clock = clock
        self._next_id = 0
        self._pending: _Pending | None = None
        self._assembler = self._new_assembler()
        self._fetch: _Fetch | None = None
        self._recent: _Recent | None = None
        self._share = 0  # counts forget() calls; snapshots are shared only within one value
        self.stray_pieces = 0  # kind-5 pieces of an id nobody waits for

    async def take(self, source: Source) -> Snapshot:
        """A snapshot of ``source``, possibly shared (see the class docstring). Raises SnapshotError with a reason the voice model can say."""
        recent = self._recent
        if recent is not None and recent.source == source and recent.share == self._share:
            age = self._clock() - recent.arrived
            if age <= self._share_window_s:
                log.info("snapshot of %d bytes shared, %.2f s after it arrived", len(recent.snapshot.data), age)
                return recent.snapshot
        fetch = self._fetch
        if fetch is None:
            task = asyncio.get_running_loop().create_task(self._fetch_new(source))
            fetch = self._fetch = _Fetch(source, self._share, task)
            task.add_done_callback(lambda done, fetch=fetch: self._fetched(fetch))
        elif fetch.source != source or fetch.share != self._share:
            raise SnapshotError("another snapshot is still being taken")
        else:
            log.info("snapshot request shared by %d calls", fetch.waiters + 1)
        fetch.waiters += 1
        try:
            return await asyncio.shield(fetch.task)
        except asyncio.CancelledError:
            if fetch.waiters == 1 and not fetch.task.done():
                # The last caller waiting for it: the request is given up, and its cleanup (which
                # cancels it in the client) has run before this caller's cancellation completes.
                if self._fetch is fetch:
                    self._fetch = None
                fetch.task.cancel()
                await asyncio.gather(fetch.task, return_exceptions=True)
            raise
        finally:
            fetch.waiters -= 1

    def forget(self) -> None:
        """The shared window may have changed (sharing stopped or started, another browser, a halt): never share an earlier snapshot."""
        self._share += 1
        self._recent = None

    def _fetched(self, fetch: _Fetch) -> None:
        if self._fetch is fetch:
            self._fetch = None
        task = fetch.task
        if task.cancelled() or task.exception() is not None:
            return
        if fetch.share == self._share:
            self._recent = _Recent(task.result(), fetch.source, fetch.share, self._clock())

    async def _fetch_new(self, source: Source) -> Snapshot:
        snapshot_id = self._next_id
        self._next_id = (self._next_id + 1) & U16_MAX
        loop = asyncio.get_running_loop()
        pending = self._pending = _Pending(snapshot_id, loop.create_future(), loop.create_future())
        self._assembler = self._new_assembler()
        try:
            await self._request(snapshot_id, source)
            try:
                snapshot = await self._receive(pending)
            except BaseException:
                if not pending.client_failed:
                    self._cancel(snapshot_id)
                raise
        finally:
            # A request given up while its cleanup waited may already have been followed by a newer one.
            if self._pending is pending:
                self._pending = None
                # A partial payload of this id must not stay behind for the next one.
                self._assembler = self._new_assembler()
        log.info("snapshot %d received: %d bytes, %s", snapshot_id, len(snapshot.data), snapshot.media_type)
        return snapshot

    async def _receive(self, pending: _Pending) -> Snapshot:
        try:
            await within(
                asyncio.wait((pending.started, pending.done), return_when=asyncio.FIRST_COMPLETED),
                self._first_piece_timeout_s,
                self._sleep,
            )
        except DeadlineExceeded:
            log.warning("snapshot %d: no piece arrived within %g s", pending.id, self._first_piece_timeout_s)
            raise SnapshotError(f"the browser sent no snapshot within {self._first_piece_timeout_s:g} seconds") from None
        try:
            return await within(pending.done, self._transfer_timeout_s, self._sleep)
        except DeadlineExceeded:
            log.warning("snapshot %d: incomplete %g s after its first piece", pending.id, self._transfer_timeout_s)
            raise SnapshotError(f"the snapshot took longer than {self._transfer_timeout_s:g} seconds to arrive") from None

    def piece(self, frame: Frame) -> None:
        """One kind-5 frame from the client."""
        pending = self._pending
        if pending is None or frame.stream != pending.id:
            self.stray_pieces += 1
            log.debug("snapshot piece of id %d dropped (%d bytes): no snapshot with that id is awaited", frame.stream, len(frame.payload))
            return
        if not pending.started.done():
            pending.started.set_result(None)
        data = self._assembler.add(frame)
        if data is None:
            return
        media_type = media_type_of(data)
        if media_type is None:
            log.warning("snapshot %d of %d bytes is neither PNG nor JPEG", pending.id, len(data))
            self._fail(SnapshotError("the snapshot was not a PNG or JPEG image"))
            return
        if not pending.done.done():
            pending.done.set_result(Snapshot(data, media_type))

    def failed(self, snapshot_id: int, reason: str) -> None:
        """The client's snapshot.failed."""
        pending = self._pending
        if pending is None or pending.id != snapshot_id:
            log.info("snapshot.failed for id %d ignored: no snapshot with that id is awaited", snapshot_id)
            return
        log.info("snapshot %d failed in the client: %s", snapshot_id, reason)
        pending.client_failed = True
        if reason == NOT_SHARING:
            self._fail(SnapshotError("the user is not sharing a window"))
        else:
            self._fail(SnapshotError("the browser could not take a snapshot"))

    def fail_pending(self, reason: str) -> None:
        """Fail the awaited snapshot, if any, with ``reason`` (for example the client disconnected)."""
        if self._pending is not None:
            self._fail(SnapshotError(reason))

    def _new_assembler(self) -> PieceAssembler:
        return PieceAssembler(self._max_bytes, self._on_drop)

    def _on_drop(self, reason: str) -> None:
        log.warning("snapshot pieces dropped: %s", reason)
        if reason == "oversize":
            limit = f"{self._max_bytes / (1024 * 1024):g} MB" if self._max_bytes >= 1024 * 1024 else f"{self._max_bytes} bytes"
            self._fail(SnapshotError(f"the snapshot was larger than {limit}"))
        else:
            self._fail(SnapshotError(f"the snapshot arrived broken ({reason.replace('_', ' ')})"))

    def _fail(self, error: SnapshotError) -> None:
        if self._pending is not None and not self._pending.done.done():
            self._pending.done.set_exception(error)
