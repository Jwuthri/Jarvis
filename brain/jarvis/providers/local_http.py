"""A small async HTTP/1.1 client for the model servers on this Mac, over the standard library only.

``http.client`` never reads proxy variables and never follows redirects, so the environment cannot
send loopback traffic elsewhere, and no package is needed. Every call first checks that the URL is
on this Mac (``net_guard.check_local_url``, in a thread when ``localhost`` must be looked up) and
connects to the literal loopback addresses it resolved, each in turn, as ``socket.create_connection`` does.
No Authorization header is ever sent. Each request runs in a thread; cancelling the awaiting
coroutine shuts the socket down at once, so the thread ends and the server sees the client go away.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import secrets
import socket
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from jarvis.net_guard import LocalUrl, check_local_url, is_loopback_ip

MAX_BYTES = 32 * 1024 * 1024
ErrorKind = Literal["refused", "timeout", "redirect", "too_large", "failed"]


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    headers: dict[str, str]  # lower-case names
    body: bytes


class LocalHttpError(Exception):
    """A request to a server on this Mac failed. ``str(exc)`` is one plain sentence, safe to show."""

    def __init__(self, kind: ErrorKind, where: str, message: str) -> None:
        super().__init__(message)
        self.kind: ErrorKind = kind
        self.where = where


def _no_answer(target: LocalUrl) -> LocalHttpError:
    return LocalHttpError("refused", target.where, f"no local server answers at {target.where}")


def _timed_out(target: LocalUrl, seconds: float) -> LocalHttpError:
    return LocalHttpError("timeout", target.where, f"the local server at {target.where} did not answer within {seconds:g} s")


class _Exchange:
    """One request in its thread. ``abort`` (from the event loop) shuts its socket down; the lock orders
    it against the connect, so a request aborted while it connects never sends."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._aborted = False

    def attach(self, sock: socket.socket) -> None:
        with self._lock:
            self._sock = sock
            aborted = self._aborted
        if aborted:
            raise ConnectionAbortedError("the request was cancelled")

    def abort(self) -> None:
        with self._lock:
            self._aborted = True
            sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # already closed or never connected: nothing left to wake
            sock.close()


async def _checked(url: str) -> LocalUrl:
    """``check_local_url``; the lookup of ``localhost`` runs in a thread, so it never blocks the event loop."""
    target = check_local_url(url, resolve=False)
    if is_loopback_ip(target.host):
        return target
    return await asyncio.to_thread(check_local_url, url)


def _connected(target: LocalUrl, connect_timeout_s: float) -> http.client.HTTPConnection:
    """A connection to the first of the target's addresses that takes it."""
    for host in target.connect_hosts:
        connection = http.client.HTTPConnection(host, target.port, timeout=connect_timeout_s)
        try:
            connection.connect()
        except TimeoutError:
            connection.close()
            raise _timed_out(target, connect_timeout_s) from None
        except ConnectionRefusedError:
            connection.close()
            continue
        except OSError:
            connection.close()
            raise
        return connection
    raise _no_answer(target)


def _run(
    exchange: _Exchange,
    target: LocalUrl,
    method: str,
    body: bytes | None,
    headers: Mapping[str, str],
    connect_timeout_s: float,
    read_timeout_s: float,
    max_bytes: int,
    on_line: Callable[[bytes], None] | None = None,
) -> HttpResponse:
    connection: http.client.HTTPConnection | None = None
    try:
        connection = _connected(target, connect_timeout_s)
        assert connection.sock is not None
        exchange.attach(connection.sock)
        connection.sock.settimeout(read_timeout_s)
        connection.putrequest(method, target.path or "/", skip_host=True, skip_accept_encoding=True)
        connection.putheader("Host", target.where)
        for name, value in headers.items():
            connection.putheader(name, value)
        if body is not None:
            connection.putheader("Content-Length", str(len(body)))
        connection.endheaders(body)
        try:
            response = connection.getresponse()
            if on_line is not None and response.status == 200:
                data = b""
                while len(data) <= max_bytes and (line := response.readline(max_bytes + 1)):
                    data += line
                    on_line(line)
            else:
                data = response.read(max_bytes + 1)
        except TimeoutError:
            raise _timed_out(target, read_timeout_s) from None
        if len(data) > max_bytes:
            raise LocalHttpError(
                "too_large", target.where, f"the local server at {target.where} sent more than {max_bytes} bytes"
            )
        if 300 <= response.status < 400:
            raise LocalHttpError(
                "redirect", target.where,
                f"the local server at {target.where} answered with a redirect, which Jarvis does not follow",
            )
        names: dict[str, str] = {}
        for name, value in response.getheaders():
            key = name.lower()
            names[key] = f"{names[key]}, {value}" if key in names else value
        return HttpResponse(response.status, names, data)
    except (http.client.HTTPException, OSError) as exc:
        raise LocalHttpError(
            "failed", target.where, f"the local server at {target.where} broke off the exchange ({type(exc).__name__})"
        ) from None
    finally:
        if connection is not None:
            connection.close()


async def request(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    connect_timeout_s: float,
    read_timeout_s: float,
    max_bytes: int = MAX_BYTES,
    on_line: Callable[[bytes], None] | None = None,
) -> HttpResponse:
    """One HTTP request to a server on this Mac. A status of 400 or more is returned, not raised. ``on_line``
    gets each line of a 200 answer as it comes, in this event loop; the whole answer is returned as always.

    Raises ValueError for a URL that is not on this Mac, and LocalHttpError when there is no usable answer.
    """
    target = await _checked(url)
    given = dict(headers or {})
    if any(name.lower() in ("authorization", "host") for name in given):
        raise ValueError("a request to this Mac may not set its own Authorization or Host header")
    exchange = _Exchange()
    loop = asyncio.get_running_loop()
    each = None if on_line is None else lambda line: loop.call_soon_threadsafe(on_line, line)
    try:
        async with asyncio.timeout(connect_timeout_s + read_timeout_s):
            return await asyncio.to_thread(
                _run, exchange, target, method, body, given, connect_timeout_s, read_timeout_s, max_bytes, each
            )
    except TimeoutError:
        exchange.abort()
        raise _timed_out(target, read_timeout_s) from None
    except asyncio.CancelledError:
        exchange.abort()
        raise


def _parsed(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError:
        return None


async def get_json(url: str, *, timeout_s: float) -> tuple[int, Any]:
    """GET ``url``: the status and the parsed JSON body, or None when the body is not JSON."""
    response = await request(
        "GET", url, headers={"Accept": "application/json"}, connect_timeout_s=timeout_s, read_timeout_s=timeout_s
    )
    return response.status, _parsed(response.body)


async def post_json(
    url: str, payload: Mapping[str, Any], *, connect_timeout_s: float, read_timeout_s: float,
    on_event: Callable[[Any], None] | None = None,
) -> tuple[int, Any]:
    """POST ``payload`` as JSON: the status and the parsed JSON body, or None when the body is not JSON.
    With ``on_event`` an answer may be server-sent events: it gets each one's JSON as it comes, and the body
    is None for such an answer."""

    def line(data: bytes) -> None:
        assert on_event is not None
        if data.startswith(b"data:") and (event := _parsed(data[5:])) is not None:
            on_event(event)

    response = await request(
        "POST",
        url,
        body=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        connect_timeout_s=connect_timeout_s,
        read_timeout_s=read_timeout_s,
        on_line=None if on_event is None else line,
    )
    return response.status, _parsed(response.body)


async def tcp_check(url: str, *, timeout_s: float = 1.0) -> None:
    """Check that a program listens at the URL's host and port. Raises LocalHttpError("refused")."""
    target = await _checked(url)
    try:
        async with asyncio.timeout(timeout_s):
            writer = await _open(target)
    except TimeoutError:
        raise _no_answer(target) from None
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass  # the listener closed first: it was there, which is all this checks


async def _open(target: LocalUrl) -> asyncio.StreamWriter:
    """A stream to the first of the target's addresses that takes it."""
    for host in target.connect_hosts:
        try:
            _, writer = await asyncio.open_connection(host, target.port)
        except OSError:
            continue
        return writer
    raise _no_answer(target)


def _header_value(text: str) -> str:
    if any(char in text for char in '"\r\n'):
        raise ValueError("a multipart name may not hold quotes or line breaks")
    return text


def multipart(fields: Mapping[str, str], files: Mapping[str, tuple[str, str, bytes]]) -> tuple[bytes, str]:
    """A multipart/form-data body: (body, content type with its boundary). ``files`` maps a field name to
    (file name, content type, data)."""
    parts: list[tuple[bytes, bytes]] = []
    for name, value in fields.items():
        head = f'Content-Disposition: form-data; name="{_header_value(name)}"\r\n\r\n'
        parts.append((head.encode("utf-8"), value.encode("utf-8")))
    for name, (filename, content_type, data) in files.items():
        head = (
            f'Content-Disposition: form-data; name="{_header_value(name)}"; filename="{_header_value(filename)}"\r\n'
            f"Content-Type: {_header_value(content_type)}\r\n\r\n"
        )
        parts.append((head.encode("utf-8"), data))
    while True:
        boundary = "jarvis-" + secrets.token_hex(16)
        marker = boundary.encode("ascii")
        if not any(marker in head or marker in data for head, data in parts):
            break
    body = b"".join(b"--" + marker + b"\r\n" + head + data + b"\r\n" for head, data in parts) + b"--" + marker + b"--\r\n"
    return body, f"multipart/form-data; boundary={boundary}"
