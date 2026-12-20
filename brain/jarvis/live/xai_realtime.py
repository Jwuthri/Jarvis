"""xAI realtime voice adapter (``grok-voice-3.0``) implementing ``LiveBackend``.

xAI's realtime API follows the OpenAI Realtime protocol (see ``xai_codec`` for the documentation read
on 2026-12-19, the differences and the assumptions), so ``XaiRealtimeBackend`` subclasses
``OpenAIRealtimeBackend`` and keeps its queues, drains, interrupts, unheard-result removal and
reconnects. It changes only:

- the session.update (``xai_codec.session_update``) and the decoder (``xai_codec.XaiDecoder``);
- images: xAI's realtime API has no image input, so ``caps.video`` is "none", ``send_image`` drops
  every image (returns False) and ``clear_images`` has nothing to remove;
- no response.create goes out while a tool call of the model has no result, as xAI's guide
  requires; a response asked for meanwhile is held until the last open call is answered (see
  ``xai_codec.XaiDecoder`` and ``send_tool_result``). Typed text and notify texts sent while a tool
  runs are therefore answered only after its result;
- function_call_output items carry a client-chosen id (``xai_codec.with_output_id``), because xAI
  does not document the conversation.item.added echo the OpenAI decoder uses to learn that id;
- resumption is not offered (``caps.resumption`` False) and a resume token is refused: xAI's
  resumption replays cached turns, and whether that cache reflects the adapter's deletes (cut
  replies, unheard tool results) is not documented, so a resumed conversation could hold words the
  user never heard. A reconnect therefore starts a new conversation and the adapter emits
  ``context_lost``, as the OpenAI adapter does.

Credentials. The documented WebSocket needs ``Authorization: Bearer <key or client secret>``, built
by the client. xAI's Python SDK (``xai-sdk``, newest 1.21.0 of 2026-10-23) has no realtime module and
cannot mint a realtime client secret, so no SDK finds the credential by itself. This module never
reads an API key: ``XaiRealtimeTransport`` takes a ``SecretSource``, an async callable that returns a
short-lived realtime client secret (``POST https://api.grok.com/v1/realtime/client_secrets``); how
that secret is minted is the deployment's decision. The secret lives only in the connect frame and is
never logged (the WebSocket library's handshake logging is kept above DEBUG).

The transport uses ``websockets`` (the brain's pinned dependency), imported only inside ``connect``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from jarvis.live import openai_realtime as ort
from jarvis.live import xai_codec as xc
from jarvis.live.base import Capabilities, Ready, SessionConfig, ToolScheduling

log = logging.getLogger(__name__)

CAPS = Capabilities(
    audio_in_rate=xc.RATE,
    audio_out_rate=xc.RATE,
    video="none",
    max_fps=0.0,
    async_tools=False,
    resumption=False,
    max_connection_s=7200,  # documented maximum session duration: 120 minutes
    tested=False,
)

# An async callable that returns a fresh realtime client secret; called once per connect and reconnect.
SecretSource = Callable[[], Awaitable[str]]

MAX_MESSAGE_BYTES = 16 * 2**20  # one server event; audio deltas are base64 in JSON

# The websockets library logs handshake headers, the Authorization header included, at DEBUG.
_WS_LOG = logging.getLogger(__name__ + ".websocket")
_WS_LOG.setLevel(logging.INFO)


def _now_us() -> int:
    return time.monotonic_ns() // 1000


class XaiRealtimeTransport:
    """The xAI realtime WebSocket, authenticated with a client secret from a ``SecretSource``."""

    def __init__(self, connection: Any, closed_errors: tuple[type[BaseException], ...]) -> None:
        self._connection = connection
        self._closed_errors = closed_errors

    @classmethod
    def factory(cls, secret_source: SecretSource) -> ort.TransportFactory:
        """A transport factory for ``XaiRealtimeBackend`` that opens each connection with a fresh secret."""

        async def open_transport(model: str) -> XaiRealtimeTransport:
            return await cls.connect(model, secret_source)

        return open_transport

    @classmethod
    async def connect(cls, model: str, secret_source: SecretSource) -> XaiRealtimeTransport:
        url = xc.connect_url(model)
        from websockets.asyncio.client import connect  # imported here so the module loads without it
        from websockets.exceptions import ConnectionClosed, InvalidHandshake

        secret = await secret_source()
        if not isinstance(secret, str) or not secret:
            raise ort.ProviderConnectError("the secret source returned no client secret")
        try:
            connection = await connect(
                url,
                additional_headers={"Authorization": f"Bearer {secret}"},
                max_size=MAX_MESSAGE_BYTES,
                logger=_WS_LOG,
            )
        except (InvalidHandshake, OSError, TimeoutError) as exc:  # InvalidHandshake covers an HTTP 401 or 403
            raise ort.ProviderConnectError(f"could not open the xAI realtime socket: {type(exc).__name__}: {xc.redact(str(exc))}") from exc
        return cls(connection, (ConnectionClosed, OSError))

    async def send(self, event: dict[str, Any]) -> None:
        try:
            await self._connection.send(json.dumps(event))
        except self._closed_errors as exc:
            raise ort.TransportClosed(f"send failed: {type(exc).__name__}: {xc.redact(str(exc))}") from exc

    async def recv(self) -> dict[str, Any]:
        try:
            raw = await self._connection.recv()
        except self._closed_errors as exc:
            raise ort.TransportClosed(f"{type(exc).__name__}: {xc.redact(str(exc))}") from exc
        if not isinstance(raw, str):
            # The session asks for JSON audio; a binary frame means the provider ignored that.
            raise ValueError("xAI sent a binary frame, but the session configured JSON audio transport")
        event = json.loads(raw)
        if not isinstance(event, dict):
            raise ValueError(f"xAI sent a non-object JSON message ({type(event).__name__})")
        return event

    async def close(self) -> None:
        await self._connection.close()


class XaiRealtimeBackend(ort.OpenAIRealtimeBackend):
    """LiveBackend over xAI's realtime voice API. One instance serves one live session.

    Behaves as ``OpenAIRealtimeBackend`` (see its docstring), except for the points in the module
    docstring. ``transport_factory`` is required: build it with ``XaiRealtimeTransport.factory``.
    """

    caps = CAPS

    def __init__(
        self,
        transport_factory: ort.TransportFactory,
        *,
        transcription_model: str | None = xc.DEFAULT_TRANSCRIPTION_MODEL,
        reasoning_effort: str = xc.DEFAULT_REASONING_EFFORT,
        retry_delays_s: tuple[float, ...] = ort.RETRY_DELAYS_S,
        notify_silence_s: float = ort.NOTIFY_SILENCE_S,
        vad_response_wait_s: float = ort.VAD_RESPONSE_WAIT_S,
    ) -> None:
        super().__init__(
            transport_factory,
            turn_detection=xc.DISCARD_TURN_DETECTION,
            retry_delays_s=retry_delays_s,
            notify_silence_s=notify_silence_s,
            vad_response_wait_s=vad_response_wait_s,
        )
        self._xai_transcription_model = transcription_model
        self._reasoning_effort = reasoning_effort
        self.decoder = xc.XaiDecoder()

    def _session_update(self, cfg: SessionConfig) -> dict[str, Any]:
        return xc.session_update(
            cfg, transcription_model=self._xai_transcription_model, reasoning_effort=self._reasoning_effort
        )

    # ---- LiveBackend ----

    async def connect(self, cfg: SessionConfig) -> None:
        if self._state != "new":
            raise RuntimeError(f"connect() called in state {self._state}")
        if cfg.resume_token is not None:
            raise ValueError("the xAI adapter does not resume sessions (caps.resumption is False), but a resume token was given")
        self._session_update(cfg)  # validates the config before anything is opened
        self._cfg = cfg
        await self._open()
        self._state = "connected"
        self._reader = asyncio.create_task(self._read_loop(), name="xai-realtime-reader")

    async def send_image(self, jpeg: bytes) -> bool:
        self._require_open()
        self.images_dropped += 1
        log.warning("image dropped: xAI's realtime API takes no images (caps.video is 'none')")
        return False

    async def clear_images(self) -> None:
        self._require_open()  # no image ever reaches the conversation, so nothing is removed

    async def send_tool_result(
        self, call_id: str, name: str, result: dict[str, Any], scheduling: ToolScheduling
    ) -> bool:
        """As ``OpenAIRealtimeBackend.send_tool_result``; the last open call's result also releases a held response.

        While calls are open, every response.create is held (see ``XaiDecoder``). An "interrupt"
        result and a when_idle batch ask for their own response, which serves the held request too;
        a "silent" result asks for none, so the held request is made here once no call is open and
        nothing queued will ask for one.
        """
        taken = await super().send_tool_result(call_id, name, result, scheduling)
        decoder = self.decoder
        if taken and decoder.held_response and not decoder.has_open_calls and not self._queued and self._state == "connected":
            await self._request_response()
        return taken

    # ---- connection and sending ----

    async def _handshake(self, transport: ort.Transport) -> None:
        assert self._cfg is not None
        update_sent = False
        while True:
            raw = await transport.recv()
            if raw.get("type") == "error":
                err = raw.get("error") or {}
                raise ort.ProviderConnectError(
                    f"provider refused the session: {err.get('code') or err.get('type')}: {xc.redact(str(err.get('message', '')))}"
                )
            if raw.get("type") == "session.created" and not update_sent:
                await transport.send(self._session_update(self._cfg))
                update_sent = True
            events = self.decoder.decode(raw, _now_us())
            for event in events:
                self._events.put_nowait(event)
            if any(isinstance(e, Ready) for e in events):
                return

    async def _send(self, event: dict[str, Any]) -> None:
        await super()._send(xc.with_output_id(event))
