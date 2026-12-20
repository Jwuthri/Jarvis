"""Gemini Live adapter (``BidiGenerateContent``; default ``gemini-live-1``) implementing ``LiveBackend``.

The adapter speaks Live API wire messages (see ``gemini_codec``) through a ``Transport``. The real
transport, ``GenaiLiveTransport``, uses the ``google-genai`` SDK, pinned at ``google-genai==3.9.0``
(released 2026-12-09/10 per its changelog and PyPI; the newest release at least 7 days old on
2026-12-19). The SDK is needed because the documented WebSocket takes the API key as a URL query
parameter (``?key=``), which only our code could build: through the SDK our code never reads, sets
or logs a key. ``genai.Client()`` finds its own credentials (on the Developer API the
``GEMINI_API_KEY`` or ``GOOGLE_API_KEY`` environment variable; on Vertex AI application default
credentials plus ``GOOGLE_CLOUD_PROJECT`` and ``GOOGLE_CLOUD_LOCATION``). ``google.genai`` is imported
only inside ``GenaiLiveTransport.connect``, so this module imports anywhere; tests inject an
in-memory transport through ``transport_factory`` or a fake ``google.genai`` module.

Documentation read on 2026-12-19: the pages listed in ``gemini_codec``'s docstring. Assumptions
beyond that documentation are listed there (A1-A10), plus one here:

- A11 ``client.aio.live.connect`` sends the setup and returns only after the server's
  ``setupComplete``, which it consumes; the transport therefore reports ``{"setupComplete": {}}`` as
  its first message. ``session.receive()`` ends after each ``turnComplete`` and is called again.

Also read on 2026-12-19, for how setup failures surface: the google-genai v3.9.0 sources
``google/genai/live.py`` (``AsyncLive.connect``: a ``ConnectionClosed`` after the setup is sent
becomes ``errors.APIError.raise_error(code, reason)`` with the close code, 1006 when no close frame
came; ``AsyncSession.receive`` stops at ``turnComplete``, or at ``interactionStatus`` IDLE when that
field is set) and ``google/genai/errors.py`` (``APIError.code``), from
https://raw.githubusercontent.com/googleapis/python-genai/v3.9.0/google/genai/. A refused WebSocket
upgrade is raised by the websockets library before that code runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Any, Protocol

from jarvis.live import gemini_codec as codec
from jarvis.live.base import (
    BackendClosedError,
    Capabilities,
    Closed,
    Error,
    LiveEvent,
    Ready,
    SessionConfig,
    TextKind,
    ToolCancel,
    ToolScheduling,
)

log = logging.getLogger(__name__)

SDK_REQUIREMENT = "google-genai==3.9.0"
RETRY_DELAYS_S = (0.5, 1.0, 2.0, 4.0)
CONNECT_TIMEOUT_S = 15.0
MIC_BUFFER_S = 5.0
NOTIFY_SILENCE_S = 0.7
# How long after the user's turn ended, or after the adapter asked for a reply, the adapter waits for
# the model's turn before it takes the model as idle: with proactive audio it may answer nothing.
REPLY_WAIT_S = 3.0
# A goAway is acted on when the conversation is quiet, at the latest this long before the deadline.
GO_AWAY_MARGIN_S = 2.0
MAX_FPS = 1.0  # documented: at most one frame per second


def _now_us() -> int:
    return time.monotonic_ns() // 1000


class TransportClosed(ConnectionError):
    """The provider connection ended. The message says why; it never contains a secret."""


class ProviderConnectError(ConnectionError):
    """The session setup failed.

    ``refused`` True: the provider refused it (an invalid config or resumption handle, credentials,
    the model; see ``gemini_codec.setup_refused``). False: it was cut short (an abnormal close, an
    internal error, a rate limit) and the same setup, handle included, is tried again. ``code`` is
    the WebSocket close code or HTTP status when the SDK gave one.
    """

    def __init__(self, message: str, *, refused: bool, code: int | None = None) -> None:
        super().__init__(message)
        self.refused = refused
        self.code = code


class Transport(Protocol):
    """One provider connection that exchanges Live API wire messages."""

    async def send(self, message: dict[str, Any]) -> None:
        """Send one client message. Raises TransportClosed if the connection is gone."""
        ...

    async def recv(self) -> dict[str, Any]:
        """The next server message. Raises TransportClosed when the connection ends."""
        ...

    async def close(self) -> None: ...


TransportFactory = Callable[[str, dict[str, Any]], Awaitable[Transport]]  # (model id, LiveConnectConfig) -> transport


class GenaiLiveTransport:
    """A Live API session through the ``google-genai`` SDK (see the module docstring)."""

    def __init__(self, manager: Any, session: Any) -> None:
        self._manager = manager
        self._session = session
        self._iterator: AsyncIterator[Any] | None = None
        self._fresh = False  # the current receive() iterator has yielded nothing yet
        self._pending: deque[dict[str, Any]] = deque([{"setupComplete": {}}])  # A11

    @classmethod
    async def connect(cls, model: str, config: dict[str, Any], *, platform: codec.Platform) -> GenaiLiveTransport:
        from google import genai  # the user's machine only; never imported where model APIs are not allowed
        from google.genai import types

        if platform == "developer":
            client = genai.Client(http_options=types.HttpOptions(api_version="v1beta"))
        else:
            client = genai.Client(vertexai=True)
        manager = client.aio.live.connect(model=model, config=types.LiveConnectConfig.model_validate(config))
        try:
            session = await manager.__aenter__()
        except OSError:
            raise  # the network, not the provider (timeouts included): retried with the same handle
        except Exception as exc:
            # google-genai 3.9.0 turns a close during setup into errors.APIError whose code is the
            # close code (1006 when no close frame came); a refused WebSocket upgrade raises the
            # websockets library's InvalidStatus, whose response carries the HTTP status.
            code = _failure_code(exc)
            refused = codec.setup_refused(code)
            raise ProviderConnectError(
                f"session setup {'refused' if refused else 'failed'} (code {code}): {type(exc).__name__}: {codec.redact(str(exc))}",
                refused=refused,
                code=code,
            ) from exc
        return cls(manager, session)

    async def send(self, message: dict[str, Any]) -> None:
        method, kwargs = codec.sdk_call(message)
        try:
            await getattr(self._session, method)(**kwargs)
        except Exception as exc:
            raise TransportClosed(f"send failed: {type(exc).__name__}: {codec.redact(str(exc))}") from exc

    async def recv(self) -> dict[str, Any]:
        if self._pending:
            return self._pending.popleft()
        while True:
            if self._iterator is None:
                self._iterator = aiter(self._session.receive())
                self._fresh = True
            try:
                message = await anext(self._iterator)
            except StopAsyncIteration:
                self._iterator = None
                if self._fresh:
                    raise TransportClosed("the provider ended the stream") from None
                continue  # receive() ends after each turnComplete
            except Exception as exc:
                raise TransportClosed(f"{type(exc).__name__}: {codec.redact(str(exc))}") from exc
            self._fresh = False
            dumped = message.model_dump(mode="json", by_alias=True, exclude_none=True)
            if not isinstance(dumped, dict):
                raise TransportClosed(f"SDK message dumped to {type(dumped).__name__}, not an object")
            return dumped

    async def close(self) -> None:
        await self._manager.__aexit__(None, None, None)


def _failure_code(exc: BaseException) -> int | None:
    """The close code of an SDK APIError, or the HTTP status of a refused WebSocket upgrade."""
    code = getattr(exc, "code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        return code
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int) and not isinstance(status, bool):
        return status
    return None


class GeminiLiveBackend:
    """LiveBackend over the Gemini Live API. One instance serves one live session.

    Behaviour the session relies on, and where it differs from the OpenAI adapter:

    - ``model`` is fixed at construction, because the caps (connection lifetime) depend on it;
      ``connect`` refuses a SessionConfig naming another model.
    - Audio is 16 kHz in, 24 kHz out. Images go in as ``realtimeInput.video`` frames, at most 1 per
      second. ``clear_images`` cannot remove them: Gemini has no history edit. It sends nothing and
      logs; the session's screen-off context line is the only correction.
    - Gemini keeps every word it generated before an interruption. ``interrupt(played_ms, response=n)``
      therefore estimates the heard words, emits ``Transcript(cut=True)`` with them, and adds a
      "[brain note]" correction for the model (user-role client content, which also cancels the
      generation if response n is still running; held while a newer turn generates). The model
      still remembers the unheard words. ``ToolResultRemoved`` is never emitted: function calls and
      results cannot be deleted; a note tells the model that results nobody heard may be stale.
    - ``interrupt(0, response=None)`` cancels the running generation with a note, discards one that
      has no audio yet (its later events and any calls it makes are dropped, calls closed with a
      silent result), marks the next turn for discarding when a reply is expected, ends a user
      utterance in progress with ``audioStreamEnd`` and mutes its transcripts. Held notify texts are
      dropped and held when_idle results are recorded with SILENT scheduling.
    - Tool results use the provider's own scheduling: "silent" goes out at once as SILENT,
      "interrupt" at once as INTERRUPT (after a discard note if the running turn had no audio).
      "when_idle" results are held until the model is idle and no other call is open, then sent
      together as WHEN_IDLE, so ``withdraw_tool_results`` can still take them back.
    - ``send_text``: "user" is client content with turnComplete (it interrupts the running
      generation itself); "notify" waits for idle and 700 ms of user silence, then the same;
      "context" is client content without turnComplete, held while the model generates, because
      client content cancels a running generation.
    - Resumption: every resumable ``newHandle`` is emitted as ``ResumeToken``. A drop or ``goAway``
      reconnects with the newest handle; the provider conversation then continues (images included),
      although the session sees ``Ready`` again. Without a usable handle the new connection is a new
      conversation and a non-fatal ``context_lost`` Error follows its Ready. A handle is dropped only
      when the provider refuses the setup (close 1007, or 1008 twice; see ``gemini_codec.setup_refused``);
      a transient failure is retried with it. If the conversation had moved past the handle (a turn
      or a call after it; ``Decoder.handle_stale``), the resumed session has lost that part and a
      non-fatal ``context_rewound`` Error follows Ready. A ``goAway`` is acted on when the model is
      idle, the user silent, no call open and the handle current, at the latest GO_AWAY_MARGIN_S
      before the deadline. Open calls and held results are cancelled with ``ToolCancel`` at every
      reconnect. Audio responses the handle holds can still be cut after a resumed reconnect.
    - While reconnecting: mic audio is buffered (newest 5 s), images are dropped, typed text and
      interrupt results raise BackendClosedError, held notify and context texts and when_idle
      results are discarded. Typed text whose send fails because the connection dropped raises
      BackendClosedError too: it was not delivered.
    """

    def __init__(
        self,
        transport_factory: TransportFactory | None = None,
        *,
        model: str = codec.DEFAULT_MODEL,
        platform: codec.Platform = "developer",
        vad: codec.Vad = codec.Vad(),
        compression: codec.Compression = codec.Compression(),
        media_resolution: str | None = None,
        retry_delays_s: Sequence[float] = RETRY_DELAYS_S,
        notify_silence_s: float = NOTIFY_SILENCE_S,
        reply_wait_s: float = REPLY_WAIT_S,
        go_away_margin_s: float = GO_AWAY_MARGIN_S,
    ) -> None:
        self._profile = codec.profile(model, platform)
        if media_resolution is not None and media_resolution not in codec.MEDIA_RESOLUTIONS:
            raise ValueError(f"media_resolution must be one of {codec.MEDIA_RESOLUTIONS}, got {media_resolution!r}")
        self.caps = Capabilities(
            audio_in_rate=codec.IN_RATE,
            audio_out_rate=codec.OUT_RATE,
            video="frames",
            max_fps=MAX_FPS,
            async_tools=True,
            resumption=True,
            max_connection_s=self._profile.max_connection_s,
            tested=False,
        )
        self._factory: TransportFactory = transport_factory or functools.partial(GenaiLiveTransport.connect, platform=platform)
        self._vad = vad
        self._compression = compression
        self._media_resolution = media_resolution
        self._retry_delays = tuple(retry_delays_s)
        self._notify_silence_us = int(notify_silence_s * 1_000_000)
        self._go_away_margin_s = go_away_margin_s
        self.decoder = codec.Decoder(reply_wait_us=int(reply_wait_s * 1_000_000))  # public for the smoke test
        self.images_dropped = 0
        self.images_kept_after_clear = 0  # clear_images calls that could not remove anything
        self._cfg: SessionConfig | None = None
        self._transport: Transport | None = None
        self._state = "new"  # new | connected | reconnecting | closed
        self._connections = 0
        self._events: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self._reader: asyncio.Task[None] | None = None
        self._mic: deque[bytes] = deque()
        self._mic_bytes = 0
        self._mic_flushing = False
        self._mic_cap = int(MIC_BUFFER_S * codec.IN_RATE) * 2
        self._last_image_us: int | None = None
        self._notices: list[str] = []
        self._context: list[str] = []
        self._held_results: list[tuple[str, str, dict[str, Any]]] = []  # when_idle (call_id, name, result)
        self._control_lock = asyncio.Lock()  # keeps control messages in order on the socket
        self._drain_lock = asyncio.Lock()
        self._drain_timer: asyncio.TimerHandle | None = None
        self._wait_timer: asyncio.TimerHandle | None = None
        self._wait_timer_due: int | None = None
        self._go_away_timer: asyncio.TimerHandle | None = None
        self._go_away_due = False
        self._tasks: set[asyncio.Task[Any]] = set()

    # ---- LiveBackend ----

    async def connect(self, cfg: SessionConfig) -> None:
        if self._state != "new":
            raise RuntimeError(f"connect() called in state {self._state}")
        self._config(cfg, cfg.resume_token)  # validates before anything is opened
        self._cfg = cfg
        handle = cfg.resume_token
        try:
            await self._open(handle)
            if handle is not None and self.decoder.resume_handle is None:
                self.decoder.resume_handle = handle  # a drop before the first new handle resumes with this one
        except ProviderConnectError as exc:
            if handle is None or not exc.refused:
                raise  # a transient failure says nothing about the handle: the session may try again
            # An expired or unknown handle must not keep the user from starting a new session.
            log.warning("resuming the Gemini session was refused (%s); starting a new one", exc)
            await self._open(None)
            self._events.put_nowait(
                Error("resume_failed", False, "the stored session could not be resumed; this is a new conversation", recv_t_us=_now_us())
            )
        self._state = "connected"
        self._reader = asyncio.create_task(self._read_loop(), name="gemini-live-reader")

    async def send_audio(self, pcm: bytes) -> None:
        self._require_open()
        message = codec.audio_input(pcm)
        if self._state == "reconnecting" or self._mic_flushing:
            self._buffer_mic(pcm)
            return
        try:
            await self._send(message)
        except TransportClosed:
            self._buffer_mic(pcm)  # the reader sees the drop and reconnects

    async def send_image(self, jpeg: bytes) -> bool:
        self._require_open()
        now = _now_us()
        message = codec.video_frame(jpeg)
        min_gap_us = int(1_000_000 / self.caps.max_fps)
        if self._state != "connected" or (self._last_image_us is not None and now - self._last_image_us < min_gap_us):
            self.images_dropped += 1
            return False
        self._last_image_us = now
        try:
            await self._send(message)
        except TransportClosed:
            self.images_dropped += 1
            return False
        return True

    async def clear_images(self) -> None:
        self._require_open()
        # The Live API has no message that removes content from the conversation; frames leave it only
        # through context window compression. The session's screen-off line tells the model instead.
        self.images_kept_after_clear += 1
        log.warning("Gemini Live cannot remove the frames it holds; only the screen-off context line corrects the model")

    async def send_text(self, text: str, kind: TextKind) -> None:
        self._require_open()
        if kind == "notify":
            self._notices.append(text)
            await self._drain()
        elif kind == "context":
            if self._state != "connected":
                log.info("context text dropped: the provider connection is being re-established")
                return
            self._context.append(text)
            await self._drain()
        elif kind == "user":
            if self._state != "connected":
                raise BackendClosedError("Gemini Live backend is reconnecting")
            notes = self.decoder.replace_running()
            self.decoder.reply_requested(_now_us(), results=False)
            try:
                await self._send_control([codec.client_turns([*notes, text], turn_complete=True)], raise_closed=True)
            except TransportClosed as exc:
                # The reader sees the drop and reconnects; its connection_lost clears the request.
                raise BackendClosedError(f"typed text not delivered, the provider connection dropped: {exc}") from exc
            self._schedule_wait_timer()
        else:
            raise ValueError(f"unknown text kind {kind!r}")

    async def send_tool_result(
        self, call_id: str, name: str, result: dict[str, Any], scheduling: ToolScheduling
    ) -> bool:
        self._require_open()
        if scheduling not in codec.SCHEDULING:
            raise ValueError(f"unknown tool scheduling {scheduling!r}")
        if scheduling == "interrupt" and self._state != "connected":
            raise BackendClosedError("Gemini Live backend is reconnecting")
        if not self.decoder.take_call(call_id):
            log.warning("tool result for %s call %s dropped: the call is not open", name, call_id)
            return False
        entry = (call_id, name, result)
        if scheduling == "when_idle":
            self._held_results.append(entry)
            await self._drain()
            return True
        messages: list[dict[str, Any]] = []
        if scheduling == "interrupt":
            notes = self.decoder.replace_running()
            if notes:
                messages.append(codec.client_turns(notes, turn_complete=False))
            self.decoder.reply_requested(_now_us(), results=True)
        messages.append(codec.tool_responses([entry], scheduling))
        try:
            await self._send_control(messages, raise_closed=True)
        except TransportClosed as exc:
            # The connection is gone, and with it the call: a resumed session predates open calls.
            log.warning("tool result for %s call %s not delivered: %s", name, call_id, exc)
            return False
        if scheduling == "interrupt":
            self._schedule_wait_timer()
        else:
            await self._drain()  # this call may have been the last open one that held results wait for
        return True

    def withdraw_tool_results(self) -> tuple[str, ...]:
        held, self._held_results = self._held_results, []
        for call_id, name, _ in held:
            self.decoder.reopen_call(call_id, name)
        if held:
            log.info("took back %d held tool results; their calls are open again", len(held))
        return tuple(call_id for call_id, _, _ in held)

    async def interrupt(self, played_ms: int, *, response: int | None) -> None:
        self._require_open()
        if played_ms < 0:
            raise ValueError(f"played_ms must be >= 0, got {played_ms}")
        if response is None:
            if self._mic:
                log.info("dropped %d bytes of buffered mic audio: the session discarded the user's turn", self._mic_bytes)
                self._mic.clear()
                self._mic_bytes = 0
            if self._notices:
                log.info("dropped %d held notify texts: the session discarded the model's output", len(self._notices))
                self._notices.clear()
        if self._state != "connected":
            return  # the connection is being re-established; nothing on it is left to cut
        messages: list[dict[str, Any]] = []
        recorded = response is None and bool(self._held_results)
        if recorded:
            # Each closes a call the model made; recorded without a reply, so nothing starts.
            held, self._held_results = self._held_results, []
            log.info("recording %d held tool results without a reply: the session discarded the model's output", len(held))
            messages.append(codec.tool_responses(held, "silent"))
        now = _now_us()
        messages.extend(self.decoder.interrupt_events(played_ms, response, now, recorded=recorded))
        for event in self.decoder.take_cut_transcripts(now):
            self._events.put_nowait(event)
        await self._send_control(messages)

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            event = await self._events.get()
            yield event
            if isinstance(event, Closed):
                return

    async def close(self) -> None:
        if self._state == "closed":
            return
        reader = self._reader
        if reader is not None and reader is not asyncio.current_task():
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
        await self._shutdown("closed by the brain")

    # ---- connection ----

    def _config(self, cfg: SessionConfig, handle: str | None) -> dict[str, Any]:
        return codec.connect_config(
            cfg,
            self._profile,
            vad=self._vad,
            compression=self._compression,
            media_resolution=self._media_resolution,
            resume_handle=handle,
        )

    async def _open(self, handle: str | None) -> None:
        """Open a transport with ``handle`` (None: a new conversation) and queue Ready once setup completes."""
        assert self._cfg is not None
        config = self._config(self._cfg, handle)
        async with asyncio.timeout(CONNECT_TIMEOUT_S):
            transport = await self._factory(self._cfg.model, config)
            try:
                await self._handshake(transport, resumed=handle is not None)
            except BaseException:
                with contextlib.suppress(Exception):
                    await transport.close()
                raise
        self._transport = transport
        self._last_image_us = None

    async def _handshake(self, transport: Transport, *, resumed: bool) -> None:
        assert self._cfg is not None
        self._connections += 1
        self.decoder.open_connection(f"{self._cfg.model}#{self._connections}", resumed=resumed)
        while True:
            try:
                raw = await transport.recv()
            except TransportClosed as exc:
                # GenaiLiveTransport reports setupComplete itself (A11), so only another transport
                # gets here: a connection that ends before setup completes is taken as a refusal.
                raise ProviderConnectError(f"connection ended before setup completed: {exc}", refused=True) from exc
            events = self.decoder.decode(raw, _now_us())
            for event in events:
                self._events.put_nowait(event)
            if any(isinstance(e, Ready) for e in events):
                return

    async def _read_loop(self) -> None:
        try:
            while True:
                assert self._transport is not None
                try:
                    raw = await self._transport.recv()
                except TransportClosed as exc:
                    reason = "goAway deadline" if self._go_away_due else str(exc)
                    if not await self._reconnect(reason):
                        return
                    continue
                now = _now_us()
                for event in self.decoder.decode(raw, now):
                    self._events.put_nowait(event)
                await self._send_control(self.decoder.take_outgoing())
                if self.decoder.go_away_s is not None and self._go_away_timer is None and not self._go_away_due:
                    self._arm_go_away(self.decoder.go_away_s)
                if self._go_away_timer is not None and self._quiet(now):
                    if not await self._reconnect("goAway: switching while the conversation is quiet"):
                        return
                    continue
                self._schedule_wait_timer()
                await self._drain()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # A bug in the adapter must not leave events() waiting forever.
            log.exception("Gemini Live reader failed")
            message = f"{type(exc).__name__}: {codec.redact(str(exc))}"
            self._events.put_nowait(Error("adapter_failure", True, message, recv_t_us=_now_us()))
            await self._shutdown(f"adapter failure: {type(exc).__name__}")

    def _quiet(self, now: int) -> bool:
        """Nothing would be lost by switching connections now: the stored handle holds the whole conversation."""
        decoder = self.decoder
        if decoder.resume_handle is not None and decoder.handle_stale:
            return False  # the handle predates the last turn or call; wait for a newer one, or the deadline
        return decoder.idle(now) and not decoder.speaking and not decoder.has_open_calls and not self._held_results

    def _arm_go_away(self, time_left_s: float) -> None:
        delay = max(0.0, time_left_s - self._go_away_margin_s)
        log.info("provider goAway: %.1f s left; switching connections when quiet, at the latest in %.1f s", time_left_s, delay)
        self._go_away_timer = asyncio.get_running_loop().call_later(delay, self._go_away_deadline)

    def _go_away_deadline(self) -> None:
        self._go_away_timer = None
        self._go_away_due = True
        transport = self._transport
        if transport is not None:
            # Closing makes the reader's recv fail, and the reader reconnects.
            self._spawn(transport.close())

    async def _reconnect(self, reason: str) -> bool:
        """Reconnect at RETRY_DELAYS_S, resuming with the newest handle. False (after Closed) if every try failed."""
        log.warning("Gemini Live connection ends: %s", reason)
        self._state = "reconnecting"
        self._cancel_timers()
        self._go_away_due = False
        old, self._transport = self._transport, None
        if old is not None:
            with contextlib.suppress(Exception):
                await old.close()
        undelivered = tuple(call_id for call_id, _, _ in self._held_results)
        self._held_results.clear()
        self._notices.clear()
        self._context.clear()
        rewound = self.decoder.handle_stale  # read before a new connection resets it
        for event in self.decoder.connection_lost(_now_us(), undelivered):
            self._events.put_nowait(event)
        last_error = reason
        duplicate_retried = False
        for attempt, delay in enumerate(self._retry_delays, start=1):
            await asyncio.sleep(delay)
            handle = self.decoder.resume_handle
            try:
                await self._open(handle)
            except asyncio.CancelledError:
                raise
            except ProviderConnectError as exc:
                last_error = str(exc)
                if handle is None or not exc.refused:
                    log.warning("Gemini Live reconnect %d/%d failed: %s", attempt, len(self._retry_delays), last_error)
                elif exc.code == codec.DUPLICATE_SESSION_CLOSE_CODE and not duplicate_retried:
                    # Also the code of a duplicate session on the handle while the old one closes.
                    duplicate_retried = True
                    log.warning("resuming was refused with %s (%s); trying the same handle once more", exc.code, exc)
                else:
                    log.warning("resuming with the stored handle was refused (%s); the next try starts a new conversation", exc)
                    self.decoder.resume_handle = None
                continue
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {codec.redact(str(exc))}"
                log.warning("Gemini Live reconnect %d/%d failed: %s", attempt, len(self._retry_delays), last_error)
                continue
            self._state = "connected"
            if handle is None:
                self._events.put_nowait(
                    Error(
                        "context_lost",
                        False,
                        "the live provider connection was reopened without a resumable session; "
                        "the model does not remember the conversation before it",
                        recv_t_us=_now_us(),
                    )
                )
            elif rewound:
                self._events.put_nowait(
                    Error(
                        "context_rewound",
                        False,
                        "the live provider connection was resumed from an earlier saved point; "
                        "the model does not remember the latest turns or tool calls",
                        recv_t_us=_now_us(),
                    )
                )
            await self._flush_mic()
            await self._drain()
            return True
        await self._shutdown(f"reconnect failed after {len(self._retry_delays)} attempts: {last_error}")
        return False

    async def _shutdown(self, reason: str) -> None:
        if self._state == "closed":
            return
        self._state = "closed"
        self._cancel_timers()
        transport, self._transport = self._transport, None
        if transport is not None:
            with contextlib.suppress(Exception):
                await transport.close()
        self._events.put_nowait(Closed(reason, recv_t_us=_now_us()))

    def _cancel_timers(self) -> None:
        for timer in (self._drain_timer, self._wait_timer, self._go_away_timer):
            if timer is not None:
                timer.cancel()
        self._drain_timer = self._wait_timer = self._go_away_timer = None

    # ---- sending ----

    def _require_open(self) -> None:
        if self._state in ("new", "closed"):
            raise BackendClosedError(f"Gemini Live backend is {self._state}")

    async def _send(self, message: dict[str, Any]) -> None:
        if self._transport is None:
            raise TransportClosed("not connected")
        await self._transport.send(message)

    async def _send_control(self, messages: list[dict[str, Any]], *, raise_closed: bool = False) -> None:
        """Send control messages in order. A drop is left to the reader, which reconnects."""
        if not messages:
            return
        async with self._control_lock:
            try:
                for message in messages:
                    await self._send(message)
            except TransportClosed as exc:
                if raise_closed:
                    raise
                log.warning("control messages not delivered, the connection dropped: %s", exc)

    def _buffer_mic(self, pcm: bytes) -> None:
        self._mic.append(pcm)
        self._mic_bytes += len(pcm)
        dropped = 0
        while self._mic_bytes > self._mic_cap:
            dropped += len(old := self._mic.popleft())
            self._mic_bytes -= len(old)
        if dropped:
            log.warning("mic buffer full while reconnecting: dropped %d bytes of the oldest audio", dropped)

    async def _flush_mic(self) -> None:
        """Send the buffered mic audio in order. Audio arriving meanwhile is buffered behind it."""
        self._mic_flushing = True
        try:
            while self._mic:
                pcm = self._mic.popleft()  # taken off first: interrupt() may clear the buffer meanwhile
                self._mic_bytes -= len(pcm)
                try:
                    await self._send(codec.audio_input(pcm))
                except TransportClosed:
                    self._mic.appendleft(pcm)
                    self._mic_bytes += len(pcm)
                    return
        finally:
            self._mic_flushing = False

    async def _drain(self) -> None:
        """Send held context lines once nothing generates, then held results or notices once the model is idle.

        A when_idle batch waits while another call of the model is open, so the results of several
        calls go out together and start one reply. Results and notices never go out in one drain:
        a notice is client content, which would cancel the reply the results just started.
        """
        async with self._drain_lock:
            decoder = self.decoder
            if self._state != "connected":
                return
            if self._context and not decoder.generating():
                lines, self._context = self._context, []
                await self._send_control([codec.client_turns(lines, turn_complete=False)])
            if not (self._notices or self._held_results):
                return
            now = _now_us()
            if not decoder.idle(now) or decoder.speaking:
                return  # the turn's end, the end of the wait or the user's next turn drains again
            if self._held_results:
                if decoder.has_open_calls:
                    return  # the last result sent through send_tool_result drains again
                batch, self._held_results = self._held_results, []
                decoder.reply_requested(now, results=True)
                if not await self._deliver(codec.tool_responses(batch, "when_idle")):
                    self._undelivered(batch)
                self._schedule_wait_timer()
                return
            stopped = decoder.last_speech_stopped_us
            wait_us = 0 if stopped is None else stopped + self._notify_silence_us - now
            if wait_us > 0:
                self._schedule_drain(wait_us / 1_000_000)
                return
            notices, self._notices = self._notices, []
            decoder.reply_requested(now, results=False)
            if not await self._deliver(codec.client_turns(notices, turn_complete=True)):
                log.warning("dropped %d notify texts: the connection dropped while sending them", len(notices))
            self._schedule_wait_timer()

    async def _deliver(self, message: dict[str, Any]) -> bool:
        try:
            await self._send_control([message], raise_closed=True)
        except TransportClosed as exc:
            log.warning("held items not delivered, the connection dropped: %s", exc)
            return False
        return True

    def _undelivered(self, batch: list[tuple[str, str, dict[str, Any]]]) -> None:
        """when_idle results lost with the connection: back in the hold if the reconnect has not begun, else cancelled."""
        if self._state == "connected":
            self._held_results[:0] = batch  # the reader's reconnect cancels them with the rest
            return
        self._events.put_nowait(ToolCancel(tuple(call_id for call_id, _, _ in batch), recv_t_us=_now_us()))

    def _schedule_drain(self, delay_s: float) -> None:
        if self._drain_timer is not None:
            self._drain_timer.cancel()
        self._drain_timer = asyncio.get_running_loop().call_later(delay_s, self._timer_drain)

    def _timer_drain(self) -> None:
        self._drain_timer = None
        self._spawn(self._drain())

    def _schedule_wait_timer(self) -> None:
        """Wake when the wait for an expected reply runs out, so Idle is reported and held items drain."""
        ends = self.decoder.wait_ends_us()
        if self._wait_timer is not None and ends == self._wait_timer_due:
            return  # already set for this wait
        if self._wait_timer is not None:
            self._wait_timer.cancel()
            self._wait_timer = None
        if ends is None or self._state != "connected":
            return
        self._wait_timer_due = ends
        self._wait_timer = asyncio.get_running_loop().call_later(max(0.0, (ends - _now_us()) / 1_000_000), self._wait_over)

    def _wait_over(self) -> None:
        self._wait_timer = None
        for event in self.decoder.expire_wait(_now_us()):
            self._events.put_nowait(event)
        self._spawn(self._drain())

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)  # kept so the task is not garbage-collected while it runs
        task.add_done_callback(self._tasks.discard)
