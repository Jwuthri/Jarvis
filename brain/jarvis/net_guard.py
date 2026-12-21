"""Loopback checks for the programs on this Mac that Jarvis talks to, and the offline guard.

``check_local_url`` accepts only a plain http URL whose host is this Mac's own loopback address, so
a role set to "On this Mac" never sends its data to another computer through a typo or a hosts entry.
``shown_text`` makes the text such a program sends safe for a log line or an error message.

``set_offline(True)`` replaces the socket functions of the whole brain process with checking
wrappers: a connection, a datagram or a name lookup to anything but the loopback address raises
``OfflineRefusal`` before any byte or DNS query leaves. asyncio connects through ``socket.connect``
and resolves through ``socket.getaddrinfo``, so it is covered too. The guard covers the brain's
Python network calls only: not native code inside optional packages that opens its own sockets, not
child processes, and not the programs on this Mac that Jarvis talks to.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

LOCALHOST = "localhost"


class OfflineRefusal(ConnectionRefusedError):
    """Offline mode refused a connection or a name lookup to another computer."""

    def __init__(self, host: str, port: Any = None) -> None:
        self.host = host
        self.port = port
        super().__init__(f"offline mode: Jarvis does not connect to {_where(host, port)}")


@dataclass(frozen=True, slots=True)
class LocalUrl:
    """A checked loopback URL."""

    url: str  # as given
    host: str  # as written, without [ ]
    port: int  # explicit, else 80
    path: str  # "" or starting with "/", without a trailing "/"
    connect_host: str  # the literal loopback IP to connect to ("localhost" when it was not resolved)
    connect_hosts: tuple[str, ...]  # every loopback IP to try in turn, connect_host first

    @property
    def where(self) -> str:
        """``host:port``, for messages and the Host header."""
        return _where(self.host, self.port)


def _where(host: str, port: Any) -> str:
    shown = f"[{host}]" if ":" in host else host
    return shown if port is None else f"{shown}:{port}"


def is_loopback_ip(text: str) -> bool:
    """Whether ``text`` is a literal loopback address: 127.0.0.0/8, ::1 or ::ffff:127.x.y.z. False for names."""
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


def _is_localhost(host: str) -> bool:
    return host.lower() == LOCALHOST


def check_local_url(url: str, *, resolve: bool = True) -> LocalUrl:
    """``url`` checked as a plain http address on this Mac. Raises ValueError with a plain sentence.

    With ``resolve`` the name ``localhost`` must resolve only to loopback addresses (a hosts entry can
    point it elsewhere); without it no name is looked up, as settings validation needs.
    """
    # urlsplit quietly drops some of these, so the address used would differ from the one stored.
    if any(char.isspace() or not char.isprintable() for char in url):
        raise ValueError("the local address must not hold spaces or control characters")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError("the local address is not a valid URL") from None
    if parts.scheme.lower() != "http":
        raise ValueError("the local address must start with http://")
    if parts.username is not None or parts.password is not None or "?" in url or "#" in url:
        raise ValueError("the local address must not hold a user name, a query or a fragment")
    host = parts.hostname or ""
    if not (is_loopback_ip(host) or _is_localhost(host)):
        raise ValueError(f"the local address must be on this Mac (127.0.0.1, ::1 or localhost); {host or 'an empty host'} is not")
    if port == 0:
        raise ValueError("the local address needs a port from 1 to 65535")
    port = 80 if port is None else port
    hosts = (host,)
    if _is_localhost(host) and resolve:
        try:
            infos = socket.getaddrinfo(LOCALHOST, port, type=socket.SOCK_STREAM)
        except OSError:
            infos = []
        addresses = [str(info[4][0]) for info in infos]
        if not addresses or not all(is_loopback_ip(address) for address in addresses):
            raise ValueError("localhost does not point to this Mac here (check /etc/hosts)")
        # Every answer is kept: localhost may name ::1 first while a server listens on 127.0.0.1 only.
        hosts = tuple(dict.fromkeys(addresses))
    return LocalUrl(
        url=url, host=host, port=port, path=parts.path.rstrip("/"), connect_host=hosts[0], connect_hosts=hosts
    )


def shown_text(text: Any, limit: int) -> str:
    """Text that a program on this Mac sent, made safe for a log line or an error message: one line of at
    most ``limit`` characters. Every character that is not printable (a line break, a terminal escape)
    becomes a space, and each run of spaces becomes one. Bytes are read as UTF-8; anything else is ""."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    if not isinstance(text, str):
        return ""
    printable = "".join(char if char.isprintable() else " " for char in text)
    return " ".join(printable.split())[:limit]


# The offline guard.

_lock = threading.Lock()
_warned: set[str] = set()
_ABSENT = object()
_SOCKET_METHODS = ("connect", "connect_ex", "sendto", "sendmsg")
_MODULE_FUNCTIONS = (
    "getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo", "create_connection",
)
# name -> the function the wrapper calls; and the value to put back (_ABSENT: inherited, so deleted).
# Both are kept after the guard is removed, so a thread still inside a wrapper can finish its call.
_originals: dict[str, Callable[..., Any]] = {}
_restore: dict[str, Any] = {}
_on = False


def _refuse(host: str, port: Any = None) -> OfflineRefusal:
    key = _where(host, port)
    with _lock:
        first = key not in _warned
        _warned.add(key)
    if first:
        log.warning("offline: refused a connection to %s", key)
    return OfflineRefusal(host, port)


def _text(host: Any) -> str:
    return host.decode("ascii", "replace") if isinstance(host, (bytes, bytearray)) else str(host)


def _check_address(sock: socket.socket, address: Any) -> None:
    """Refuse an AF_INET or AF_INET6 address that is not loopback; AF_UNIX passes; any other family is refused."""
    if sock.family == socket.AF_UNIX:
        return
    if sock.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple) and len(address) >= 2:
        host = _text(address[0])
        if is_loopback_ip(host):
            return
        raise _refuse(host, address[1])
    raise _refuse(_text(address))


def _connect(self: socket.socket, address: Any) -> None:
    _check_address(self, address)
    return _originals["connect"](self, address)


def _connect_ex(self: socket.socket, address: Any) -> int:
    _check_address(self, address)
    return _originals["connect_ex"](self, address)


def _sendto(self: socket.socket, data: Any, *args: Any) -> int:
    if args:
        _check_address(self, args[-1])  # sendto(data, address) or sendto(data, flags, address)
    return _originals["sendto"](self, data, *args)


def _sendmsg(self: socket.socket, buffers: Any, *args: Any, **kwargs: Any) -> int:
    address = kwargs.get("address", args[2] if len(args) >= 3 else None)
    if address is not None:
        _check_address(self, address)
    return _originals["sendmsg"](self, buffers, *args, **kwargs)


def _getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
    if host is None:
        return _originals["getaddrinfo"](host, port, *args, **kwargs)
    name = _text(host)
    if not (is_loopback_ip(name) or _is_localhost(name)):
        raise _refuse(name, port)
    infos = [info for info in _originals["getaddrinfo"](host, port, *args, **kwargs) if is_loopback_ip(str(info[4][0]))]
    if not infos:
        raise _refuse(name, port)
    return infos


def _gethostbyname(host: Any) -> str:
    name = _text(host)
    if not (is_loopback_ip(name) or _is_localhost(name)):
        raise _refuse(name)
    address = _originals["gethostbyname"](host)
    if not is_loopback_ip(address):
        raise _refuse(name)
    return address


def _gethostbyname_ex(host: Any) -> tuple[str, list[str], list[str]]:
    name = _text(host)
    if not (is_loopback_ip(name) or _is_localhost(name)):
        raise _refuse(name)
    hostname, aliases, addresses = _originals["gethostbyname_ex"](host)
    kept = [address for address in addresses if is_loopback_ip(address)]
    if not kept:
        raise _refuse(name)
    return hostname, aliases, kept


def _gethostbyaddr(address: Any) -> tuple[str, list[str], list[str]]:
    name = _text(address)
    if not is_loopback_ip(name):
        raise _refuse(name)
    return _originals["gethostbyaddr"](address)


def _getnameinfo(address: Any, flags: int) -> tuple[str, str]:
    """A reverse lookup of an address that is not loopback would ask a DNS server; a numeric answer passes."""
    host = _text(address[0]) if isinstance(address, tuple) and address else _text(address)
    if not (is_loopback_ip(host) or flags & socket.NI_NUMERICHOST):
        raise _refuse(host)
    return _originals["getnameinfo"](address, flags)


def _create_connection(address: Any, *args: Any, **kwargs: Any) -> socket.socket:
    host, port = address[0], address[1]
    name = _text(host)
    if not (is_loopback_ip(name) or _is_localhost(name)):
        raise _refuse(name, port)
    return _originals["create_connection"](address, *args, **kwargs)


_WRAPPERS: dict[str, Callable[..., Any]] = {
    "connect": _connect,
    "connect_ex": _connect_ex,
    "sendto": _sendto,
    "sendmsg": _sendmsg,
    "getaddrinfo": _getaddrinfo,
    "gethostbyname": _gethostbyname,
    "gethostbyname_ex": _gethostbyname_ex,
    "gethostbyaddr": _gethostbyaddr,
    "getnameinfo": _getnameinfo,
    "create_connection": _create_connection,
}


def offline() -> bool:
    """Whether the offline guard is installed."""
    return _on


def set_offline(on: bool) -> None:
    """Install (``on``) or remove the offline guard. Logs only when the state changes."""
    global _on
    with _lock:
        if on == _on:
            return
        _on = on
        if on:
            _warned.clear()
            for name in _SOCKET_METHODS:
                _originals[name] = getattr(socket.socket, name)
                _restore[name] = vars(socket.socket).get(name, _ABSENT)
                setattr(socket.socket, name, _WRAPPERS[name])
            for name in _MODULE_FUNCTIONS:
                _originals[name] = _restore[name] = getattr(socket, name)
                setattr(socket, name, _WRAPPERS[name])
        else:
            for name in _SOCKET_METHODS:
                if _restore[name] is _ABSENT:
                    delattr(socket.socket, name)
                else:
                    setattr(socket.socket, name, _restore[name])
            for name in _MODULE_FUNCTIONS:
                setattr(socket, name, _restore[name])
    if on:
        log.info("offline: on. The brain connects only to this Mac; any other address is refused")
    else:
        log.info("offline: off")


def assert_offline_ready() -> None:
    """Raise RuntimeError unless every wrapper of the offline guard is in place."""
    missing = [name for name in _SOCKET_METHODS if getattr(socket.socket, name) is not _WRAPPERS[name]]
    missing += [name for name in _MODULE_FUNCTIONS if getattr(socket, name) is not _WRAPPERS[name]]
    if missing:
        raise RuntimeError(f"the offline guard is not in place for: {', '.join(missing)}")
