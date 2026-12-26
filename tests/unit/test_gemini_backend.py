"""GeminiLiveBackend over an in-memory transport, and GenaiLiveTransport over a fake google.genai module."""

import asyncio
import sys
import types
import unittest
from typing import Any
from unittest import mock

from jarvis.live import gemini_codec as codec
from jarvis.live import gemini_live as gl
from jarvis.live.base import (
    AudioOut,
    BackendClosedError,
    Closed,
    Error,
    Idle,
    LiveBackend,
    Ready,
    ResponseDone,
    ResumeToken,
    SessionConfig,
    ToolCall,
    ToolCancel,
    Transcript,
)

from tests.unit.test_gemini_codec import JPEG, TOOL, audio_message, handle, sent_texts, text_message

CFG = SessionConfig(model="gemini-live-1", instructions="Be brief.", voice="Kore", language="en-US", tools=[TOOL])
_DROP = object()
GEN = {"serverContent": {"generationComplete": True}}
DONE = {"serverContent": {"turnComplete": True}}
START = {"voiceActivity": {"type": "ACTIVITY_START"}}
END = {"voiceActivity": {"type": "ACTIVITY_END"}}


class FakeTransport:
    """In-memory provider connection: completes setup, records what the adapter sends."""

    def __init__(self, config: dict[str, Any], *, refuse: bool = False) -> None:
        self.config = config
        self.sent: list[dict[str, Any]] = []
        self.inbox: asyncio.Queue[Any] = asyncio.Queue()
        self.closed = False
        self.inbox.put_nowait(_DROP if refuse else {"setupComplete": {}})

    def push(self, *messages: dict[str, Any]) -> None:
        for message in messages:
            self.inbox.put_nowait(message)

    def drop(self) -> None:
        self.inbox.put_nowait(_DROP)

    async def send(self, message: dict[str, Any]) -> None:
        if self.closed:
            raise gl.TransportClosed("closed")
        self.sent.append(message)

    async def recv(self) -> dict[str, Any]:
        message = await self.inbox.get()
        if message is _DROP:
            self.closed = True
            raise gl.TransportClosed("connection dropped")
        return message

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.inbox.put_nowait(_DROP)

    def control(self) -> list[dict[str, Any]]:
        """Sent messages other than mic audio and frames."""
        return [m for m in self.sent if "realtimeInput" not in m or "audioStreamEnd" in m["realtimeInput"]]


class Factory:
    def __init__(self) -> None:
        self.transports: list[FakeTransport] = []
        self.refuse_handles = False
        self.fail_network = 0  # this many next connects fail with OSError
        self.setup_errors: list[BaseException] = []  # raised by the next connects, in order
        self.handles: list[str | None] = []  # the handle each connect asked for

    async def __call__(self, model: str, config: dict[str, Any]) -> FakeTransport:
        assert model == "gemini-live-1"
        self.handles.append(config["sessionResumption"].get("handle"))
        if self.fail_network:
            self.fail_network -= 1
            raise OSError("network unreachable")
        if self.setup_errors:
            raise self.setup_errors.pop(0)
        refuse = self.refuse_handles and "handle" in config["sessionResumption"]
        transport = FakeTransport(config, refuse=refuse)
        self.transports.append(transport)
        return transport

    @property
    def last(self) -> FakeTransport:
        return self.transports[-1]


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


class BackendCase(unittest.IsolatedAsyncioTestCase):
    """A connected backend over the in-memory transport, and the events it emitted."""

    async def asyncSetUp(self) -> None:
        self.factory = Factory()
        self.backend = gl.GeminiLiveBackend(
            self.factory, retry_delays_s=(0, 0), notify_silence_s=0.0, reply_wait_s=0.05, go_away_margin_s=0.0
        )
        self.events: list[Any] = []
        await self.backend.connect(CFG)
        self.collector = asyncio.create_task(self._collect())
        await settle()

    async def asyncTearDown(self) -> None:
        await self.backend.close()
        await asyncio.wait_for(self.collector, 1)

    async def _collect(self) -> None:
        async for event in self.backend.events():
            self.events.append(event)

    async def push(self, *messages: dict[str, Any]) -> None:
        self.factory.last.push(*messages)
        await settle()

    def of(self, kind: type) -> list[Any]:
        return [e for e in self.events if isinstance(e, kind)]


class BackendTest(BackendCase):
    async def test_connect_and_caps(self) -> None:
        self.assertIsInstance(self.backend, LiveBackend)
        caps = self.backend.caps
        self.assertEqual((caps.audio_in_rate, caps.audio_out_rate, caps.video, caps.max_fps), (16000, 24000, "frames", 1.0))
        self.assertTrue(caps.async_tools and caps.resumption and not caps.tested)
        self.assertEqual(caps.max_connection_s, 3600)
        self.assertEqual([e.session_id for e in self.of(Ready)], ["gemini-live-1#1"])
        self.assertEqual(self.factory.last.config["sessionResumption"], {})

    async def test_send_before_connect_and_after_close(self) -> None:
        backend = gl.GeminiLiveBackend(self.factory)
        with self.assertRaises(BackendClosedError):
            await backend.send_audio(b"\x00\x00")
        await self.backend.close()
        with self.assertRaises(BackendClosedError):
            await self.backend.send_audio(b"\x00\x00")

    async def test_model_mismatch_is_refused(self) -> None:
        backend = gl.GeminiLiveBackend(self.factory, model="gemini-4-live")
        with self.assertRaisesRegex(ValueError, "does not match"):
            await backend.connect(CFG)
        with self.assertRaises(ValueError):
            gl.GeminiLiveBackend(self.factory, model="gemini-4-live", platform="vertex")

    async def test_audio_and_turn(self) -> None:
        await self.backend.send_audio(b"\x01\x00" * 160)
        self.assertEqual(self.factory.last.sent[0], codec.audio_input(b"\x01\x00" * 160))
        await self.push(START, END, text_message("Four."), audio_message(2400), GEN, DONE)
        self.assertEqual([e.response for e in self.of(AudioOut)], [1])
        self.assertEqual([(d.response, d.total_samples) for d in self.of(ResponseDone)], [(1, 2400)])
        self.assertEqual(len(self.of(Idle)), 1)

    async def test_images_rate_limited_and_never_removed(self) -> None:
        self.assertTrue(await self.backend.send_image(JPEG))
        self.assertFalse(await self.backend.send_image(JPEG))
        self.assertEqual(self.backend.images_dropped, 1)
        before = len(self.factory.last.sent)
        await self.backend.clear_images()
        self.assertEqual(len(self.factory.last.sent), before)
        self.assertEqual(self.backend.images_kept_after_clear, 1)

    async def test_context_waits_for_the_generation_to_end(self) -> None:
        await self.push(audio_message(2400))
        await self.backend.send_text("The user shares a window.", "context")
        self.assertEqual(sent_texts(self.factory.last.control()), [])
        await self.push(GEN, DONE)
        control = self.factory.last.control()
        self.assertEqual(sent_texts(control), ["The user shares a window."])
        self.assertFalse(control[-1]["clientContent"]["turnComplete"])

    async def test_notify_waits_for_idle(self) -> None:
        await self.push(audio_message(2400))
        await self.backend.send_text("[task 1 done]", "notify")
        self.assertEqual(sent_texts(self.factory.last.control()), [])
        await self.push(GEN, DONE)
        control = self.factory.last.control()
        self.assertEqual(sent_texts(control), ["[task 1 done]"])
        self.assertTrue(control[-1]["clientContent"]["turnComplete"])

    async def test_notify_waits_while_a_reply_is_expected(self) -> None:
        await self.push(START, END)
        await self.backend.send_text("[task 1 done]", "notify")
        self.assertEqual(sent_texts(self.factory.last.control()), [])
        # The notification starts its own reply timer. Check as soon as the first wait expires,
        # before a loaded test machine can sleep through both deadlines.
        async with asyncio.timeout(2):
            while not self.of(Idle) or not sent_texts(self.factory.last.control()):
                await asyncio.sleep(0.002)
        self.assertEqual(sent_texts(self.factory.last.control()), ["[task 1 done]"])
        self.assertEqual(len(self.of(Idle)), 1)

    async def test_typed_text_replaces_a_reply_without_audio(self) -> None:
        await self.push(text_message("Let me"))
        await self.backend.send_text("What time is it?", "user")
        message = self.factory.last.control()[-1]
        self.assertEqual(sent_texts([message]), [codec.DISCARDED_NOTE, "What time is it?"])
        self.assertTrue(message["clientContent"]["turnComplete"])
        await self.push(audio_message(10), {"serverContent": {"interrupted": True}}, DONE)
        self.assertEqual(self.of(AudioOut), [])

    async def test_tool_result_schedulings(self) -> None:
        await self.push({"toolCall": {"functionCalls": [{"id": "a", "name": "n", "args": {}}, {"id": "b", "name": "n", "args": {}}, {"id": "c", "name": "n", "args": {}}]}})
        self.assertEqual([c.call_id for c in self.of(ToolCall)], ["a", "b", "c"])
        self.assertTrue(await self.backend.send_tool_result("a", "n", {"v": 1}, "silent"))
        self.assertEqual(self.factory.last.control()[-1], codec.tool_responses([("a", "n", {"v": 1})], "silent"))
        self.assertFalse(await self.backend.send_tool_result("a", "n", {"v": 1}, "silent"))
        # when_idle waits while another call is open, then goes out with the rest.
        self.assertTrue(await self.backend.send_tool_result("b", "n", {"v": 2}, "when_idle"))
        self.assertEqual(len(self.factory.last.control()), 1)
        self.assertTrue(await self.backend.send_tool_result("c", "n", {"v": 3}, "interrupt"))
        control = self.factory.last.control()
        self.assertEqual(control[1:], [codec.tool_responses([("c", "n", {"v": 3})], "interrupt")])
        # The reply the interrupt result asked for runs first; the held result follows it.
        await self.push(audio_message(2400), GEN, DONE)
        self.assertEqual(self.factory.last.control()[2:], [codec.tool_responses([("b", "n", {"v": 2})], "when_idle")])
        self.assertFalse(await self.backend.send_tool_result("zzz", "n", {}, "when_idle"))

    async def test_withdraw_reopens_calls(self) -> None:
        await self.push({"toolCall": {"functionCalls": [{"id": "a", "name": "n", "args": {}}]}}, audio_message(2400))
        self.assertTrue(await self.backend.send_tool_result("a", "n", {"v": 1}, "when_idle"))
        self.assertEqual(self.backend.withdraw_tool_results(), ("a",))
        self.assertEqual(self.backend.withdraw_tool_results(), ())
        self.assertTrue(await self.backend.send_tool_result("a", "n", {"cancelled": True}, "silent"))

    async def test_halt_records_held_results_and_cancels(self) -> None:
        await self.push({"toolCall": {"functionCalls": [{"id": "a", "name": "n", "args": {}}]}}, text_message("Checking"))
        self.assertTrue(await self.backend.send_tool_result("a", "n", {"v": 1}, "when_idle"))
        await self.backend.send_text("[task done]", "notify")
        await self.backend.interrupt(0, response=None)
        control = self.factory.last.control()
        self.assertEqual(control[0], codec.tool_responses([("a", "n", {"v": 1})], "silent"))
        self.assertEqual(sent_texts(control[1:]), [codec.DISCARDED_NOTE + codec.UNHEARD_TOOLS])
        await self.push({"serverContent": {"interrupted": True}}, DONE)
        self.assertEqual(sent_texts(self.factory.last.control()), [codec.DISCARDED_NOTE + codec.UNHEARD_TOOLS])  # the notice was dropped

    async def test_interrupt_cuts_by_number(self) -> None:
        await self.push(text_message("One two three four five six."), audio_message(3 * 24000))
        await self.backend.interrupt(800, response=1)
        await settle()
        cut = [e for e in self.of(Transcript) if e.cut]
        self.assertEqual([(c.response, c.final) for c in cut], [(1, True)])
        self.assertIn("[brain note]", sent_texts(self.factory.last.control())[0])

    async def test_resumption_handle_is_used_on_reconnect(self) -> None:
        await self.push({"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}})
        self.assertEqual([e.token for e in self.of(ResumeToken)], ["h1"])
        self.factory.last.drop()
        await settle()
        self.assertEqual(len(self.factory.transports), 2)
        self.assertEqual(self.factory.last.config["sessionResumption"], {"handle": "h1"})
        self.assertEqual(len(self.of(Ready)), 2)
        self.assertEqual(self.of(Error), [])

    async def test_reconnect_without_handle_reports_context_lost(self) -> None:
        await self.push({"toolCall": {"functionCalls": [{"id": "a", "name": "n", "args": {}}]}}, audio_message(2400))
        self.factory.last.drop()
        await settle()
        self.assertEqual([e.ids for e in self.of(ToolCancel)], [("a",)])
        self.assertEqual([e.code for e in self.of(Error)], ["context_lost"])
        self.assertEqual([(d.response, d.total_samples) for d in self.of(ResponseDone)], [(1, 2400)])

    async def test_refused_handle_falls_back_to_a_new_conversation(self) -> None:
        await self.push({"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}})
        self.factory.refuse_handles = True
        self.factory.last.drop()
        await settle()
        self.assertEqual(len(self.factory.transports), 3)
        self.assertEqual(self.factory.last.config["sessionResumption"], {})
        self.assertEqual([e.code for e in self.of(Error)], ["context_lost"])

    async def test_mic_buffered_while_reconnecting(self) -> None:
        self.factory.fail_network = 1
        self.factory.last.drop()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await self.backend.send_audio(b"\x02\x00" * 10)
        self.assertFalse(await self.backend.send_image(JPEG))
        with self.assertRaises(BackendClosedError):
            await self.backend.send_text("hi", "user")
        await settle()
        self.assertEqual(self.factory.last.sent[0], codec.audio_input(b"\x02\x00" * 10))

    async def test_reconnect_gives_up(self) -> None:
        self.factory.fail_network = 5
        self.factory.last.drop()
        await settle()
        self.assertEqual(len(self.of(Closed)), 1)
        self.assertIn("reconnect failed", self.of(Closed)[0].reason)

    async def test_go_away_switches_when_quiet(self) -> None:
        await self.push({"sessionResumptionUpdate": {"newHandle": "h2", "resumable": True}}, audio_message(2400))
        await self.push({"goAway": {"timeLeft": "30s"}})
        self.assertEqual(len(self.factory.transports), 1)  # a reply is running
        await self.push(GEN, DONE)
        self.assertEqual(len(self.factory.transports), 1)  # h2 predates the reply that just ended
        await self.push({"sessionResumptionUpdate": {"newHandle": "h3", "resumable": True}})
        self.assertEqual(len(self.factory.transports), 2)
        self.assertEqual(self.factory.last.config["sessionResumption"], {"handle": "h3"})
        self.assertEqual(self.of(Error), [])  # resumed from a current handle: nothing was lost

    async def test_go_away_deadline_forces_the_switch(self) -> None:
        await self.push(audio_message(2400), {"goAway": {"timeLeft": "0.01s"}})
        await asyncio.sleep(0.05)
        await settle()
        self.assertEqual(len(self.factory.transports), 2)


def setup_error(code: int) -> gl.ProviderConnectError:
    return gl.ProviderConnectError(f"setup closed with {code}", refused=codec.setup_refused(code), code=code)


class ReconnectEdgeCaseTest(BackendCase):
    """Setup failures, lost typed text and resumed reconnects over the in-memory transport."""

    async def test_a_transient_setup_failure_keeps_the_handle(self) -> None:
        await self.push(handle("h1"))
        self.factory.setup_errors = [setup_error(1006)]
        self.factory.last.drop()
        await settle()
        self.assertEqual(self.factory.handles[1:], ["h1", "h1"])
        self.assertEqual(len(self.of(Ready)), 2)
        self.assertEqual(self.of(Error), [])

    async def test_typed_text_lost_with_the_connection_raises(self) -> None:
        self.factory.last.closed = True  # the socket is gone; the reader has not seen it yet
        with self.assertRaisesRegex(BackendClosedError, "not delivered"):
            await self.backend.send_text("What time is it?", "user")

    async def test_resumed_reconnect_reports_a_rewind(self) -> None:
        await self.push(handle("h1"), {"toolCall": {"functionCalls": [{"id": "a", "name": "n", "args": {}}]}})
        self.factory.last.drop()
        await settle()
        self.assertEqual(self.factory.last.config["sessionResumption"], {"handle": "h1"})
        self.assertEqual([e.code for e in self.of(Error)], ["context_rewound"])
        self.assertEqual([e.ids for e in self.of(ToolCancel)], [("a",)])

    async def test_a_reply_still_playing_after_a_resumed_reconnect_can_be_cut(self) -> None:
        await self.push(text_message("One two three four five six seven eight."), audio_message(24000 * 4), GEN, DONE)
        await self.push(handle("h1"), {"goAway": {"timeLeft": "30s"}})
        self.assertEqual(len(self.factory.transports), 2)  # switched while the client still plays reply 1
        self.assertEqual(self.of(Error), [])
        await self.backend.interrupt(1500, response=1)
        await settle()
        cuts = [t for t in self.of(Transcript) if t.cut]
        self.assertEqual([c.response for c in cuts], [1])
        self.assertTrue(cuts[0].text and "eight" not in cuts[0].text)
        self.assertEqual(len(sent_texts(self.factory.last.control())), 1)  # the heard-words note


class DuplicateSessionTest(unittest.IsolatedAsyncioTestCase):
    async def test_1008_is_retried_once_with_the_handle_then_dropped(self) -> None:
        factory = Factory()
        backend = gl.GeminiLiveBackend(factory, retry_delays_s=(0, 0, 0))
        await backend.connect(CFG)
        factory.last.push(handle("h1"))
        await settle()
        factory.setup_errors = [setup_error(1008), setup_error(1008)]
        factory.last.drop()
        await settle()
        self.assertEqual(factory.handles, [None, "h1", "h1", None])
        codes = [e.code for e in list(backend._events._queue) if isinstance(e, Error)]
        self.assertEqual(codes, ["context_lost"])
        await backend.close()

    async def test_1007_drops_the_handle_at_once(self) -> None:
        factory = Factory()
        backend = gl.GeminiLiveBackend(factory, retry_delays_s=(0, 0, 0))
        await backend.connect(CFG)
        factory.last.push(handle("h1"))
        await settle()
        factory.setup_errors = [setup_error(1007)]
        factory.last.drop()
        await settle()
        self.assertEqual(factory.handles, [None, "h1", None])
        await backend.close()

    async def test_a_transient_failure_of_the_initial_resume_is_raised(self) -> None:
        factory = Factory()
        factory.setup_errors = [setup_error(1011)]
        backend = gl.GeminiLiveBackend(factory)
        cfg = SessionConfig(model="gemini-live-1", instructions="", voice="Kore", language="en-US", resume_token="old")
        with self.assertRaises(gl.ProviderConnectError) as raised:
            await backend.connect(cfg)
        self.assertFalse(raised.exception.refused)
        self.assertEqual(factory.handles, ["old"])


class InitialResumeTest(unittest.IsolatedAsyncioTestCase):
    async def test_refused_resume_token_starts_fresh(self) -> None:
        factory = Factory()
        factory.refuse_handles = True
        backend = gl.GeminiLiveBackend(factory)
        cfg = SessionConfig(model="gemini-live-1", instructions="", voice="Kore", language="en-US", resume_token="old")
        await backend.connect(cfg)
        events = []
        while not backend._events.empty():
            events.append(backend._events.get_nowait())
        self.assertEqual([type(e) for e in events], [Ready, Error])
        self.assertEqual(events[1].code, "resume_failed")
        self.assertEqual(factory.last.config["sessionResumption"], {})
        await backend.close()


class ResumeTokenTest(unittest.IsolatedAsyncioTestCase):
    async def test_accepted_resume_token_is_used_on_the_next_reconnect(self) -> None:
        factory = Factory()
        backend = gl.GeminiLiveBackend(factory, retry_delays_s=(0,))
        cfg = SessionConfig(model="gemini-live-1", instructions="", voice="Kore", language="en-US", resume_token="old")
        await backend.connect(cfg)
        self.assertEqual(factory.last.config["sessionResumption"], {"handle": "old"})
        factory.last.drop()
        await settle()
        self.assertEqual(factory.last.config["sessionResumption"], {"handle": "old"})
        await backend.close()


class FakeSession:
    def __init__(self, batches: list[list[Any]]) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._batches = batches

    async def send_realtime_input(self, **kwargs: Any) -> None:
        self.calls.append(("send_realtime_input", kwargs))

    async def send_client_content(self, **kwargs: Any) -> None:
        raise RuntimeError("socket gone, key=AIzaSyA1234567890abcdefghijklmnopqrstu")

    async def receive(self) -> Any:
        if not self._batches:
            raise RuntimeError("ConnectionClosedError 1008")
        for message in self._batches.pop(0):
            yield message


class FakeMessage:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        assert kwargs == {"mode": "json", "by_alias": True, "exclude_none": True}
        return self.data


class GenaiTransportTest(unittest.IsolatedAsyncioTestCase):
    def fake_genai(self, session: FakeSession) -> tuple[mock.MagicMock, dict[str, Any]]:
        manager = mock.MagicMock()
        manager.__aenter__ = mock.AsyncMock(return_value=session)
        manager.__aexit__ = mock.AsyncMock(return_value=None)
        client = mock.MagicMock()
        client.aio.live.connect.return_value = manager
        genai = types.ModuleType("google.genai")
        genai.Client = mock.MagicMock(return_value=client)  # type: ignore[attr-defined]
        gtypes = types.ModuleType("google.genai.types")
        gtypes.HttpOptions = lambda **kw: ("HttpOptions", kw)  # type: ignore[attr-defined]
        gtypes.LiveConnectConfig = mock.MagicMock()  # type: ignore[attr-defined]
        gtypes.LiveConnectConfig.model_validate = lambda config: ("LiveConnectConfig", config)
        genai.types = gtypes  # type: ignore[attr-defined]
        google = types.ModuleType("google")
        google.genai = genai  # type: ignore[attr-defined]
        return manager, {"google": google, "google.genai": genai, "google.genai.types": gtypes}

    async def test_connect_send_and_receive(self) -> None:
        session = FakeSession([[FakeMessage({"serverContent": {"outputTranscription": {"text": "a"}}}), FakeMessage({"serverContent": {"turnComplete": True}})], [FakeMessage({"goAway": {"timeLeft": "5s"}})]])
        manager, modules = self.fake_genai(session)
        with mock.patch.dict(sys.modules, modules):
            transport = await gl.GenaiLiveTransport.connect("gemini-live-1", {"responseModalities": ["AUDIO"]}, platform="developer")
            genai = modules["google.genai"]
        genai.Client.assert_called_once_with(http_options=("HttpOptions", {"api_version": "v1beta"}))
        client = genai.Client.return_value
        client.aio.live.connect.assert_called_once_with(model="gemini-live-1", config=("LiveConnectConfig", {"responseModalities": ["AUDIO"]}))
        self.assertEqual(await transport.recv(), {"setupComplete": {}})
        self.assertEqual(await transport.recv(), {"serverContent": {"outputTranscription": {"text": "a"}}})
        self.assertEqual(await transport.recv(), {"serverContent": {"turnComplete": True}})
        self.assertEqual(await transport.recv(), {"goAway": {"timeLeft": "5s"}})  # a new receive() after turnComplete
        with self.assertRaises(gl.TransportClosed):
            await transport.recv()
        await transport.send(codec.audio_input(b"\x01\x00"))
        self.assertEqual(session.calls, [("send_realtime_input", {"audio": {"data": b"\x01\x00", "mime_type": "audio/pcm;rate=16000"}})])
        with self.assertRaises(gl.TransportClosed) as raised:
            await transport.send(codec.client_turns(["x"], turn_complete=True))
        self.assertNotIn("AIza", str(raised.exception))
        await transport.close()
        manager.__aexit__.assert_awaited_once()

    async def test_vertex_client_and_refused_setup(self) -> None:
        manager, modules = self.fake_genai(FakeSession([]))
        manager.__aenter__ = mock.AsyncMock(side_effect=RuntimeError("1008 model not found"))
        with mock.patch.dict(sys.modules, modules):
            with self.assertRaises(gl.ProviderConnectError):
                await gl.GenaiLiveTransport.connect("gemini-3.8-live", {}, platform="vertex")
        modules["google.genai"].Client.assert_called_once_with(vertexai=True)

    async def test_setup_failures_are_classified_by_close_code_or_status(self) -> None:
        class APIError(Exception):  # google-genai 3.9.0 errors.APIError: code is the WebSocket close code
            def __init__(self, code: int) -> None:
                super().__init__(f"{code} None. Abnormal closure.")
                self.code = code

        class InvalidStatus(Exception):  # websockets: a refused upgrade, with the HTTP response
            def __init__(self, status: int) -> None:
                super().__init__(f"server rejected WebSocket connection: HTTP {status}")
                self.response = types.SimpleNamespace(status_code=status)

        cases = [(APIError(1006), False), (APIError(1011), False), (APIError(1007), True), (APIError(1008), True),
                 (InvalidStatus(429), False), (InvalidStatus(503), False), (InvalidStatus(403), True), (RuntimeError("?"), False)]
        for exc, refused in cases:
            manager, modules = self.fake_genai(FakeSession([]))
            manager.__aenter__ = mock.AsyncMock(side_effect=exc)
            with mock.patch.dict(sys.modules, modules), self.subTest(exc=str(exc)):
                with self.assertRaises(gl.ProviderConnectError) as raised:
                    await gl.GenaiLiveTransport.connect("gemini-live-1", {}, platform="developer")
                self.assertEqual(raised.exception.refused, refused)

    async def test_network_error_is_not_a_refusal(self) -> None:
        manager, modules = self.fake_genai(FakeSession([]))
        manager.__aenter__ = mock.AsyncMock(side_effect=OSError("unreachable"))
        with mock.patch.dict(sys.modules, modules):
            with self.assertRaises(OSError):
                await gl.GenaiLiveTransport.connect("gemini-live-1", {}, platform="developer")

    async def test_empty_stream_is_a_close(self) -> None:
        _, modules = self.fake_genai(FakeSession([[]]))
        with mock.patch.dict(sys.modules, modules):
            transport = await gl.GenaiLiveTransport.connect("gemini-live-1", {}, platform="developer")
        await transport.recv()  # setupComplete
        with self.assertRaisesRegex(gl.TransportClosed, "ended the stream"):
            await transport.recv()


if __name__ == "__main__":
    unittest.main()
