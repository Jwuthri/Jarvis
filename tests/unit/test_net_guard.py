"""The loopback URL check and the offline guard of the brain process.

The guard is installed and removed in every test, and each refusal is checked to happen before any
I/O: the refused addresses are documentation addresses (192.0.2.0/24) and example.com, and a socket
level refusal is raised before the real function runs.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import socket
import unittest
from typing import Any
from unittest import mock

from jarvis import net_guard
from jarvis.net_guard import OfflineRefusal, check_local_url, shown_text

HAVE_WEBSOCKETS = importlib.util.find_spec("websockets") is not None
LOOPBACK_INFO = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 9))]
OUTSIDE_INFO = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 9))]
GUARDED_METHODS = ("connect", "connect_ex", "sendto", "sendmsg")
GUARDED_FUNCTIONS = ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo", "create_connection")


def _fixed_getaddrinfo(infos: list[Any]) -> Any:
    def getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        return [(family, kind, proto, name, (address[0], port)) for family, kind, proto, name, address in infos]

    return getaddrinfo


class CheckLocalUrlTest(unittest.TestCase):
    def test_loopback_literals_are_accepted(self) -> None:
        target = check_local_url("http://127.0.0.2:1/v1/")
        self.assertEqual((target.host, target.port, target.path, target.connect_host), ("127.0.0.2", 1, "/v1", "127.0.0.2"))
        target = check_local_url("http://[::1]:8/x")
        self.assertEqual((target.host, target.port, target.path, target.connect_host), ("::1", 8, "/x", "::1"))
        self.assertEqual(target.where, "[::1]:8")
        self.assertEqual(check_local_url("http://127.0.0.1").port, 80)

    def test_localhost_resolves_to_its_first_loopback_address(self) -> None:
        with mock.patch.object(socket, "getaddrinfo", _fixed_getaddrinfo(LOOPBACK_INFO)):
            target = check_local_url("http://localhost:9")
        self.assertEqual((target.host, target.connect_host, target.port), ("localhost", "127.0.0.1", 9))

    def test_localhost_keeps_every_loopback_answer_in_order(self) -> None:
        both = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 9, 0, 0)), *LOOPBACK_INFO, *LOOPBACK_INFO]
        with mock.patch.object(socket, "getaddrinfo", _fixed_getaddrinfo(both)):
            target = check_local_url("http://localhost:9")
        self.assertEqual((target.connect_host, target.connect_hosts), ("::1", ("::1", "127.0.0.1")))
        self.assertEqual(check_local_url("http://127.0.0.1:9").connect_hosts, ("127.0.0.1",))

    def test_localhost_pointing_elsewhere_is_refused(self) -> None:
        with mock.patch.object(socket, "getaddrinfo", _fixed_getaddrinfo(LOOPBACK_INFO + OUTSIDE_INFO)):
            with self.assertRaisesRegex(ValueError, r"localhost does not point to this Mac here \(check /etc/hosts\)"):
                check_local_url("http://localhost:9")

    def test_without_resolve_no_name_is_looked_up(self) -> None:
        with mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("looked up")):
            self.assertEqual(check_local_url("http://localhost:9/v1", resolve=False).host, "localhost")

    def test_refusals(self) -> None:
        cases = {
            "https://127.0.0.1:1/v1": "the local address must start with http://",
            "http://user:pass@127.0.0.1:1/v1": "the local address must not hold a user name, a query or a fragment",
            "http://127.0.0.1:1/v1?q=1": "the local address must not hold a user name, a query or a fragment",
            "http://127.0.0.1:1/v1#top": "the local address must not hold a user name, a query or a fragment",
            "http://192.168.1.2:11434/v1": "the local address must be on this Mac (127.0.0.1, ::1 or localhost); 192.168.1.2 is not",
            "http://example.com/v1": "the local address must be on this Mac (127.0.0.1, ::1 or localhost); example.com is not",
            "http://127.0.0.1\t:1/v1": "the local address must not hold spaces or control characters",
            "http://127.0.0.1:1/v1\r\nX: y": "the local address must not hold spaces or control characters",
            "http://127.0.0.1:1/my models": "the local address must not hold spaces or control characters",
            "http://127.0.0.1:0/v1": "the local address needs a port from 1 to 65535",
        }
        for url, message in cases.items():
            with self.subTest(url=url):
                with self.assertRaises(ValueError) as caught:
                    check_local_url(url, resolve=False)
                self.assertEqual(str(caught.exception), message)

    def test_is_loopback_ip(self) -> None:
        for text in ("127.0.0.1", "127.255.0.9", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(net_guard.is_loopback_ip(text), text)
        for text in ("localhost", "10.0.0.5", "::ffff:10.0.0.5", "0.0.0.0", "::", ""):
            self.assertFalse(net_guard.is_loopback_ip(text), text)


class ShownTextTest(unittest.TestCase):
    def test_text_from_a_program_becomes_one_printable_line(self) -> None:
        self.assertEqual(shown_text("a\x1b[2Jb\x07c\r\n  d\u202ee\x00", 100), "a [2Jb c d e")
        self.assertEqual(shown_text(b"line\xff\x1b", 100), "line\ufffd")
        self.assertEqual(shown_text("x" * 50, 10), "x" * 10)
        self.assertEqual(shown_text(None, 10), "")
        self.assertEqual(shown_text({"message": "x"}, 10), "")


class GuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.methods = {name: getattr(socket.socket, name) for name in GUARDED_METHODS}
        self.functions = {name: getattr(socket, name) for name in GUARDED_FUNCTIONS}
        self.addCleanup(self.assertRestored)  # runs last: nothing a test patched is left behind
        self.logs = self.enterContext(self.assertLogs("jarvis.net_guard", logging.INFO))

    def guard(self) -> None:
        net_guard.set_offline(True)
        self.addCleanup(net_guard.set_offline, False)

    def guard_over(self, getaddrinfo: Any) -> None:
        """The guard installed over a patched getaddrinfo, removed before the patch ends."""
        patch = mock.patch.object(socket, "getaddrinfo", getaddrinfo)
        patch.start()
        self.addCleanup(patch.stop)
        self.guard()

    def warnings(self) -> list[str]:
        return [record.getMessage() for record in self.logs.records if record.levelno == logging.WARNING]

    def assertRestored(self) -> None:
        for name, original in self.functions.items():
            self.assertIs(getattr(socket, name), original, name)

    def test_off_restores_every_original(self) -> None:
        self.assertFalse(net_guard.offline())
        net_guard.set_offline(True)
        self.assertTrue(net_guard.offline())
        net_guard.set_offline(False)
        self.assertFalse(net_guard.offline())
        for name, original in self.methods.items():
            self.assertIs(getattr(socket.socket, name), original, name)
            self.assertNotIn(name, vars(socket.socket), name)
        for name, original in self.functions.items():
            self.assertIs(getattr(socket, name), original, name)
        self.assertEqual(
            [record.getMessage() for record in self.logs.records],
            ["offline: on. The brain connects only to this Mac; any other address is refused", "offline: off"],
        )

    def test_set_offline_logs_only_a_change(self) -> None:
        self.guard()
        net_guard.set_offline(True)
        self.assertEqual(len(self.logs.records), 1)

    def test_assert_offline_ready(self) -> None:
        with self.assertRaises(RuntimeError):
            net_guard.assert_offline_ready()
        self.guard()
        net_guard.assert_offline_ready()
        with mock.patch.object(socket, "gethostbyname", self.functions["gethostbyname"]):
            with self.assertRaisesRegex(RuntimeError, "gethostbyname"):
                net_guard.assert_offline_ready()
        with mock.patch.object(socket.socket, "connect", self.methods["connect"]):
            with self.assertRaisesRegex(RuntimeError, "connect"):
                net_guard.assert_offline_ready()

    def test_refusals_come_before_any_io(self) -> None:
        self.guard()
        with mock.patch.dict(net_guard._originals, {name: mock.Mock(side_effect=AssertionError(name)) for name in net_guard._originals}):
            with self.assertRaises(OfflineRefusal):
                socket.create_connection(("192.0.2.1", 80))
            with self.assertRaises(OfflineRefusal):
                socket.getaddrinfo("example.com", 443)
            with self.assertRaises(OfflineRefusal):
                socket.gethostbyname("example.com")
            with self.assertRaises(OfflineRefusal):
                socket.gethostbyname_ex("example.com")
            with self.assertRaises(OfflineRefusal):
                socket.gethostbyaddr("192.0.2.1")
            with self.assertRaises(OfflineRefusal):
                socket.getnameinfo(("192.0.2.1", 80), 0)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                with self.assertRaises(OfflineRefusal):
                    udp.sendto(b"x", ("192.0.2.1", 53))
                with self.assertRaises(OfflineRefusal):
                    udp.sendto(b"x", 0, ("192.0.2.1", 53))
                with self.assertRaises(OfflineRefusal):
                    udp.sendmsg([b"x"], [], 0, ("192.0.2.1", 53))
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp:
                with self.assertRaises(OfflineRefusal):
                    tcp.connect(("192.0.2.1", 80))
                with self.assertRaises(OfflineRefusal):
                    tcp.connect_ex(("192.0.2.1", 80))
            with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as tcp6:
                with self.assertRaises(OfflineRefusal):
                    tcp6.connect(("2001:db8::1", 80, 0, 0))

    def test_refusal_text_and_one_warning_per_host(self) -> None:
        self.guard()
        with self.assertRaises(OfflineRefusal) as caught:
            socket.create_connection(("192.0.2.1", 80))
        self.assertEqual(str(caught.exception), "offline mode: Jarvis does not connect to 192.0.2.1:80")
        self.assertIsInstance(caught.exception, ConnectionRefusedError)
        for _ in range(3):
            with self.assertRaises(OfflineRefusal):
                socket.create_connection(("192.0.2.1", 80))
        with self.assertRaises(OfflineRefusal):
            socket.getaddrinfo("example.com", 443)
        self.assertEqual(
            self.warnings(),
            ["offline: refused a connection to 192.0.2.1:80", "offline: refused a connection to example.com:443"],
        )

    def test_localhost_mapped_elsewhere_is_refused(self) -> None:
        self.guard_over(_fixed_getaddrinfo(OUTSIDE_INFO))
        with self.assertRaises(OfflineRefusal):
            socket.getaddrinfo("localhost", 9)
        with self.assertRaises(OfflineRefusal):
            socket.create_connection(("localhost", 9))

    def test_localhost_keeps_only_loopback_results(self) -> None:
        self.guard_over(_fixed_getaddrinfo(OUTSIDE_INFO + LOOPBACK_INFO))
        self.assertEqual([info[4][0] for info in socket.getaddrinfo("localhost", 9)], ["127.0.0.1"])

    def test_loopback_connection_works(self) -> None:
        self.guard()
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
                accepted, _ = server.accept()
                with accepted:
                    client.sendall(b"ping")
                    self.assertEqual(accepted.recv(4), b"ping")
        self.assertEqual(self.warnings(), [])

    def test_numeric_and_loopback_name_lookups_pass(self) -> None:
        self.guard()
        self.assertEqual(socket.getnameinfo(("192.0.2.1", 80), socket.NI_NUMERICHOST | socket.NI_NUMERICSERV), ("192.0.2.1", "80"))
        socket.getnameinfo(("127.0.0.1", 80), socket.NI_NUMERICSERV)
        self.assertEqual(self.warnings(), [])

    def test_a_call_inside_a_wrapper_finishes_when_the_guard_goes_off(self) -> None:
        self.guard()
        checked = net_guard._check_address

        def check_then_go_off(sock: socket.socket, address: Any) -> None:
            checked(sock, address)
            net_guard.set_offline(False)  # another thread turns the guard off right after the check

        with socket.create_server(("127.0.0.1", 0)) as server, socket.socket() as client:
            with mock.patch.object(net_guard, "_check_address", check_then_go_off):
                client.connect(("127.0.0.1", server.getsockname()[1]))
            server.accept()[0].close()
        self.assertFalse(net_guard.offline())

    def test_unix_sockets_pass(self) -> None:
        self.guard()
        left, right = socket.socketpair(socket.AF_UNIX)
        with left, right:
            left.sendall(b"x")
            self.assertEqual(right.recv(1), b"x")


class AsyncGuardTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.logs = self.enterContext(self.assertLogs("jarvis.net_guard", logging.INFO))
        net_guard.set_offline(True)
        self.addCleanup(net_guard.set_offline, False)

    def assertRefusedInChain(self, exc: BaseException) -> None:
        seen: BaseException | None = exc
        texts = []
        while seen is not None:
            if isinstance(seen, OfflineRefusal):
                return
            texts.append(str(seen))
            seen = seen.__cause__ or seen.__context__
        self.assertTrue(any("offline mode" in text for text in texts), texts)

    async def test_asyncio_connections_are_refused(self) -> None:
        for host in ("192.0.2.1", "example.com"):
            with self.subTest(host=host):
                with self.assertRaises(OSError) as caught:
                    await asyncio.wait_for(asyncio.open_connection(host, 80), 5)
                self.assertRefusedInChain(caught.exception)

    async def test_asyncio_loopback_works(self) -> None:
        async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.write(await reader.readexactly(2))
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(echo, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"hi")
            self.assertEqual(await reader.readexactly(2), b"hi")
            writer.close()
            await writer.wait_closed()

    @unittest.skipUnless(HAVE_WEBSOCKETS, "the websockets package is not installed")
    async def test_websockets_fails_before_sending(self) -> None:
        import websockets

        with mock.patch.dict(net_guard._originals, {"connect": mock.Mock(side_effect=AssertionError("sent"))}):
            with self.assertRaises(OSError) as caught:
                await asyncio.wait_for(websockets.connect("ws://192.0.2.1:9"), 5)
        self.assertRefusedInChain(caught.exception)


if __name__ == "__main__":
    unittest.main()
