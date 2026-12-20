"""HTTP and WebSocket front of the brain: static web client files and the /v1/session socket.

The server binds 127.0.0.1 only. Every request must carry a loopback Host header, and the session
socket also needs Origin equal to "http://" + Host, so a page from any other origin cannot drive the
brain through the user's browser. The client proves it holds the printed token in its first message.

When settings are applied the server keeps its socket, port and token: ``hold`` makes new clients wait
after their hello (token and version checked) until ``swap_session`` hands over the next session.
"""

from __future__ import annotations

import asyncio
import hmac
import http
import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from jarvis import schema
from jarvis.session import LinkClosed, Session
from jarvis.wire import PROTOCOL_VERSION, CloseCode

log = logging.getLogger(__name__)

SESSION_PATH = "/v1/session"
HELLO_TIMEOUT_S = 2.0
MAX_MESSAGE_BYTES = 2**20
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".onnx": "application/octet-stream",
    ".wasm": "application/wasm",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}
_LOOPBACK_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?", re.IGNORECASE)


def loopback_host(headers: Headers) -> str | None:
    """The request's single Host header if it names a loopback host (any port), else None."""
    values = headers.get_all("Host")
    if len(values) != 1 or not _LOOPBACK_HOST.fullmatch(values[0]):
        return None
    return values[0]


def origin_matches(headers: Headers, host: str) -> bool:
    values = headers.get_all("Origin")
    return len(values) == 1 and values[0] == "http://" + host


def static_file(web_root: Path, request_path: str) -> Path | None:
    """Resolve a request path to a file under ``web_root``, or None if it is missing or escapes the root."""
    path = unquote(urlsplit(request_path).path)
    if path == "/":
        path = "/index.html"
    if not path.startswith("/") or "\\" in path or "\x00" in path:
        return None
    parts = path[1:].split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    root = web_root.resolve()
    candidate = root.joinpath(*parts).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


def close_reason(text: str) -> str:
    """``text`` cut to the 123 UTF-8 bytes a WebSocket close reason may hold."""
    return text.encode()[:123].decode(errors="ignore")


class WebSocketLink:
    """ClientLink over one websockets server connection."""

    def __init__(self, connection: ServerConnection) -> None:
        self._connection = connection

    async def send_json(self, message: dict[str, Any]) -> None:
        await self._send(json.dumps(message, separators=(",", ":")))

    async def send_bytes(self, data: bytes) -> None:
        await self._send(data)

    async def close(self, code: int, reason: str) -> None:
        await self._connection.close(code, reason)

    async def _send(self, data: str | bytes) -> None:
        try:
            await self._connection.send(data)
        except ConnectionClosed as exc:
            raise LinkClosed(str(exc)) from exc


class BrainServer:
    def __init__(self, *, session: Session, token: str, web_root: Path, host: str, port: int) -> None:
        self._session = session
        self._token = token.encode()
        self._web_root = web_root
        self._host = host
        self._port = port
        self._server: Server | None = None
        self._open = asyncio.Event()  # cleared while a restart builds the next session
        self._open.set()
        self._stopping = False

    @property
    def session(self) -> Session:
        return self._session

    def hold(self) -> None:
        """New clients wait after their hello until ``swap_session`` (or ``stop``)."""
        self._open.clear()

    def swap_session(self, session: Session) -> None:
        """Serve ``session`` from now on, and let the waiting clients attach to it."""
        self._session = session
        self._open.set()

    @property
    def port(self) -> int:
        """The bound port (useful when the configured port was 0)."""
        if self._server is None:
            raise RuntimeError("the server is not started")
        return self._server.sockets[0].getsockname()[1]

    async def start(self) -> None:
        self._server = await serve(
            self._handle,
            self._host,
            self._port,
            process_request=self._process_request,
            compression=None,  # PCM and JPEG gain little from deflate, and it costs latency
            max_size=MAX_MESSAGE_BYTES,
        )
        log.info("listening on %s:%d", self._host, self.port)

    async def stop(self) -> None:
        """Close the listening socket and every connection, then the session. Clients still held are closed
        with 1001."""
        self._stopping = True
        self._open.set()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        await self._session.close()

    async def _process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        if loopback_host(request.headers) is None:
            return _text_response(http.HTTPStatus.FORBIDDEN, "Host must be localhost, 127.0.0.1 or [::1], with any port.\n")
        if request.method != "GET":
            return _text_response(http.HTTPStatus.METHOD_NOT_ALLOWED, "Only GET is supported.\n")
        if urlsplit(request.path).path == SESSION_PATH:
            return None  # the WebSocket handshake; Origin is checked after it so the client sees close 4403
        path = static_file(self._web_root, request.path)
        content_type = CONTENT_TYPES.get(path.suffix.lower()) if path is not None else None
        if path is None or content_type is None:
            return _text_response(http.HTTPStatus.NOT_FOUND, "Not found.\n")
        body = await asyncio.to_thread(path.read_bytes)
        return Response(
            http.HTTPStatus.OK.value,
            http.HTTPStatus.OK.phrase,
            Headers(
                [
                    ("Content-Type", content_type),
                    ("Content-Length", str(len(body))),
                    ("Cache-Control", "no-store"),
                    ("X-Content-Type-Options", "nosniff"),
                    ("Connection", "close"),
                ]
            ),
            body,
        )

    async def _handle(self, connection: ServerConnection) -> None:
        headers = connection.request.headers
        host = loopback_host(headers)
        if host is None or not origin_matches(headers, host):
            origin = headers.get_all("Origin")
            shown = origin[0] if len(origin) == 1 else "(missing or repeated)"
            await connection.close(CloseCode.BAD_ORIGIN, close_reason(f"Origin {shown} must equal http://{host}"))
            return
        link = WebSocketLink(connection)
        session: Session | None = None
        try:
            # Inside the try, so a client that attach() fails for is detached and its grace period starts.
            accepted = await self._accept_hello(connection, link)
            if accepted is None:
                return
            session, hello = accepted
            await session.attach(link, hello)
            async for message in connection:
                try:
                    if isinstance(message, str):
                        await session.handle_text(link, message)
                    else:
                        await session.handle_binary(link, message)
                except Exception as exc:
                    # A bug in handling one message must not tear down the client's connection.
                    log.exception("handling a client message failed")
                    await _send_error(link, "internal_error", f"the brain failed to handle the message: {type(exc).__name__}", fatal=False)
        except ConnectionClosed:
            pass
        finally:
            if session is not None:
                await session.detach(link)

    async def _accept_hello(self, connection: ServerConnection, link: WebSocketLink) -> tuple[Session, dict[str, Any]] | None:
        """Read and check the hello; on success, the session the client attaches to, and the hello. A hello
        that comes while a restart builds the next session waits for it."""
        try:
            raw = await asyncio.wait_for(connection.recv(), HELLO_TIMEOUT_S)
        except TimeoutError:
            await connection.close(CloseCode.BAD_TOKEN, f"no hello within {HELLO_TIMEOUT_S:g} s")
            return None
        except ConnectionClosed:
            return None
        try:
            hello = json.loads(raw) if isinstance(raw, str) else None
        except json.JSONDecodeError:
            hello = None
        if not isinstance(hello, dict) or hello.get("type") != "hello":
            await connection.close(CloseCode.BAD_TOKEN, "the first message must be a hello with the token")
            return None
        token = hello.get("token")
        if not isinstance(token, str) or not hmac.compare_digest(token.encode(), self._token):
            await connection.close(CloseCode.BAD_TOKEN, "bad or missing token")
            return None
        version = hello.get("v")
        if isinstance(version, int) and not isinstance(version, bool) and version != PROTOCOL_VERSION:
            await _send_error(link, "protocol_version", f"brain speaks protocol v{PROTOCOL_VERSION}, client sent v{version}", fatal=True)
            await connection.close(CloseCode.PROTOCOL_VERSION, f"protocol v{PROTOCOL_VERSION} required")
            return None
        try:
            schema.validate("client", hello)
        except schema.SchemaError as exc:
            await _send_error(link, "bad_message", f"hello: {exc}", fatal=True)
            await connection.close(1008, "invalid hello")
            return None
        await self._open.wait()
        if self._stopping:
            await connection.close(1001, "brain shutting down")
            return None
        return self._session, hello


async def _send_error(link: WebSocketLink, code: str, message: str, *, fatal: bool) -> None:
    try:
        await link.send_json({"type": "error", "code": code, "message": message, "fatal": fatal})
    except LinkClosed:
        pass


def _text_response(status: http.HTTPStatus, text: str) -> Response:
    body = text.encode()
    return Response(
        status.value,
        status.phrase,
        Headers(
            [
                ("Content-Type", "text/plain; charset=utf-8"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("Connection", "close"),
            ]
        ),
        body,
    )
