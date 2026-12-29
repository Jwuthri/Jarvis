"""Offline mode: a whole build with every role on this Mac runs a spoken turn while the brain refuses other
computers, an Apply that turns it on sets the guard before the old session closes, and turning it off puts
back every function of the socket module."""

from __future__ import annotations

import copy
import json
import socket
import unittest
from dataclasses import replace
from typing import Any

from jarvis import net_guard
from jarvis import supervisor as sup

from tests.unit.local_fakes import chat_answer
from tests.unit.local_voice_fakes import noise, speech
from tests.unit.test_local_wiring import LocalCase, local_values
from tests.unit.test_session import is_type, until

SOCKET_METHODS = ("connect", "connect_ex", "sendto", "sendmsg")
MODULE_FUNCTIONS = ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "create_connection")


class OldSession:
    """The session an Apply replaces: it records whether the guard was on when its close started."""

    halted = False
    capped = False

    def __init__(self) -> None:
        self.offline_at_close: list[bool] = []

    async def close(self, **_: Any) -> None:
        self.offline_at_close.append(net_guard.offline())


class OfflineBuildTest(LocalCase):
    async def test_a_whole_build_offline_runs_one_spoken_turn(self) -> None:
        (self.helper.parent / "fake_helper.json").write_text(json.dumps({"text": "what time is it", "mode": None}))
        self.server.reply_with(chat_answer("It is noon."))
        with self.assertLogs("jarvis", "INFO") as logs:
            # The synthetic noise burst is not human speech. Keep the loudness detector
            # deterministic even on a Mac with optional Silero weights installed.
            await self.build(local_values(self.home, self.docs, self.server.url, str(self.helper), offline=True),
                             start=replace(self.start, vad_silence_ms=700))
            self.assertTrue(net_guard.offline())
            net_guard.assert_offline_ready()
            link = await self.attach(mic_rates=[16000])
            self.assertEqual(link.messages("settings")[0]["egress"]["offline"], True)
            self.assertTrue(link.messages("settings")[0]["egress"]["nothing_leaves"])
            await self.text(link, {"type": "live.start"})
            await link.wait_state("listening", timeout=15.0)
            # The room's noise sets the floor of the voice activity detector, then one question.
            await self.mic(link, noise(1000, -70.0) + speech(600) + noise(800, -70.0, seed=1))
            end = await link.wait_for(is_type("audio.end"), timeout=15.0)
            played_ms = end["total_samples"] * 1000 // 24000
            await self.text(link, {"type": "playback", "response": end["response"], "played_ms": played_ms, "state": "done", "underruns": 0})
            await until(lambda: [m["text"] for m in link.messages("transcript") if m["role"] == "model" and m["final"]], timeout=5.0)
            with self.assertRaises(net_guard.OfflineRefusal):
                socket.create_connection(("192.0.2.1", 80), timeout=1.0)
        self.assertEqual(end["total_samples"], 4800)  # the fake say speaks 200 ms per sentence
        transcripts = [(m["role"], m["text"]) for m in link.messages("transcript") if m["final"]]
        self.assertEqual(transcripts, [("user", "what time is it"), ("model", "It is noon.")])
        chat = [request for request in self.server.requests if request["path"] == "/v1/chat/completions"]
        self.assertEqual(len(chat), 1)
        self.assertEqual(chat[0]["json"]["messages"][-1], {"role": "user", "content": "what time is it"})
        self.assertNotIn("authorization", chat[0]["headers"])
        lines = [record.getMessage() for record in logs.records]
        self.assertIn("offline: on. The brain connects only to this Mac; any other address is refused", lines)
        self.assertIn("offline: refused a connection to 192.0.2.1:80", lines)
        self.assertEqual(link.errors(), [])

    async def test_an_apply_that_turns_offline_on_sets_the_guard_before_the_old_session_closes(self) -> None:
        online = local_values(self.home, self.docs, self.server.url, str(self.helper))
        with self.assertLogs("jarvis", "INFO"):
            await self.build(online)
        self.assertFalse(net_guard.offline())
        await self.session.close()
        offline = copy.deepcopy(online)
        offline["limits"]["offline"] = True
        old = OldSession()
        with self.assertLogs("jarvis", "INFO"):
            self.session = await self.sup._rebuild(old, sup._Pending(offline, offline, (), ("limits.offline",), ()))  # type: ignore[arg-type]
        self.assertEqual(old.offline_at_close, [True])
        self.assertTrue(net_guard.offline())
        await self.session.close()
        old = OldSession()
        with self.assertLogs("jarvis", "INFO"):
            self.session = await self.sup._rebuild(old, sup._Pending(online, online, (), ("limits.offline",), ()))  # type: ignore[arg-type]
        self.assertEqual(old.offline_at_close, [True])  # turning it off waits for the new build
        self.assertFalse(net_guard.offline())


class GuardTest(unittest.TestCase):
    def test_turning_it_off_restores_every_original_function(self) -> None:
        methods = {name: getattr(socket.socket, name) for name in SOCKET_METHODS}
        functions = {name: getattr(socket, name) for name in MODULE_FUNCTIONS}
        self.addCleanup(net_guard.set_offline, False)
        with self.assertLogs("jarvis", "INFO"):
            net_guard.set_offline(True)
        net_guard.assert_offline_ready()
        with self.assertLogs("jarvis", "INFO"):
            net_guard.set_offline(False)
        for name, original in methods.items():
            self.assertIs(getattr(socket.socket, name), original, name)
        for name, original in functions.items():
            self.assertIs(getattr(socket, name), original, name)
        with self.assertRaises(RuntimeError):
            net_guard.assert_offline_ready()


if __name__ == "__main__":
    unittest.main()
